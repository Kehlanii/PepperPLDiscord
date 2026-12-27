import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.config import Config
from utils.digest_content import flight_embed
from utils.embeds import safe_delete
from utils.permissions import answer_command_error, is_admin

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Flights")


class FlightsCog(commands.Cog):
    """Manual runs only: the scheduled flight digest is one of utils/digests.py."""

    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot

    async def _flight_channel(self) -> discord.abc.Messageable | None:
        channel_id = Config.FLIGHT_CHANNEL_ID
        if channel_id is None:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception as e:
                logger.warning("Flight channel %d not found: %s", channel_id, e)
        return channel if isinstance(channel, discord.abc.Messageable) else None

    async def _send_preview(
        self, channel: discord.abc.Messageable | None,
    ) -> tuple[bool, str]:
        """Whether it was sent, and what to say."""
        if channel is None:
            return False, "⚠️ Nie znaleziono kanału lotniczego."
        try:
            assert self.bot.digests is not None
            preview = await self.bot.digests.preview_flights()
            if not preview.deals:
                reason = f"\n❌ Błąd: {preview.problem}." if preview.problem else ""
                return False, f"🤷 Brak okazji lotniczych.{reason}"
            top = preview.deals[: Config.MAX_DEALS_PER_NOTIFICATION]
            await channel.send(
                embed=flight_embed(top, preview.note, Config.FLIGHT_SCHEDULE_HOUR)
            )
        except Exception as e:
            logger.error("Flight preview error: %s", e, exc_info=True)
            return False, f"⚠️ Błąd: {e}"
        return True, "✅ Wysłano raport lotniczy."

    async def handle_fly(self, message: discord.Message) -> None:
        if not is_admin(message.author):
            await message.reply("❌ Admin only.", delete_after=10)
            return
        await message.reply("⚡ Triggering flight deals...", delete_after=5)
        sent, text = await self._send_preview(await self._flight_channel())
        if not sent:
            await message.reply(text, delete_after=15)
        await safe_delete(message)

    # Slash command

    @app_commands.command(
        name="flynow",
        description="[Admin] Ręczne wywołanie raportu lotniczego",
    )
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def fly_now(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        channel = interaction.channel
        _, text = await self._send_preview(
            channel if isinstance(channel, discord.abc.Messageable) else None
        )
        await interaction.followup.send(text, ephemeral=True)

    @fly_now.error
    async def fly_now_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError,
    ) -> None:
        await answer_command_error(interaction, error, logger)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(FlightsCog(bot))
