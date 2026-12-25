from __future__ import annotations

import datetime
from typing import Any

from support.clock import WARSAW
from support.pepper import Deal
from support.sim import Sim, require

START = datetime.date(2027, 1, 11)
DAYS = 365
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
USER = 2
FIRST_DEAL_ID = 1400001
SCHEDULES = {
    "grupa-dzienna": "daily 09:00",
    "grupa-tygodniowa": "weekly 09:00 monday",
    "grupa-dwutygodniowa": "biweekly 09:00 monday",
    "grupa-miesieczna": "monthly 09:00 15",
}
GROUPS = tuple(SCHEDULES)
EARLIEST = datetime.time(8, 55)
LATEST = datetime.time(9, 5)
CLOCK_CHANGES = (datetime.date(2027, 3, 28), datetime.date(2027, 10, 31))


def add_schedule(sim: Sim, text: str) -> None:
    mark = len(sim.discord.messages)
    sim.say(USER, f"p cat add:{text}", admin=True)
    require(
        any("Added" in message.text for message in sim.discord.messages[mark:]),
        f"schedule {text!r} was not accepted",
    )


def day_deals(day: datetime.date, index: int) -> list[Deal]:
    return [
        Deal(
            FIRST_DEAL_ID + index * 10 + group_index,
            f"Okazja numer {index}",
            published=f"{day} 06:00",
            temperature=300 + group_index,
            groups=(group,),
        )
        for group_index, group in enumerate(GROUPS)
    ]


def expected_digest_days(days: list[datetime.date]) -> dict[str, set[datetime.date]]:
    return {
        "grupa-dzienna": set(days),
        "grupa-tygodniowa": {day for day in days if day.weekday() == 0},
        "grupa-dwutygodniowa": {
            day for day in days if day.weekday() == 0 and (day - START).days % 14 == 0
        },
        "grupa-miesieczna": {day for day in days if day.day == 15},
    }


def digest_group(message: Any) -> str:
    titles = [str(embed.get("title", "")) for embed in message.embeds]
    for group in GROUPS:
        if any(group in title for title in titles):
            return group
    return ""


def clock_change_weeks() -> set[datetime.date]:
    weeks: set[datetime.date] = set()
    for change in CLOCK_CHANGES:
        monday = change - datetime.timedelta(days=change.weekday())
        for offset in range(7):
            weeks.add(monday + datetime.timedelta(days=offset))
    return weeks


def visit_days(days: list[datetime.date]) -> list[datetime.date]:
    weeks = clock_change_weeks()
    return [day for day in days if day in weeks or day.weekday() == 0 or day.day == 15]


def test_a_year_of_schedules(sim: Sim) -> None:
    """Visits only the clock change weeks, all Mondays and all 15ths, not every day."""
    days = [START + datetime.timedelta(days=offset) for offset in range(DAYS)]
    visits = visit_days(days)
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{visits[0]} 07:00")
    first = day_deals(visits[0], 0)
    sim.site.add(*first)
    for group in GROUPS:
        add_schedule(sim, f"{group} {SCHEDULES[group]} <#{CHANNEL}>")
    kept: list[tuple[datetime.date, list[Deal]]] = [(visits[0], first)]
    for day in visits:
        if day != visits[0]:
            yesterday = day - datetime.timedelta(days=1)
            sim.site.remove(
                *(deal for published, deals in kept if published < yesterday for deal in deals)
            )
            kept = [(published, deals) for published, deals in kept if published >= yesterday]
            fresh = day_deals(day, (day - START).days)
            sim.site.add(*fresh)
            kept.append((day, fresh))
        sim.skip_to(f"{day} 08:57")
        sim.run_until(f"{day} 09:03")
    sent_days: dict[str, set[datetime.date]] = {group: set() for group in GROUPS}
    counts: dict[tuple[str, datetime.date], int] = {}
    for message in sim.discord.sent(channel=CHANNEL):
        at = message.at.astimezone(WARSAW)
        group = digest_group(message)
        require(group in GROUPS, f"digest at {at:%Y-%m-%d %H:%M} names no group")
        require(
            EARLIEST <= at.time() <= LATEST,
            f"the {group} digest of {at:%Y-%m-%d} left at {at:%H:%M:%S}",
        )
        key = (group, at.date())
        counts[key] = counts.get(key, 0) + 1
        sent_days[group].add(at.date())
    repeated = [f"{group} on {day}" for (group, day), count in counts.items() if count > 1]
    require(not repeated, f"more than one digest was sent for {repeated}")
    expected = expected_digest_days(visits)
    assert sent_days == expected, "digest days differ from the calendar: " + "; ".join(
        f"{group} missing {len(expected[group] - sent_days[group])} days and extra "
        f"{len(sent_days[group] - expected[group])} days"
        for group in GROUPS
        if sent_days[group] != expected[group]
    )
