import logging
import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils import category_manager as catmgr
from utils.channels import find_channel
from utils.config import Config
from utils.deal import Deal
from utils.digest_content import digest_embed, outage
from utils.embeds import cut, safe_delete, temperature_icon
from utils.permissions import answer_command_error, is_admin
from utils.pricing import price_label
from utils.source import SourceUnavailable, UnknownGroup
from utils.timetable import WEEKDAYS
from utils.words import DigestWords, words_for

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Categories")

_WORDS_OPTION = re.compile(r"words:", re.IGNORECASE)
_WORDS_WIDTHS = (100, 60, 25)
# Discord allows 6000 characters
_LIST_LIMIT = 5900
_PREVIEW_DEALS = 3
_TITLE_WIDTH = 60
_ECHO_WIDTH = 100
_INTEGER = re.compile(r"[0-9]+")
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")


@dataclass(frozen=True)
class _Created:
    words: str
    warning: str | None = None


def _not_found(slug: str) -> str:
    return f"⚠️ **{cut(slug, _ECHO_WIDTH)}** not found."


def _parse_number(raw: str, *, integer: bool) -> int | float | None:
    if (_INTEGER if integer else _NUMBER).fullmatch(raw) is None:
        return None
    if integer:
        return int(raw)
    value = float(raw)
    return value if math.isfinite(value) else None


def _guild_id(interaction: discord.Interaction) -> int:
    guild_id = interaction.guild_id
    if guild_id is None:
        raise RuntimeError("category command outside a guild")
    return guild_id


class CategoriesCog(commands.Cog):
    category_group = app_commands.Group(
        name="category",
        description="Manage automated category notifications",
        guild_only=True,
    )

    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot

    async def _preview_digest(self, category: dict[str, Any]) -> tuple[bool, str]:
        """Send the preview to the digest's channel: whether it was sent, and what to say."""
        slug = category["slug"]
        channel_id = int(category["channel_id"])
        channel = await find_channel(self.bot, channel_id)
        if channel is None:
            logger.warning("Channel %d missing for %s", channel_id, slug)
            return False, "⚠️ Channel not found."

        preview = await self.bot.digests.preview(int(category["id"]))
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
        return True, f"✅ Sent {len(top)} deals to <#{channel_id}>"

    async def _preview_answer(self, slug: str, footer: str) -> str | discord.Embed:
        try:
            deals = await self.bot.source.group(slug)
        except UnknownGroup:
            return f"❌ **{slug[:50]}** not found on Pepper.pl"
        except SourceUnavailable as exc:
            return f"⚠️ {outage(exc)}: **{cut(slug, _ECHO_WIDTH)}** cannot be checked now."
        live = [deal for deal in deals if not deal.expired]
        if not live:
            return f"✅ Found: **{slug}**\n📭 No deals currently."
        return self._preview_embed(slug, live[:_PREVIEW_DEALS], footer)

    def _preview_embed(self, slug: str, deals: list[Deal], footer: str) -> discord.Embed:
        embed = discord.Embed(
            title=f"✅ Preview: {slug}",
            description=f"Latest {len(deals)} deals:",
            color=Config.COLOR_SUCCESS,
        )
        for i, deal in enumerate(deals, 1):
            parts = [f"💰 {price_label(deal.price)}"]
            if deal.temperature is not None:
                temp = int(deal.temperature)
                parts.append(f"{temperature_icon(temp)} {temp}°")
            if deal.merchant:
                parts.append(f"🪐 {deal.merchant}")
            embed.add_field(
                name=f"{i}. {cut(deal.title, _TITLE_WIDTH)}",
                value=" | ".join(parts),
                inline=False,
            )
        embed.set_footer(text=footer)
        return embed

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
        if min_temp < 0 or (max_price is not None and max_price < 0):
            return "❌ Prices and temperatures cannot be negative."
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
            refusal = await catmgr.validate_slug(self.bot.source, slug)
        except SourceUnavailable as exc:
            if words_for(slug, words) is None:
                return (
                    f"❌ {outage(exc)}: the slug cannot be checked now. "
                    "Add `words:` to create the digest anyway."
                )
            warning = f"⚠️ {outage(exc)}: the slug could not be checked."
        else:
            if refusal is not None:
                return refusal

        refusal = await catmgr.validate_channel(channel)
        if refusal is not None:
            return refusal

        schedule = catmgr.parse_schedule(frequency, time, day, date)
        if isinstance(schedule, str):
            return schedule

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
            return _not_found(slug)
        return f"✅ Words of **{slug}**:\n🔎 {catmgr.words_text(slug, words)}"

    async def _remove(self, guild_id: int, slug: str) -> bool:
        category = await self.bot.db.get_category_by_slug(guild_id, slug)
        removed = await self.bot.db.remove_category_config(guild_id, slug)
        if removed and category:
            await self.bot.digests.removed(category["id"])
        return removed

    def _category_list_embed(self, categories: list[dict[str, Any]]) -> discord.Embed:
        for width in _WORDS_WIDTHS:
            embed = self._list_embed(categories, width)
            if len(embed) <= _LIST_LIMIT:
                break
        return embed

    def _list_embed(
        self, categories: list[dict[str, Any]], words_width: int
    ) -> discord.Embed:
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
            words = cut(f"🔎 {catmgr.words_text(cat['slug'], cat['words'])}", words_width)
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
        guild = message.guild
        if guild is None or not is_admin(message.author):
            await message.reply("❌ Admin only.", delete_after=10)
            return

        sub = content[4:].strip()
        try:
            if sub == "list":
                await self._text_list(message, guild)
            elif sub.startswith("add:"):
                await self._text_add(message, guild, sub[4:])
            elif sub.startswith("rm:"):
                await self._text_remove(message, guild, sub[3:])
            elif sub.startswith("words:"):
                await self._text_words(message, guild, sub[6:])
            elif sub.startswith("pause:"):
                await self._text_status(message, guild, sub[6:], "paused")
            elif sub.startswith("resume:"):
                await self._text_status(message, guild, sub[7:], "active")
            elif sub.startswith("run:"):
                await self._text_trigger(message, guild, sub[4:])
            else:
                await message.reply(
                    "❌ Usage: `p cat [list|add:|rm:|words:|pause:|resume:|run:]`",
                    delete_after=10,
                )
        except Exception as e:
            logger.error("Category cmd error: %s", e, exc_info=True)
            await message.reply(f"⚠️ Error: {e}", delete_after=10)

    async def _text_list(self, message: discord.Message, guild: discord.Guild) -> None:
        cats = await self.bot.db.get_guild_categories(guild.id)
        if not cats:
            await message.reply(
                "📭 No categories. Use `p cat add:slug ...`", delete_after=10,
            )
            await safe_delete(message)
            return
        await message.reply(embed=self._category_list_embed(cats))
        await safe_delete(message)

    async def _text_add(
        self, message: discord.Message, guild: discord.Guild, args: str,
    ) -> None:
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

        # only of this server: its admins have no say in another
        channel: discord.TextChannel | None = None
        for word in parts:
            if word.startswith("<#") and word.endswith(">"):
                try:
                    found = guild.get_channel(int(word[2:-1]))
                except ValueError:
                    found = None
                if isinstance(found, discord.TextChannel):
                    channel = found
                break

        if channel is None:
            await message.reply(
                "❌ Channel not found. Use #channel mention.", delete_after=10,
            )
            return

        day: str | None = None
        date: int | None = None
        min_temp = 0
        max_price: float | None = None
        for part in parts:
            if part.startswith("min:"):
                parsed = _parse_number(part[4:], integer=True)
                if parsed is None:
                    await message.reply(
                        f"❌ Cannot read `{cut(part, 30)}`. Example: `min:100`",
                        delete_after=10,
                    )
                    return
                min_temp = int(parsed)
            elif part.startswith("max:"):
                parsed = _parse_number(part[4:], integer=False)
                if parsed is None:
                    await message.reply(
                        f"❌ Cannot read `{cut(part, 30)}`. Example: `max:500`",
                        delete_after=10,
                    )
                    return
                max_price = float(parsed)
            elif part.lower() in WEEKDAYS:
                day = part.lower()
            elif (
                part.isdigit()
                and frequency == "monthly"
                and 1 <= int(part) <= 31
            ):
                date = int(part)

        created = await self._validate_and_create(
            guild.id, slug, channel,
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

    async def _text_remove(
        self, message: discord.Message, guild: discord.Guild, slug: str,
    ) -> None:
        slug = slug.strip().lower()
        if slug == "bilety-lotnicze":
            await message.reply(
                "🔒 Cannot remove protected category.", delete_after=10,
            )
            return
        removed = await self._remove(guild.id, slug)
        msg = (
            f"🗑️ Removed: **{slug}**" if removed
            else _not_found(slug)
        )
        await message.reply(msg, delete_after=10)
        await safe_delete(message)

    async def _text_words(
        self, message: discord.Message, guild: discord.Guild, args: str,
    ) -> None:
        slug, *rest = args.split(maxsplit=1) or [""]
        if not slug:
            await message.reply("❌ `p cat words:slug a, b, -c`", delete_after=15)
            return
        text = await self._set_words(
            guild.id, slug.lower(), rest[0] if rest else ""
        )
        await message.reply(text, delete_after=30)
        await safe_delete(message)

    async def _text_status(
        self, message: discord.Message, guild: discord.Guild, slug: str, new_status: str,
    ) -> None:
        slug = slug.strip().lower()
        updated = await self._set_status(guild.id, slug, new_status)
        if updated:
            icon = "⏸️" if new_status == "paused" else "▶️"
            label = "Paused" if new_status == "paused" else "Resumed"
            await message.reply(f"{icon} {label}: **{slug}**", delete_after=10)
        else:
            await message.reply(_not_found(slug), delete_after=10)
        await safe_delete(message)

    async def _text_trigger(
        self, message: discord.Message, guild: discord.Guild, slug: str,
    ) -> None:
        slug = slug.strip().lower()
        cat = await self.bot.db.get_category_by_slug(guild.id, slug)
        if not cat:
            await message.reply(_not_found(slug), delete_after=10)
            return
        await message.reply(f"⚡ Triggering: **{slug}**...", delete_after=5)
        sent, text = await self._preview_digest(cat)
        if not sent:
            await message.reply(text, delete_after=15)
        await safe_delete(message)

    async def handle_preview(self, message: discord.Message, slug: str) -> None:
        """Text command handler for 'p preview:slug'."""
        answer = await self._preview_answer(slug, f"Add with: p cat add:{slug} ...")
        if isinstance(answer, discord.Embed):
            await message.reply(embed=answer, delete_after=30)
            await safe_delete(message)
            return
        await message.reply(answer, delete_after=10 if answer.startswith("❌") else 15)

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
            _guild_id(interaction), slug, channel,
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
            _guild_id(interaction), slug.lower().strip(), words,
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
        removed = await self._remove(_guild_id(interaction), slug)
        if removed:
            await interaction.followup.send(
                f"🗑️ Removed: **{slug}**", ephemeral=True,
            )
        else:
            await interaction.followup.send(
                _not_found(slug), ephemeral=True,
            )

    @category_group.command(
        name="list", description="Show all active categories",
    )
    async def category_list(
        self, interaction: discord.Interaction,
    ) -> None:
        cats = await self.bot.db.get_guild_categories(_guild_id(interaction))
        if not cats:
            await interaction.response.send_message(
                "📭 No categories. Use `/category add`", ephemeral=True,
            )
            return
        embed = self._category_list_embed(cats)
        for field in embed.fields:
            if field.name and "bilety-lotnicze" in field.name.lower():
                field.name = f"{field.name} [PROTECTED]"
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
            _guild_id(interaction), slug,
        )
        if not cat:
            await interaction.followup.send(
                _not_found(slug), ephemeral=True,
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
        updated = await self._set_status(_guild_id(interaction), slug, "paused")
        if updated:
            await interaction.response.send_message(
                f"⏸️ Paused: **{slug}**", ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                _not_found(slug), ephemeral=True,
            )

    @category_group.command(
        name="resume", description="Resume a paused category",
    )
    @app_commands.describe(slug="Category to resume")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_resume(
        self, interaction: discord.Interaction, slug: str,
    ) -> None:
        guild_id = _guild_id(interaction)
        slug = slug.lower().strip()
        updated = await self._set_status(guild_id, slug, "active")
        cat = await self.bot.db.get_category_by_slug(guild_id, slug) if updated else None
        if cat is None:
            await interaction.response.send_message(
                _not_found(slug), ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"▶️ Resumed: **{slug}**\nNext: {catmgr.format_schedule(cat)}",
            ephemeral=True,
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
        answer = await self._preview_answer(slug, f"Add with: /category add {slug} ...")
        if isinstance(answer, discord.Embed):
            await interaction.followup.send(embed=answer, ephemeral=True)
            return
        await interaction.followup.send(answer, ephemeral=True)

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await answer_command_error(interaction, error, logger, english=True)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(CategoriesCog(bot))
