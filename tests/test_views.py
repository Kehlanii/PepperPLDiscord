from __future__ import annotations

import asyncio
import datetime
from typing import cast

import discord

from utils.deal import Deal
from utils.views import DealPaginator


def make_deal(number: int) -> Deal:
    return Deal(
        thread_id=1400000 + number,
        title=f"Okazja numer {number}",
        link=f"https://www.pepper.pl/promocje/okazja-{number}",
        posted_at=datetime.datetime(2027, 1, 12, 8, tzinfo=datetime.timezone.utc),
        price=99.99,
    )


class _Response:
    def __init__(self) -> None:
        self.footers: list[str] = []

    async def edit_message(self, *, embed: discord.Embed, view: DealPaginator) -> None:
        self.footers.append(str(embed.footer.text))


class _Interaction:
    def __init__(self) -> None:
        self.response = _Response()


def test_clicks_past_the_ends_stay_on_the_last_and_first_page() -> None:
    at_end = _Interaction()
    at_start = _Interaction()

    async def scenario() -> None:
        view = DealPaginator(
            [make_deal(1), make_deal(2), make_deal(3)], cast(discord.abc.User, object())
        )
        view.page = view.total - 2
        await view._on_next(cast(discord.Interaction, at_end))
        await view._on_next(cast(discord.Interaction, at_end))
        view.page = 1
        await view._on_prev(cast(discord.Interaction, at_start))
        await view._on_prev(cast(discord.Interaction, at_start))

    asyncio.run(scenario())
    assert at_end.response.footers == [
        "Okazja 3 z 3 • Pepper.pl",
        "Okazja 3 z 3 • Pepper.pl",
    ], f"next clicks showed {at_end.response.footers}"
    assert at_start.response.footers == [
        "Okazja 1 z 3 • Pepper.pl",
        "Okazja 1 z 3 • Pepper.pl",
    ], f"prev clicks showed {at_start.response.footers}"
