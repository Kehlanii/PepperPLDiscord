from __future__ import annotations

from .discord_api import DEALS_CHANNEL_ID
from .sim import Sim, require

DEFAULT_USER = 2


def try_watch(
    sim: Sim,
    query: str,
    *,
    user: int = DEFAULT_USER,
    channel: int = DEALS_CHANNEL_ID,
) -> bool:
    mark = len(sim.discord.messages)
    sim.say(user, f"p watch:{query}", channel=channel)
    return any(
        "Watching" in message.text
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
    mark = len(sim.discord.messages)
    sim.say(user, f"p cat add:{text}", admin=True, channel=channel)
    return any("Added" in message.text for message in sim.discord.messages[mark:])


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
