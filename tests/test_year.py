from __future__ import annotations

import datetime
from typing import Any

import pytest
from support.clock import WARSAW
from support.pepper import Deal
from support.sim import Sim
from support.steps import add_schedule

START = datetime.date(2027, 1, 11)
DAYS = 365
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
FIRST_DEAL_ID = 1400001
SCHEDULES = {
    "grupa-tygodniowa": "weekly 09:00 monday",
    "grupa-dwutygodniowa": "biweekly 09:00 monday",
    "grupa-miesieczna": "monthly 09:00 15",
}
GROUPS = tuple(SCHEDULES)
DAILY_GROUP = "grupa-dzienna"
EARLIEST = datetime.time(8, 55)
LATEST = datetime.time(9, 5)
CLOCK_CHANGES = ("2027-03-28", "2027-10-31")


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


def test_a_year_of_schedules(sim: Sim) -> None:
    """Visits only the days on which something is due, plus the Mondays between biweekly runs."""
    days = [START + datetime.timedelta(days=offset) for offset in range(DAYS)]
    visits = [day for day in days if day.weekday() == 0 or day.day == 15]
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
        assert group in GROUPS, f"digest at {at:%Y-%m-%d %H:%M} names no group"
        assert EARLIEST <= at.time() <= LATEST, (
            f"the {group} digest of {at:%Y-%m-%d} left at {at:%H:%M:%S}"
        )
        key = (group, at.date())
        counts[key] = counts.get(key, 0) + 1
        sent_days[group].add(at.date())
    repeated = [f"{group} on {day}" for (group, day), count in counts.items() if count > 1]
    assert not repeated, f"more than one digest was sent for {repeated}"
    expected = expected_digest_days(visits)
    assert sent_days == expected, "digest days differ from the calendar: " + "; ".join(
        f"{group} missing {len(expected[group] - sent_days[group])} days and extra "
        f"{len(sent_days[group] - expected[group])} days"
        for group in GROUPS
        if sent_days[group] != expected[group]
    )


@pytest.mark.parametrize("change", CLOCK_CHANGES)
def test_daily_schedule_around_a_clock_change(sim: Sim, change: str) -> None:
    center = datetime.date.fromisoformat(change)
    days = [center + datetime.timedelta(days=offset) for offset in range(-4, 5)]
    deals = [
        Deal(
            FIRST_DEAL_ID + index,
            f"Okazja numer {index}",
            published=f"{day} 06:00",
            temperature=300,
            groups=(DAILY_GROUP,),
        )
        for index, day in enumerate(days)
    ]
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{days[0]} 07:00")
    sim.site.add(*deals)
    add_schedule(sim, f"{DAILY_GROUP} daily 09:00 <#{CHANNEL}>")
    for day in days:
        sim.skip_to(f"{day} 08:57")
        sim.run_until(f"{day} 09:03")
    sent: dict[datetime.date, int] = {}
    for message in sim.discord.sent(channel=CHANNEL):
        at = message.at.astimezone(WARSAW)
        assert EARLIEST <= at.time() <= LATEST, (
            f"the daily digest of {at:%Y-%m-%d} left at {at:%H:%M:%S}"
        )
        sent[at.date()] = sent.get(at.date(), 0) + 1
    assert sent == dict.fromkeys(days, 1), (
        "daily digests did not come once on each of the nine days: "
        + ", ".join(f"{day}: {count}" for day, count in sorted(sent.items()))
    )
    for deal in deals:
        got = sim.discord.delivered(deal, channel=CHANNEL)
        assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times, expected 1"
