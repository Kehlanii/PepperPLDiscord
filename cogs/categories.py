import logging
import re
from dataclasses import dataclass
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from utils import category_manager as catmgr
from utils.config import Config
from utils.digest_content import digest_embed, outage
from utils.embeds import safe_delete, temperature_icon
from utils.source import SourceUnavailable
from utils.timetable import WEEKDAYS
from utils.words import DigestWords, words_for

logger = logging.getLogger("PepperBot.Categories")

_WORDS_OPTION = re.compile(r"words:", re.IGNORECASE)
_WORDS_WIDTHS = (100, 60, 25)
# Discord allows 6000 characters
_LIST_LIMIT = 5900


@dataclass(frozen=True)
class _Created:
    words: str
    warning: str | None = None


def _cut(text: str, width: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 1] + "…"


class CategoriesCog(commands.Cog):
    category_group = app_commands.Group(
        name="category",
        description="Manage automated category notifications",
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _preview_digest(self, category: dict[str, Any]) -> tuple[bool, str]:
        """Send the preview to the digest's channel: whether it was sent, and what to say."""
        slug = category["slug"]
        channel = self.bot.get_channel(category["channel_id"])
        if not channel:
            try:
                channel = await self.bot.fetch_channel(category["channel_id"])
            except Exception:
                logger.debug("fetch_channel %d failed", category["channel_id"])
        if not channel:
            logger.warning("Channel %d missing for %s", category["channel_id"], slug)
            return False, "⚠️ Channel not found."

        preview = await self.bot.digests.preview(category["id"])
        if preview is None:
            return False, f"❌ The schedule of **{slug}** cannot be read."
        if preview.problem and words_for(slug, category["words"]) is None:
            logger.error("Scrape failed for %s: %s", slug, preview.problem)
            return False, f"❌ Failed to fetch deals. {preview.problem}."
        if not preview.deals:
            reason = f"\n⚠️ {preview.problem}." if preview.problem else ""
            return False, f"🤷 No deals for **{slug}**{reason}"

        top = preview.deals[: Config.MAX_DEALS_PER_NOTIFICATION]
        await channel.send(embed=digest_embed(category, top, preview.note))
        return True, f"✅ Sent {len(top)} deals to {channel.mention}"

    async def _validate_and_create(
        self,
        guild_id: int,
        slug: str,
        channel: discord.TextChannel,
        frequency: str,
        time: str,
        day: str | None,
        date: int | None,
        min_temp: int,
        max_price: float | None,
        words: str | None,
    ) -> _Created | str:
        """Returns the refusal as text when nothing was created."""
        slug = slug.lower().strip()
        if words is not None:
            try:
                words = DigestWords.parse(words).text
            except ValueError as exc:
                return f"❌ {exc}"

        if await self.bot.db.get_category_by_slug(guild_id, slug):
            return f"⚠️ Category **{slug}** already exists."

        cats = await self.bot.db.get_guild_categories(guild_id)
        if len(cats) >= Config.MAX_CATEGORIES_PER_GUILD:
            return f"❌ Max {Config.MAX_CATEGORIES_PER_GUILD} categories per server."

        warning = None
        try:
            ok, err = await catmgr.validate_slug(self.bot.source, slug)
        except SourceUnavailable as exc:
            if words_for(slug, words) is None:
                return (
                    f"❌ {outage(exc)}: the slug cannot be checked now. "
                    "Add `words:` to create the digest anyway."
                )
            warning = f"⚠️ {outage(exc)}: the slug could not be checked."
        else:
            if not ok:
                return err

        ok, err = await catmgr.validate_channel(self.bot, channel)
        if not ok:
            return err

        ok, schedule, err = catmgr.parse_schedule(frequency, time, day, date)
        if not ok:
            return err

        cat_id = await self.bot.db.add_category_config(
            guild_id=guild_id,
            slug=slug,
            channel_id=channel.id,
            schedule_type=schedule["type"],
            schedule_time=schedule["time"],
            schedule_day=schedule["day"],
            schedule_date=schedule["date"],
            min_temperature=min_temp,
            max_price=max_price,
            words=words,
        )
        if not cat_id:
            return "❌ Database error."

        await self.bot.digests.added(cat_id)
        return _Created(catmgr.words_text(slug, words), warning)

    async def _set_status(self, guild_id: int, slug: str, status: str) -> bool:
        category = await self.bot.db.get_category_by_slug(guild_id, slug)
        if category and status == "active" and category["status"] != "active":
            # before the status changes, or the run loop could make up a missed run
            await self.bot.digests.resumed(category["id"])
        return await self.bot.db.update_category_status(guild_id, slug, status)

    async def _set_words(self, guild_id: int, slug: str, words: str) -> str:
        try:
            words = DigestWords.parse(words).text
        except ValueError as exc:
            return f"❌ {exc}"
        category = await self.bot.db.get_category_by_slug(guild_id, slug)
        if category:
            await self.bot.digests.words_given(category["id"])
        if not await self.bot.db.update_category_words(guild_id, slug, words):
            return f"⚠️ **{slug}** not found."
        return f"✅ Words of **{slug}**:\n🔎 {catmgr.words_text(slug, words)}"

    async def _remove(self, guild_id: int, slug: str) -> bool:
        category = await self.bot.db.get_category_by_slug(guild_id, slug)
        removed = await self.bot.db.remove_category_config(guild_id, slug)
        if removed and category:
            await self.bot.digests.removed(category["id"])
        return removed

    def _category_list_embed(self, categories: list[dict]) -> discord.Embed:
        for width in _WORDS_WIDTHS:
            embed = self._list_embed(categories, width)
            if len(embed) <= _LIST_LIMIT:
                break
        return embed

    def _list_embed(self, categories: list[dict], words_width: int) -> discord.Embed:
        embed = discord.Embed(
            title="📋 Active Categories",
            description=f"Managing {len(categories)} automated notifications",
            color=Config.COLOR_PRIMARY,
        )
        for i, cat in enumerate(categories, 1):
            emoji = catmgr.get_category_emoji(cat["slug"])
            filters = []
            if cat.get("min_temperature", 0) > 0:
                filters.append(f"🌡️ Min: {cat['min_temperature']}°")
            if cat.get("max_price"):
                filters.append(f"💰 Max: {cat['max_price']} zł")
            filter_str = " | ".join(filters) or "No filters"
            sched = catmgr.format_schedule(cat)
            icon = "✅" if cat["status"] == "active" else "⏸️"
            words = _cut(f"🔎 {catmgr.words_text(cat['slug'], cat['words'])}", words_width)
            embed.add_field(
                name=f"{i}. {emoji} {cat['slug']}",
                value=f"{icon} {sched}\n📍 <#{cat['channel_id']}>\n{filter_str}\n{words}",
                inline=False,
            )
        return embed

    # Text command handlers

    async def handle_cat_command(
        self, message: discord.Message, content: str,
    ) -> None:
        if not message.author.guild_permissions.administrator:
            await message.reply("❌ Admin only.", delete_after=10)
            return

        sub = content[4:].strip()
        try:
            if sub == "list":
                await self._text_list(message)
            elif sub.startswith("add:"):
                await self._text_add(message, sub[4:])
            elif sub.startswith("rm:"):
                await self._text_remove(message, sub[3:])
            elif sub.startswith("words:"):
                await self._text_words(message, sub[6:])
            elif sub.startswith("pause:"):
                await self._text_status(message, sub[6:], "paused")
            elif sub.startswith("resume:"):
                await self._text_status(message, sub[7:], "active")
            elif sub.startswith("run:"):
                await self._text_trigger(message, sub[4:])
            else:
                await message.reply(
                    "❌ Usage: `p cat [list|add:|rm:|words:|pause:|resume:|run:]`",
                    delete_after=10,
                )
        except Exception as e:
            logger.error("Category cmd error: %s", e, exc_info=True)
            await message.reply(f"⚠️ Error: {e}", delete_after=10)

    async def _text_list(self, message: discord.Message) -> None:
        cats = await self.bot.db.get_guild_categories(message.guild.id)
        if not cats:
            await message.reply(
                "📭 No categories. Use `p cat add:slug ...`", delete_after=10,
            )
            await safe_delete(message)
            return
        await message.reply(embed=self._category_list_embed(cats))
        await safe_delete(message)

    async def _text_add(self, message: discord.Message, args: str) -> None:
        # words can look like the other options, so they are cut off first
        args, *rest = _WORDS_OPTION.split(args, maxsplit=1)
        words = rest[0] if rest else None
        parts = args.split()
        if len(parts) < 4:
            await message.reply(
                "❌ `p cat add:slug frequency time #channel [day] [min:N] [max:N] "
                "[words:a, b]`",
                delete_after=15,
            )
            return

        slug = parts[0].lower().strip()
        frequency = parts[1].lower()
        time = parts[2]

        channel = None
        for word in parts:
            if word.startswith("<#") and word.endswith(">"):
                try:
                    channel = self.bot.get_channel(int(word[2:-1]))
                except ValueError:
                    pass
                break

        if not channel:
            await message.reply(
                "❌ Channel not found. Use #channel mention.", delete_after=10,
            )
            return

        day, date, min_temp, max_price = None, None, 0, None
        for part in parts:
            if part.startswith("min:"):
                try:
                    min_temp = int(part[4:])
                except ValueError:
                    pass
            elif part.startswith("max:"):
                try:
                    max_price = float(part[4:])
                except ValueError:
                    pass
            elif part.lower() in WEEKDAYS:
                day = part.lower()
            elif (
                part.isdigit()
                and frequency == "monthly"
                and 1 <= int(part) <= 31
            ):
                date = int(part)

        created = await self._validate_and_create(
            message.guild.id, slug, channel,
            frequency, time, day, date, min_temp, max_price, words,
        )
        if isinstance(created, str):
            await message.reply(created, delete_after=10)
            return

        emoji = catmgr.get_category_emoji(slug)
        schedule = {"type": frequency, "time": time, "day": day, "date": date}
        await message.reply(
            f"✅ Added: {emoji} **{slug}**\n"
            f"📅 {catmgr.format_schedule(schedule)}\n📍 {channel.mention}\n"
            f"🔎 {created.words}" + (f"\n{created.warning}" if created.warning else ""),
            delete_after=30,
        )
        await safe_delete(message)

    async def _text_remove(self, message: discord.Message, slug: str) -> None:
        slug = slug.strip().lower()
        if slug == "bilety-lotnicze":
            await message.reply(
                "🔒 Cannot remove protected category.", delete_after=10,
            )
            return
        removed = await self._remove(message.guild.id, slug)
        msg = (
            f"🗑️ Removed: **{slug}**" if removed
            else f"⚠️ **{slug}** not found."
        )
        await message.reply(msg, delete_after=10)
        await safe_delete(message)

    async def _text_words(self, message: discord.Message, args: str) -> None:
        slug, *rest = args.split(maxsplit=1) or [""]
        if not slug:
            await message.reply("❌ `p cat words:slug a, b, -c`", delete_after=15)
            return
        text = await self._set_words(
            message.guild.id, slug.lower(), rest[0] if rest else ""
        )
        await message.reply(text, delete_after=30)
        await safe_delete(message)

    async def _text_status(
        self, message: discord.Message, slug: str, new_status: str,
    ) -> None:
        slug = slug.strip().lower()
        updated = await self._set_status(message.guild.id, slug, new_status)
        if updated:
            icon = "⏸️" if new_status == "paused" else "▶️"
            label = "Paused" if new_status == "paused" else "Resumed"
            await message.reply(f"{icon} {label}: **{slug}**", delete_after=10)
        else:
            await message.reply(f"⚠️ **{slug}** not found.", delete_after=10)
        await safe_delete(message)

    async def _text_trigger(self, message: discord.Message, slug: str) -> None:
        slug = slug.strip().lower()
        cat = await self.bot.db.get_category_by_slug(message.guild.id, slug)
        if not cat:
            await message.reply(f"⚠️ **{slug}** not found.", delete_after=10)
            return
        await message.reply(f"⚡ Triggering: **{slug}**...", delete_after=5)
        sent, text = await self._preview_digest(cat)
        if not sent:
            await message.reply(text, delete_after=15)
        await safe_delete(message)

    async def handle_preview(self, message: discord.Message, slug: str) -> None:
        """Text command handler for 'p preview:slug'."""
        result = await self.bot.scraper.get_group_deals(slug, limit=3)
        if not result["success"]:
            await message.reply(
                f"❌ Category **{slug}** not found.", delete_after=10,
            )
            return

        deals = result["deals"]
        if not deals:
            await message.reply(
                f"✅ Found: **{slug}**\n📭 No deals available.",
                delete_after=15,
            )
            return

        embed = discord.Embed(
            title=f"✅ Preview: {slug}",
            description=f"Latest {len(deals)} deals:",
            color=Config.COLOR_SUCCESS,
        )
        for i, deal in enumerate(deals, 1):
            temp = deal.get("temperature", 0)
            icon = temperature_icon(temp)
            embed.add_field(
                name=f"{i}. {deal['title'][:60]}...",
                value=(
                    f"💰 {deal.get('price', '???')} | {icon} {temp}° "
                    f"| 🪐 {deal.get('merchant', 'Unknown')}"
                ),
                inline=False,
            )
        embed.set_footer(text=f"Add with: p cat add:{slug} ...")
        await message.reply(embed=embed, delete_after=30)
        await safe_delete(message)

    # Slash commands

    @category_group.command(
        name="add", description="Add automated category notifications",
    )
    @app_commands.describe(
        slug="Category slug (e.g., podzespoly-komputerowe)",
        frequency="Schedule: daily, weekly, biweekly, monthly",
        time="Time in HH:MM format (24-hour)",
        channel="Target channel for notifications",
        day="Day of week (for weekly/biweekly)",
        date="Day of month 1-31 (for monthly)",
        min_temp="Minimum temperature filter",
        max_price="Maximum price filter in PLN",
        words="Words to look for in the news feed, comma-separated, -word excludes",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def category_add(
        self,
        interaction: discord.Interaction,
        slug: str,
        frequency: str,
        time: str,
        channel: discord.TextChannel,
        day: str | None = None,
        date: int | None = None,
        min_temp: int | None = 0,
        max_price: float | None = None,
        words: str | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        created = await self._validate_and_create(
            interaction.guild_id, slug, channel,
            frequency, time, day, date, min_temp or 0, max_price, words,
        )
        if isinstance(created, str):
            await interaction.followup.send(created, ephemeral=True)
            return

        emoji = catmgr.get_category_emoji(slug)
        schedule = {"type": frequency, "time": time, "day": day, "date": date}
        embed = discord.Embed(
            title="✅ Category Added!", color=Config.COLOR_SUCCESS,
        )
        embed.add_field(
            name="📂 Category", value=f"{emoji} **{slug}**", inline=False,
        )
        embed.add_field(
            name="📅 Schedule",
            value=catmgr.format_schedule(schedule),
            inline=False,
        )
        embed.add_field(
            name="📍 Channel", value=channel.mention, inline=False,
        )
        if min_temp:
            embed.add_field(
                name="🌡️ Min Temp", value=f"{min_temp}°", inline=True,
            )
        if max_price:
            embed.add_field(
                name="💰 Max Price", value=f"{max_price} zł", inline=True,
            )
        embed.add_field(name="🔎 Words", value=created.words, inline=False)
        if created.warning:
            embed.add_field(name="Not checked", value=created.warning, inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @category_group.command(
        name="words", description="Change the words of a category",
    )
    @app_commands.describe(
        slug="Category slug",
        words="Words to look for in the news feed, comma-separated, -word excludes",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def category_words(
        self, interaction: discord.Interaction, slug: str, words: str,
    ) -> None:
        text = await self._set_words(
            interaction.guild_id, slug.lower().strip(), words,
        )
        await interaction.response.send_message(text, ephemeral=True)

    @category_group.command(name="remove", description="Remove a category")
    @app_commands.describe(slug="Category slug to remove")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_remove(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        slug = slug.lower().strip()
        if slug == "bilety-lotnicze":
            await interaction.followup.send(
                "🔒 Cannot remove protected category.", ephemeral=True,
            )
            return
        removed = await self._remove(interaction.guild_id, slug)
        if removed:
            await interaction.followup.send(
                f"🗑️ Removed: **{slug}**", ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"⚠️ **{slug}** not found.", ephemeral=True,
            )

    @category_group.command(
        name="list", description="Show all active categories",
    )
    async def category_list(
        self, interaction: discord.Interaction,
    ) -> None:
        cats = await self.bot.db.get_guild_categories(interaction.guild_id)
        if not cats:
            await interaction.response.send_message(
                "📭 No categories. Use `/category add`", ephemeral=True,
            )
            return
        embed = self._category_list_embed(cats)
        for field in embed.fields:
            if "bilety-lotnicze" in field.name.lower():
                field.name += " [PROTECTED]"
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @category_group.command(
        name="trigger", description="Manually trigger category notification",
    )
    @app_commands.describe(slug="Category to trigger")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_trigger(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        slug = slug.lower().strip()
        cat = await self.bot.db.get_category_by_slug(
            interaction.guild_id, slug,
        )
        if not cat:
            await interaction.followup.send(
                f"⚠️ **{slug}** not found.", ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"⚡ Triggering: **{slug}**...", ephemeral=True,
        )
        _, text = await self._preview_digest(cat)
        await interaction.followup.send(text, ephemeral=True)

    @category_group.command(name="pause", description="Pause a category")
    @app_commands.describe(slug="Category to pause")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_pause(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        slug = slug.lower().strip()
        if slug == "bilety-lotnicze":
            await interaction.response.send_message(
                "🔒 Cannot pause protected category.", ephemeral=True,
            )
            return
        updated = await self._set_status(interaction.guild_id, slug, "paused")
        if updated:
            await interaction.response.send_message(
                f"⏸️ Paused: **{slug}**", ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"⚠️ **{slug}** not found.", ephemeral=True,
            )

    @category_group.command(
        name="resume", description="Resume a paused category",
    )
    @app_commands.describe(slug="Category to resume")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_resume(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        slug = slug.lower().strip()
        updated = await self._set_status(interaction.guild_id, slug, "active")
        if updated:
            cat = await self.bot.db.get_category_by_slug(
                interaction.guild_id, slug,
            )
            await interaction.response.send_message(
                f"▶️ Resumed: **{slug}**\nNext: {catmgr.format_schedule(cat)}",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"⚠️ **{slug}** not found.", ephemeral=True,
            )

    @category_group.command(
        name="preview", description="Preview deals before adding category",
    )
    @app_commands.describe(slug="Category slug to preview")
    async def category_preview(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        slug = slug.lower().strip()
        result = await self.bot.scraper.get_group_deals(slug, limit=3)

        if not result["success"]:
            await interaction.followup.send(
                f"❌ **{slug}** not found on Pepper.pl", ephemeral=True,
            )
            return

        deals = result["deals"]
        if not deals:
            await interaction.followup.send(
                f"✅ Found: **{slug}**\n📭 No deals currently.", ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"✅ Preview: {slug}",
            description=f"Latest {len(deals)} deals:",
            color=Config.COLOR_SUCCESS,
        )
        for i, deal in enumerate(deals, 1):
            temp = deal.get("temperature", 0)
            icon = temperature_icon(temp)
            embed.add_field(
                name=f"{i}. {deal['title'][:60]}...",
                value=(
                    f"💰 {deal.get('price', '???')} | {icon} {temp}° "
                    f"| 🪐 {deal.get('merchant', 'Unknown')}"
                ),
                inline=False,
            )
        embed.set_footer(text=f"Add with: /category add {slug} ...")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @category_add.error
    async def category_add_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message(
                "❌ Admin permission required.", ephemeral=True,
            )
        else:
            logger.error("Category add error: %s", error, exc_info=True)
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "⚠️ Unexpected error.", ephemeral=True,
                )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CategoriesCog(bot))
