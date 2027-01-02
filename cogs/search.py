import datetime
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.alerts import PHRASE_PROBLEMS
from utils.channels import PURGEABLE
from utils.config import Config
from utils.deal import Deal
from utils.digest_content import outage, since_text
from utils.embeds import safe_delete
from utils.permissions import answer_command_error
from utils.phrases import matches, phrase_problem
from utils.source import SourceUnavailable, UnknownGroup
from utils.views import DealPaginator

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Search")

SEARCH_AGE = datetime.timedelta(days=14)
SEARCH_LIMIT = 20
_PL_SOURCES = {
    "group feeds": (
        "Kanały grup Peppera",
        {"down": "nie odpowiadają", "blocked": "są zablokowane", "unreadable": "są nieczytelne"},
    ),
    "front page": (
        "Strona główna Peppera",
        {"down": "nie odpowiada", "blocked": "jest zablokowana", "unreadable": "jest nieczytelna"},
    ),
}


@dataclass(frozen=True)
class Answer:
    text: str
    deals: list[Deal]


class SearchCog(commands.Cog):
    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot

    async def search(self, query: str, *, polish: bool) -> Answer:
        problem = phrase_problem(query)
        if problem is not None:
            return Answer(PHRASE_PROBLEMS[problem][polish], [])
        try:
            deals = await self.bot.source.kept_deals(SEARCH_AGE)
        except Exception as exc:
            return self._error(exc, polish)
        found = [deal for deal in deals if matches(query, deal.title)]
        if not found:
            text = (
                f"Nie znaleziono okazji dla: **{query}** w kanale RSS z ostatnich {SEARCH_AGE.days} dni."
                if polish else
                f"🤷 No deals for: **{query}** in the news feed of the last {SEARCH_AGE.days} days."
            )
            return Answer(text, [])
        if polish:
            if len(found) > SEARCH_LIMIT:
                text = f"**🌶️ Znaleziono {len(found)} okazji dla: {query}, najnowsze {SEARCH_LIMIT}:**"
            else:
                text = f"**🌶️ Znaleziono {len(found)} okazji dla: {query}**"
        else:
            noun = "deal" if len(found) == 1 else "deals"
            if len(found) > SEARCH_LIMIT:
                text = f"**🌶️ Found {len(found)} {noun} for: {query}, the newest {SEARCH_LIMIT}:**"
            else:
                text = f"**🌶️ Found {len(found)} {noun} for: {query}**"
        return Answer(text, found[:SEARCH_LIMIT])

    async def hot(self, *, polish: bool) -> Answer:
        try:
            deals = await self.bot.source.front_page()
        except SourceUnavailable as exc:
            return self._unavailable(exc, polish)
        except Exception as exc:
            return self._error(exc, polish)
        return self._page_answer(deals, None, polish)

    async def group(self, slug: str, *, polish: bool) -> Answer:
        try:
            deals = await self.bot.source.group(slug)
        except UnknownGroup:
            text = (
                f"❌ Pepper.pl nie ma grupy **{slug[:50]}**."
                if polish else
                f"❌ Pepper.pl has no group **{slug[:50]}**."
            )
            return Answer(text, [])
        except SourceUnavailable as exc:
            return self._unavailable(exc, polish)
        except Exception as exc:
            return self._error(exc, polish)
        return self._page_answer(deals, slug, polish)

    def _page_answer(self, deals: list[Deal], slug: str | None, polish: bool) -> Answer:
        shown = [deal for deal in deals if not deal.expired][: Config.PAGE_LIMIT]
        if shown:
            if slug is not None:
                text = (
                    f"**📂 {len(shown)} najnowszych okazji z grupy: {slug}**"
                    if polish else
                    f"**📂 Newest {len(shown)} deals from: {slug}**"
                )
            else:
                text = (
                    f"**🔥 Top {len(shown)} najgorętszych okazji!**"
                    if polish else
                    f"**🔥 Top {len(shown)} hot deals!**"
                )
            return Answer(text, shown)
        if slug is not None:
            text = (
                f"Brak okazji w grupie: **{slug}**."
                if polish else
                f"🤷 No deals in: **{slug}**"
            )
        else:
            text = (
                "Brak gorących okazji na stronie głównej."
                if polish else
                "🤷 No hot deals found."
            )
        return Answer(text, [])

    def _unavailable(self, exc: SourceUnavailable, polish: bool) -> Answer:
        since = since_text(exc)
        if not polish:
            if exc.problem == "down":
                text = f"⚠️ {outage(exc)}: no answer. Try again later."
            else:
                text = (
                    f"⚠️ {outage(exc)}. `p <words>` still searches the news feed."
                )
            return Answer(text, [])
        name, verbs = _PL_SOURCES[exc.source]
        if exc.problem == "down":
            text = f"⚠️ {name} {verbs[exc.problem]} od {since}. Spróbuj później."
        else:
            text = (
                f"⚠️ {name} {verbs[exc.problem]} od {since}."
                " `/pepper` nadal szuka w kanale RSS."
            )
        return Answer(text, [])

    def _error(self, exc: Exception, polish: bool) -> Answer:
        logger.error("Search error: %s", exc, exc_info=True)
        return Answer(f"⚠️ Błąd: {exc}" if polish else f"⚠️ Error: {exc}", [])

    async def reply(self, message: discord.Message, answer: Answer) -> None:
        if not answer.deals:
            await message.reply(answer.text, delete_after=20)
            return
        view = DealPaginator(answer.deals, message.author)
        await message.reply(content=answer.text, embed=view.get_initial_embed(), view=view)
        await safe_delete(message)

    async def _send(self, interaction: discord.Interaction, answer: Answer) -> None:
        if answer.deals:
            view = DealPaginator(answer.deals, interaction.user)
            await interaction.followup.send(
                content=answer.text, embed=view.get_initial_embed(), view=view,
            )
            return
        color = Config.COLOR_WARNING if answer.text.startswith("⚠️") else Config.COLOR_NEUTRAL
        await interaction.followup.send(embed=discord.Embed(
            description=answer.text, color=color,
        ))

    @app_commands.command(name="pepper", description="Szukaj okazji na Pepper.pl")
    @app_commands.describe(query="Czego szukasz? (np. lego, rtx 4070)")
    async def search_pepper(
        self, interaction: discord.Interaction, query: str,
    ) -> None:
        await interaction.response.defer()
        await self._send(interaction, await self.search(query, polish=True))

    @app_commands.command(
        name="pepperhot", description="Najgorętsze okazje ze strony głównej",
    )
    async def hot_pepper(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self._send(interaction, await self.hot(polish=True))

    @app_commands.command(
        name="pepper_group", description="Pobierz okazje z grupy/kategorii",
    )
    @app_commands.describe(group="Slug grupy (np. elektronika, gry, dom-i-ogrod)")
    async def group_pepper(
        self, interaction: discord.Interaction, group: str,
    ) -> None:
        await interaction.response.defer()
        slug = group.lower().strip().replace(" ", "-")
        await self._send(interaction, await self.group(slug, polish=True))

    @app_commands.command(
        name="pepperclean", description="Usuwa ostatnie wiadomości bota",
    )
    @app_commands.describe(limit="Ile wiadomości sprawdzić? (domyślnie 20)")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def clean_pepper(
        self, interaction: discord.Interaction, limit: int = 20,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel = interaction.channel
        if not isinstance(channel, PURGEABLE):
            await interaction.followup.send(
                "❌ Tu nie można usuwać wiadomości.", ephemeral=True,
            )
            return
        try:
            deleted = await channel.purge(
                limit=limit, check=lambda m: m.author == self.bot.user,
            )
            await interaction.followup.send(
                f"🗑️ Usunięto {len(deleted)} moich wiadomości.",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ Brak uprawnień 'Manage Messages'.", ephemeral=True,
            )
        except Exception as e:
            await interaction.followup.send(f"⚠️ Błąd: {e}", ephemeral=True)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError,
    ) -> None:
        await answer_command_error(interaction, error, logger)


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(SearchCog(bot))
