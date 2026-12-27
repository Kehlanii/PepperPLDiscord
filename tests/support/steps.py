from __future__ import annotations

import datetime
import re

from .clock import WARSAW, local
from .discord_api import DEALS_CHANNEL_ID
from .pepper import Deal
from .sim import Sim, require

DEFAULT_USER = 2


def says_outage_since(text: str, moment: datetime.datetime, state: str) -> bool:
    at = moment.astimezone(WARSAW)
    day = rf"(?:{at:%Y-%m-%d}|{at.day} {at:%B})"
    return re.search(rf"{state} since[^\n]*\b{day}\b[^\n]*\b{at:%H:%M}\b", text, re.I) is not None


def says_blocked_since(text: str, moment: datetime.datetime) -> bool:
    return says_outage_since(text, moment, "blocked")


def says_unreadable_since(text: str, moment: datetime.datetime) -> bool:
    return says_outage_since(text, moment, "unreadable")


def newcomers(count: int, start: str, *, spacing: float = 1.0) -> list[Deal]:
    base = local(start)
    return [
        Deal(
            1500001 + index,
            f"Talerz numer {index + 1}",
            published=(base + datetime.timedelta(minutes=index * spacing)).strftime(
                "%Y-%m-%d %H:%M"
            ),
            category="Dom i mieszkanie",
            groups=(),
        )
        for index in range(count)
    ]


def _phrase_prefix(query: str) -> str:
    phrase = query.split("<", 1)[0].strip() if "<" in query else query.strip()
    return phrase[:20]


def words_option(*words: str) -> str:
    return "words:" + ", ".join(words)


def try_watch(
    sim: Sim,
    query: str,
    *,
    user: int = DEFAULT_USER,
    channel: int = DEALS_CHANNEL_ID,
) -> bool:
    expected = _phrase_prefix(query)
    if not expected:
        return False
    sim.say(user, f"p watch:{query}", channel=channel)
    mark = len(sim.discord.messages)
    sim.say(user, "p alerts", channel=channel)
    return any(
        expected in message.text
        for message in sim.discord.messages[mark:]
        if message.kind == "reply"
    )


def watch(
    sim: Sim,
    query: str = "ryzen",
    *,
    user: int = DEFAULT_USER,
    channel: int = DEALS_CHANNEL_ID,
) -> None:
    require(
        try_watch(sim, query, user=user, channel=channel),
        f"user {user} was not told the bot watches {query!r}",
    )


def try_add_schedule(
    sim: Sim,
    text: str,
    *,
    user: int = DEFAULT_USER,
    channel: int = DEALS_CHANNEL_ID,
) -> bool:
    parts = text.split()
    if not parts:
        return False
    slug = parts[0].lower()
    sim.say(user, f"p cat add:{text}", admin=True, channel=channel)
    mark = len(sim.discord.messages)
    sim.say(user, "p cat list", admin=True, channel=channel)
    return any(
        slug in message.text for message in sim.discord.messages[mark:] if message.kind == "reply"
    )


def add_schedule(
    sim: Sim,
    text: str,
    *,
    user: int = DEFAULT_USER,
    channel: int = DEALS_CHANNEL_ID,
) -> None:
    require(
        try_add_schedule(sim, text, user=user, channel=channel),
        f"schedule {text!r} was not accepted",
    )
