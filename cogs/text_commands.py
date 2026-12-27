import logging
from typing import TYPE_CHECKING, cast

import discord
from discord.ext import commands

from utils.channels import PURGEABLE
from utils.embeds import safe_delete
from utils.permissions import is_admin

if TYPE_CHECKING:
    from bot import PepperBot
    from cogs.alerts import AlertsCog
    from cogs.categories import CategoriesCog
    from cogs.flights import FlightsCog
    from cogs.search import SearchCog

logger = logging.getLogger("PepperBot.TextCommands")


class TextCommandsCog(commands.Cog):
    """Routes 'p ' prefix text commands to domain cogs."""

    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.content.startswith("p "):
            return

        content = message.content[2:].strip()
        if not content:
            return

        try:
            # Clean (admin util)
            if content.split(maxsplit=1)[0] == "clean":
                await self._handle_clean(message, content)
                return

            # Alerts
            alerts = cast("AlertsCog | None", self.bot.get_cog("AlertsCog"))
            if alerts:
                if content.startswith("watch:"):
                    await alerts.handle_watch(message, content)
                    return
                if content.startswith("unwatch:"):
                    await alerts.handle_unwatch(message, content)
                    return
                if content in ("alerts", "list"):
                    await alerts.handle_list(message)
                    return

            # Flights
            flights = cast("FlightsCog | None", self.bot.get_cog("FlightsCog"))
            if content == "fly" and flights:
                await flights.handle_fly(message)
                return

            # Categories
            categories = cast("CategoriesCog | None", self.bot.get_cog("CategoriesCog"))
            if content.startswith("cat ") and categories:
                await categories.handle_cat_command(message, content)
                return

            # Search variants (hot, group, preview, fallback)
            search = cast("SearchCog | None", self.bot.get_cog("SearchCog"))
            if search:
                if content == "hot":
                    await search.reply(message, await search.hot(polish=False))
                    return

                if content.startswith("group:"):
                    slug = content[6:].strip().lower().replace(" ", "-")
                    if slug:
                        await search.reply(message, await search.group(slug, polish=False))
                        return

                if content.startswith("preview:"):
                    slug = content[8:].strip().lower()
                    if slug and categories:
                        await categories.handle_preview(message, slug)
                        return

                # Fallback: treat as search query
                await search.reply(message, await search.search(content, polish=False))

        except Exception as e:
            logger.error("Text command error: %s", e, exc_info=True)
            try:
                await message.reply(f"⚠️ Error: {e}", delete_after=10)
            except Exception as e_inner:
                logger.debug("Reply failed: %s", e_inner)

    async def _handle_clean(
        self, message: discord.Message, content: str,
    ) -> None:
        if not message.guild:
            return
        channel = message.channel
        if not isinstance(channel, PURGEABLE):
            return
        if not is_admin(message.author):
            await message.reply("❌ Admin only.", delete_after=10)
            return
        if not channel.permissions_for(message.guild.me).manage_messages:
            await message.reply(
                "❌ Missing 'Manage Messages' permission.", delete_after=10,
            )
            return
        parts = content.split()
        limit = 20
        if len(parts) > 1:
            try:
                limit = int(parts[1])
            except ValueError:
                limit = 0
        if limit <= 0:
            await message.reply("❌ Usage: `p clean [N]`", delete_after=10)
            return
        deleted = await channel.purge(
            limit=limit, check=lambda m: m.author == self.bot.user,
        )
        await message.reply(f"🗑️ Deleted {len(deleted)} messages", delete_after=5)
        await safe_delete(message)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(TextCommandsCog(bot))
