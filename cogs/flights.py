import datetime
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.config import Config
from utils.deal import Deal
from utils.embeds import safe_delete, temperature_icon
from utils.outbox import Recipient, digest
from utils.pricing import price_text

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Flights")

MAX_FLIGHT_DEALS = 10


class FlightsCog(commands.Cog):
    def __init__(self, bot: "PepperBot"):
        self.bot = bot
        self.flight_task.start()

    async def cog_unload(self) -> None:
        self.flight_task.cancel()

    @tasks.loop(time=datetime.time(hour=Config.FLIGHT_SCHEDULE_HOUR, minute=0))
    async def flight_task(self) -> None:
        await self._run_digest()

    @flight_task.before_loop
    async def before_flight(self) -> None:
        await self.bot.wait_until_ready()
        try:
            await self._deliver(digest("flights", Config.FLIGHT_CHANNEL_ID))
        except Exception as e:
            logger.error("Flight startup error: %s", e, exc_info=True)

    async def _run_digest(self) -> None:
        recipient = digest("flights", Config.FLIGHT_CHANNEL_ID)
        try:
            result = await self.bot.scraper.get_flight_deals(limit=20, for_digest=True)
            if result["success"]:
                await self.bot.outbox.offer(recipient, self._hottest(result["source_deals"]))
            await self._deliver(recipient)
        except Exception as e:
            logger.error("Flight task error: %s", e, exc_info=True)

    async def _deliver(self, recipient: Recipient) -> None:
        outcome = await self.bot.outbox.flush(recipient, self._flight_embed)
        if outcome.unknown_channel:
            logger.warning("Flight channel %d not found", Config.FLIGHT_CHANNEL_ID)
        if outcome.sent > 0:
            logger.info("Sent flight digest: %d deals", outcome.sent)

    async def _preview_digest(
        self, interaction: discord.Interaction | None = None,
    ) -> None:
        channel = (
            interaction.channel if interaction
            else self.bot.get_channel(Config.FLIGHT_CHANNEL_ID)
        )
        if not channel:
            logger.warning("Flight channel %d not found", Config.FLIGHT_CHANNEL_ID)
            if interaction:
                await interaction.followup.send(
                    "⚠️ Flight channel not found.", ephemeral=True,
                )
            return

        try:
            result = await self.bot.scraper.get_flight_deals(limit=20, for_digest=False)
            if not result["success"]:
                if interaction:
                    await interaction.followup.send(
                        f"❌ Błąd: {result.get('error')}", ephemeral=True,
                    )
                return

            deals = self._hottest(result["source_deals"])
            if not deals:
                if interaction:
                    await interaction.followup.send(
                        "🤷 Brak okazji lotniczych.", ephemeral=True,
                    )
                return

            await channel.send(embed=self._flight_embed(deals[:MAX_FLIGHT_DEALS]))
            if interaction:
                await interaction.followup.send(
                    "✅ Wysłano raport lotniczy.", ephemeral=True,
                )
        except Exception as e:
            logger.error("Flight task error: %s", e, exc_info=True)
            if interaction:
                await interaction.followup.send(
                    f"⚠️ Błąd: {e}", ephemeral=True,
                )

    @staticmethod
    def _hottest(deals: list[Deal]) -> list[Deal]:
        return sorted(
            deals, key=lambda deal: (deal.temperature is None, -(deal.temperature or 0.0))
        )

    def _flight_embed(self, deals: list[Deal]) -> discord.Embed:
        embed = discord.Embed(
            title=f"✈️ Dzienny Raport Lotniczy - {datetime.date.today()}",
            description=f"Znaleziono **{len(deals)}** okazji. Najlepsze:",
            color=Config.COLOR_PRIMARY,
        )
        for i, deal in enumerate(deals, 1):
            price = price_text(deal.price) or "???"
            merchant = deal.merchant or "Nieznany"
            head = f"💰 **{price}**"
            if deal.temperature is not None:
                temp = int(deal.temperature)
                head += f" | {temperature_icon(temp)} {temp}°"
            embed.add_field(
                name=f"{i}. {deal.title[:80]}...",
                value=f"{head} | 🏪 {merchant}\n[🔗 Zobacz okazję]({deal.link})",
                inline=False,
            )
        embed.set_footer(text="Pepper.pl Bot • Aktualizacja codzienna o 08:00")
        picture = next((deal.picture for deal in deals if deal.picture), None)
        if picture:
            embed.set_thumbnail(url=picture)
        return embed

    async def handle_fly(self, message: discord.Message) -> None:
        if not message.author.guild_permissions.administrator:
            await message.reply("❌ Admin only.", delete_after=10)
            return
        await message.reply("⚡ Triggering flight deals...", delete_after=5)
        await self._preview_digest()
        await safe_delete(message)

    # Slash command

    @app_commands.command(
        name="flynow",
        description="[Admin] Ręczne wywołanie raportu lotniczego",
    )
    async def fly_now(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self._preview_digest(interaction=interaction)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(FlightsCog(bot))
