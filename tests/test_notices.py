from __future__ import annotations

from typing import Any

import pytest
from support.clock import WARSAW
from support.discord_api import OWNER_USER_ID
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim
from support.steps import add_schedule, words_option

SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
NOTICE_REASON = "design: the owner is not told about a broken source"
BOT_CHECK_HTML = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    "<body><p>Checking your browser</p></body></html>"
)


def notices(sim: Sim) -> list[Any]:
    return sim.discord.sent(user=OWNER_USER_ID)


def notice_times(sim: Sim) -> list[str]:
    return [message.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M:%S") for message in notices(sim)]


def boot(sim: Sim, when: str) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)


def break_feed(sim: Sim, case: str) -> None:
    if case == "bot_check":
        sim.site.replace(BOT_CHECK_HTML, "/rss")
    else:
        sim.site.fail(int(case), "/rss")


def drop_title(item: dict[str, Any]) -> dict[str, Any]:
    item.pop("title", None)
    return item


def drop_temperature(thread: dict[str, Any]) -> dict[str, Any]:
    thread.pop("temperature", None)
    return thread


def check_notice_texts(sim: Sim, source: str, state: str) -> None:
    texts = [message.text for message in notices(sim)]
    assert len(texts) >= 2, (
        f"{len(texts)} owner notices {texts}, expected a start and an end notice"
    )
    first = texts[0].lower()
    last = texts[-1].lower()
    assert source.lower() in first, (
        f"first owner notice {texts[0]!r} does not name source {source!r}; notice texts: {texts}"
    )
    assert state.lower() in first, (
        f"first owner notice {texts[0]!r} does not name state {state!r}; notice texts: {texts}"
    )
    assert source.lower() in last, (
        f"last owner notice {texts[-1]!r} does not name source {source!r}; notice texts: {texts}"
    )
    assert last != first, (
        f"last owner notice {texts[-1]!r} equals the first {texts[0]!r}; notice texts: {texts}"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("403", marks=failing(NOTICE_REASON), id="403"),
        pytest.param("bot_check", marks=failing(NOTICE_REASON), id="bot_check"),
    ],
)
def test_owner_is_told_once_about_a_blocked_feed(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    break_feed(sim, case)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 11:05")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 11:35")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 14:00")
    sim.kill()
    sim.boot(f"{DAY_ONE} 14:05")
    sim.run_until(f"{DAY_ONE} 14:30")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 10:00")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 17:00")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 20:00")
    counts.append(len(notices(sim)))
    expected = [0, 1, 1, 1, 2, 2]
    moments = f"{DAY_ONE} 11:05, 11:35, 14:30, {DAY_TWO} 10:00, 17:00 and 20:00"
    assert counts == expected, (
        f"owner notices at {moments} during the {case} feed outage were {counts}, expected "
        f"{expected}; notices arrived at {notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "blocked")


def test_short_refusal_is_not_worth_a_message(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY_ONE} 10:40")
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 13:00")
    got = len(notices(sim))
    assert got == 0, f"{got} owner notices after a 35-minute 403 on the feed: {notice_times(sim)}"


@failing(NOTICE_REASON)
def test_owner_is_told_about_an_unreadable_feed(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:20")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 10:35")
    counts.append(len(notices(sim)))
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 10:55")
    counts.append(len(notices(sim)))
    expected = [0, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:20 and 10:35 with feed titles dropped, and at 10:55 "
        f"after the feed healed, were {counts}, expected {expected}; notices arrived at "
        f"{notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "unreadable")


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("503", marks=failing(NOTICE_REASON), id="503"),
        pytest.param("timeout", marks=failing(NOTICE_REASON), id="timeout"),
    ],
)
def test_owner_is_told_after_three_hours_of_errors(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    if case == "timeout":
        sim.site.timeout("/rss")
    else:
        sim.site.fail(int(case), "/rss")
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 12:50")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 13:50")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 14:10")
    counts.append(len(notices(sim)))
    expected = [0, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 12:50, 13:50 and 14:10 during the {case} feed errors were "
        f"{counts}, expected {expected}; notices arrived at {notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "down")


@failing(NOTICE_REASON)
def test_owner_is_told_about_blocked_group_pages(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 08:30")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 07:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY_ONE} 07:00", groups=("monitory",)),
        Deal(
            1400003,
            "Lot do Rzymu",
            published=f"{DAY_ONE} 07:00",
            groups=("bilety-lotnicze",),
        ),
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"monitory daily 10:30 <#{CHANNEL}> {words_option('monitor')}")
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, "/grupa")
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:20")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 10:40")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 07:50")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 09:10")
    counts.append(len(notices(sim)))
    expected = [0, 1, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:20 and 10:40, at {DAY_TWO} 07:50 and at 09:10 after the "
        f"pages healed were {counts}, expected {expected}; notices arrived at {notice_times(sim)}"
    )
    check_notice_texts(sim, "group pages", "blocked")


@failing(NOTICE_REASON)
def test_owner_is_told_about_unreadable_group_pages(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 08:30")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 07:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY_ONE} 07:00", groups=("monitory",)),
        Deal(
            1400003,
            "Lot do Rzymu",
            published=f"{DAY_ONE} 07:00",
            groups=("bilety-lotnicze",),
        ),
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"monitory daily 10:30 <#{CHANNEL}> {words_option('monitor')}")
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.thread_filters.append(drop_temperature)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:40")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 07:50")
    counts.append(len(notices(sim)))
    sim.site.thread_filters.clear()
    sim.run_until(f"{DAY_TWO} 09:10")
    counts.append(len(notices(sim)))
    expected = [1, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:40, at {DAY_TWO} 07:50 and at 09:10 after the pages "
        f"were readable again were {counts}, expected {expected}; notices arrived at "
        f"{notice_times(sim)}"
    )
    check_notice_texts(sim, "group pages", "unreadable")


@failing(NOTICE_REASON)
def test_unreachable_owner_is_logged(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, "/rss")
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=OWNER_USER_ID)
    sim.run_until(f"{DAY_ONE} 11:35")
    assert "send" in sim.discord.fault_hits, (
        f"no send to the owner was attempted by 11:35: faults hit {sim.discord.fault_hits}, "
        f"notices {len(notices(sim))} at {notice_times(sim)}"
    )
    refused = sim.discord.refused
    assert refused, "no message was refused before the log was checked"
    since = refused[-1]["at"]
    errors = sim.logged("ERROR", since=since)
    assert errors, (
        f"{len(errors)} ERROR records since the refused owner message at "
        f"{since.astimezone(WARSAW):%Y-%m-%d %H:%M:%S}, expected at least one"
    )
