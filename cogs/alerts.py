import asyncio
import datetime
import logging
import math
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.alerts import AlertsManager, deals_title, judge
from utils.config import Config
from utils.deal import Deal
from utils.embeds import safe_delete, temperature_icon
from utils.outbox import PERSON_MAX_AGE, person
from utils.permissions import answer_command_error
from utils.pricing import price_label
from utils.shutdown import LET_END, finish
from utils.source import SourceUnavailable

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.AlertsCog")

REPORT_AGE = datetime.timedelta(days=7)
# how long a check waits for its deliveries; they go on afterwards
DELIVERY_WAIT = datetime.timedelta(minutes=2)
_CURRENCY = re.compile(r"(?:zł|zl|pln)\s*$", re.IGNORECASE)
# three digits after a separator are thousands: "1.299" is not 1 zł
_THOUSANDS = re.compile(r"[1-9][0-9]{0,2}(?:[.,][0-9]{3})+")
_AMOUNT = re.compile(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:\s[0-9]{3})+)(?:[.,][0-9]{1,2})?")
_BAD_PRICE = "❌ Cannot read the price. Example: `p watch:ryzen < 100`"
_BAD_PRICE_PL = "❌ Nieprawidłowa cena. Podaj liczbę od 0 wzwyż."
_TITLE_CUT = 70
_DESCRIPTION_CUT = 2000
_PHRASES_CUT = 300
_FIELD_PHRASE_CUT = 200


def _render(alerts: list[dict[str, Any]], deals: list[Deal]) -> discord.Embed:
    accepted = [judge(alerts, deal).phrases for deal in deals]
    named = [
        query
        for query in dict.fromkeys(str(alert["query"]) for alert in alerts)
        if any(query in phrases for phrases in accepted)
    ]
    description = "Dla: " + ", ".join(f"**{query}**" for query in named)
    embed = discord.Embed(
        title=deals_title(len(deals)),
        description=description[:_DESCRIPTION_CUT],
        color=Config.COLOR_SUCCESS,
    )
    for i, (deal, phrases) in enumerate(zip(deals, accepted, strict=True), 1):
        line = f"💰 **{price_label(deal.price)}**"
        if deal.merchant:
            line += f" | 🏪 {deal.merchant}"
        if deal.temperature is not None:
            temp = int(deal.temperature)
            line += f" | {temperature_icon(temp)} {temp}°"
        lines = [line]
        if len(named) > 1:
            lines.append(f"🔎 {', '.join(phrases)}"[:_PHRASES_CUT])
        lines.append(f"[🔗 Zobacz okazję]({deal.link})")
        title = deal.title
        if len(title) > _TITLE_CUT:
            title = title[:_TITLE_CUT] + "…"
        embed.add_field(name=f"{i}. {title}", value="\n".join(lines), inline=False)
    picture = next((deal.picture for deal in deals if deal.picture), None)
    if picture:
        embed.set_thumbnail(url=picture)
    embed.set_footer(text="PepperWatch • Sprawdzam co 15 minut")
    return embed


class AlertsCog(commands.Cog):
    pepperwatch_group = app_commands.Group(
        name="pepperwatch",
        description="Zarządzaj powiadomieniami o okazjach",
    )

    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot
        self.alerts_manager = AlertsManager(self.bot.db)
        # (user, deal, phrase, kind) of every reason already logged
        self._reported: set[tuple[int, int, str, str]] = set()
        self._deliveries: dict[int, asyncio.Task[None]] = {}
        self._stopping = False
        self.alerts_task.start()

    async def cog_unload(self) -> None:
        self._stopping = True
        self.alerts_task.cancel()
        tasks: list[asyncio.Task[Any]] = list(self._deliveries.values())
        loop_task = self.alerts_task.get_task()
        if loop_task is not None and not loop_task.done():
            tasks.append(loop_task)
        await finish(tasks, LET_END)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        await answer_command_error(interaction, error, logger)

    # Task loop

    @tasks.loop(minutes=Config.WATCH_INTERVAL_MINUTES)
    async def alerts_task(self) -> None:
        try:
            await self.bot.source.new_deals()
        except SourceUnavailable:
            pass
        except Exception as e:
            logger.error("Feed read error: %s", e, exc_info=True)
        try:
            await self._deliver_all()
        except Exception as e:
            logger.error("Alert task error: %s", e, exc_info=True)

    @alerts_task.before_loop
    async def before_alerts(self) -> None:
        await self.bot.wait_until_ready()

    async def _deliver_all(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        try:
            deals = await self.bot.source.kept_deals(REPORT_AGE)
        except Exception as e:
            # what already waits in the outbox must still go out
            logger.error("Stored deals cannot be read: %s", e, exc_info=True)
            deals = []
        else:
            kept = {deal.thread_id for deal in deals}
            self._reported = {key for key in self._reported if key[1] in kept}
        alerts: dict[int, list[dict[str, Any]]] = {}
        for alert in await self.bot.db.get_all_alerts():
            alerts.setdefault(int(alert["user_id"]), []).append(alert)
        users = dict.fromkeys([*alerts, *await self.bot.outbox.waiting_people()])
        started: list[asyncio.Task[None]] = []
        for user in users:
            if self._stopping:
                break
            running = self._deliveries.get(user)
            if running is not None and not running.done():
                logger.warning("Delivery to user:%d still runs, skipped in this check", user)
                continue
            started.append(self._start_delivery(user, alerts.get(user, []), deals, now))
        if started:
            # never cancel on timeout: that breaks discord.py's global rate limit lock
            await asyncio.wait(started, timeout=DELIVERY_WAIT.total_seconds())

    def _start_delivery(
        self,
        user_id: int,
        alerts: list[dict[str, Any]],
        deals: list[Deal],
        now: datetime.datetime,
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(self._deliver_safely(user_id, alerts, deals, now))
        self._deliveries[user_id] = task

        def forget(done: asyncio.Task[None]) -> None:
            if self._deliveries.get(user_id) is done:
                del self._deliveries[user_id]

        task.add_done_callback(forget)
        return task

    async def _deliver_safely(
        self,
        user_id: int,
        alerts: list[dict[str, Any]],
        deals: list[Deal],
        now: datetime.datetime,
    ) -> None:
        try:
            await self._deliver_to(user_id, alerts, deals, now)
        except Exception as e:
            logger.error("Alert delivery to user:%d failed: %s", user_id, e, exc_info=True)

    async def _deliver_to(
        self,
        user_id: int,
        alerts: list[dict[str, Any]],
        deals: list[Deal],
        now: datetime.datetime,
    ) -> None:
        try:
            await self._offer_new(user_id, alerts, deals, now)
        except Exception as e:
            logger.error("Choosing deals for user:%d failed: %s", user_id, e, exc_info=True)
        try:
            alerts = await self.bot.db.get_user_alerts(user_id)
        except Exception as e:
            # flushing with no alerts would drop the waiting deals
            logger.error("Alerts of user:%d cannot be read: %s", user_id, e, exc_info=True)
            return
        alerts.sort(key=lambda alert: int(alert["id"]))
        await self.bot.outbox.flush(
            person(user_id),
            lambda batch: _render(alerts, batch),
            wanted=lambda deal: bool(judge(alerts, deal).phrases),
        )

    async def _offer_new(
        self,
        user_id: int,
        alerts: list[dict[str, Any]],
        deals: list[Deal],
        now: datetime.datetime,
    ) -> None:
        recipient = person(user_id)
        states = await self.bot.outbox.states(recipient, [deal.thread_id for deal in deals])
        offered: list[Deal] = []
        sent_for: list[tuple[int, int, str, str]] = []
        for deal in reversed(deals):
            judged = judge(alerts, deal)
            state = states.get(deal.thread_id)
            age = now - deal.posted_at
            fresh = age < PERSON_MAX_AGE
            if judged.phrases:
                if fresh and state is None:
                    offered.append(deal)
                    sent_for.extend(
                        (user_id, deal.thread_id, phrase, "repeat") for phrase in judged.phrases
                    )
                elif fresh and state == "sent":
                    for phrase in judged.phrases:
                        self._report(user_id, deal, phrase, "repeat", "already delivered")
                elif not fresh and state is None:
                    hours = int(age.total_seconds() // 3600)
                    why = f"posted {hours} hours ago, older than 24 hours"
                    for phrase in judged.phrases:
                        self._report(user_id, deal, phrase, "age", why)
            elif state is None:
                kind = "price" if deal.price is None else "cap"
                for phrase, why in judged.refused:
                    self._report(user_id, deal, phrase, kind, why)
        await self.bot.outbox.offer(recipient, offered)
        self._reported.update(sent_for)

    def _report(self, user_id: int, deal: Deal, phrase: str, kind: str, why: str) -> None:
        key = (user_id, deal.thread_id, phrase, kind)
        if key in self._reported:
            return
        self._reported.add(key)
        logger.info(
            "deal %d not sent to user:%d for '%s': %s", deal.thread_id, user_id, phrase, why
        )

    def _alerts_embed(self, alerts: list[dict]) -> discord.Embed:
        embed = discord.Embed(
            title="🔔 Your Alerts",
            description="Watching these queries:",
            color=Config.COLOR_PRIMARY,
        )
        for i, a in enumerate(alerts, 1):
            cap = a["max_price"]
            price = f"**< {cap} zł**" if cap is not None else "Any price"
            embed.add_field(
                name=f"{i}. {a['query'][:_FIELD_PHRASE_CUT]}", value=f"💰 {price}", inline=False,
            )
        embed.set_footer(text="Use p unwatch:query to remove")
        return embed

    # Text command handlers

    async def handle_watch(
        self, message: discord.Message, content: str,
    ) -> None:
        args = content[6:].strip()
        try:
            query, max_price = self._parse_watch_args(args)
        except ValueError:
            await message.reply(_BAD_PRICE, delete_after=15)
            return
        if not query:
            await message.reply(
                "❌ Usage: `p watch:query` or `p watch:query < price`",
                delete_after=10,
            )
            return
        _, msg = await self.alerts_manager.add_alert(
            message.author.id, query, max_price,
        )
        await message.reply(msg, delete_after=15)
        await safe_delete(message)

    async def handle_unwatch(
        self, message: discord.Message, content: str,
    ) -> None:
        query = content[8:].strip()
        if not query:
            await message.reply("❌ Usage: `p unwatch:query`", delete_after=10)
            return
        _, msg = await self.alerts_manager.remove_alert(message.author.id, query)
        await message.reply(msg, delete_after=10)
        await safe_delete(message)

    async def handle_list(self, message: discord.Message) -> None:
        alerts = await self.alerts_manager.get_alerts(message.author.id)
        if not alerts:
            await message.reply("🔭 No active alerts.", delete_after=10)
            await safe_delete(message)
            return
        await message.reply(embed=self._alerts_embed(alerts))
        await safe_delete(message)

    @staticmethod
    def _parse_watch_args(text: str) -> tuple[str, float | None]:
        """Parse 'query < price'; ValueError when the price cannot be read."""
        query, separator, raw = text.partition("<")
        if not separator:
            return query.strip(), None
        amount = _CURRENCY.sub("", raw).strip()
        if _THOUSANDS.fullmatch(amount):
            amount = re.sub("[.,]", "", amount)
        elif _AMOUNT.fullmatch(amount) is None:
            raise ValueError(f"unreadable price: {raw!r}")
        price = float("".join(amount.split()).replace(",", "."))
        if not math.isfinite(price):
            raise ValueError(f"unreadable price: {raw!r}")
        return query.strip(), price

    # Slash commands

    @pepperwatch_group.command(name="add", description="Dodaj powiadomienie")
    @app_commands.describe(
        query="Fraza do wyszukania",
        max_price="Maksymalna cena (opcjonalnie)",
    )
    async def pw_add(
        self,
        interaction: discord.Interaction,
        query: str,
        max_price: float | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if max_price is not None and not (math.isfinite(max_price) and max_price >= 0):
            await interaction.followup.send(_BAD_PRICE_PL, ephemeral=True)
            return
        _, msg = await self.alerts_manager.add_alert(
            interaction.user.id, query, max_price, polish=True,
        )
        await interaction.followup.send(msg, ephemeral=True)

    @pepperwatch_group.command(
        name="list", description="Pokaż moje aktywne powiadomienia",
    )
    async def pw_list(self, interaction: discord.Interaction) -> None:
        alerts = await self.alerts_manager.get_alerts(interaction.user.id)
        if not alerts:
            await interaction.response.send_message(
                "🔭 Brak aktywnych powiadomień.", ephemeral=True,
            )
            return
        embed = self._alerts_embed(alerts)
        embed.set_footer(text="Użyj /pepperwatch remove [fraza] aby usunąć.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @pepperwatch_group.command(name="remove", description="Usuń powiadomienie")
    @app_commands.describe(query="Fraza do usunięcia")
    async def pw_remove(
        self, interaction: discord.Interaction, query: str,
    ) -> None:
        _, msg = await self.alerts_manager.remove_alert(
            interaction.user.id, query,
        )
        msg = msg.replace("p alerts", "/pepperwatch list")
        await interaction.response.send_message(msg, ephemeral=True)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(AlertsCog(bot))
