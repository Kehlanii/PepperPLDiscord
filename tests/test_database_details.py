"""Bound to the present database layout. Change these with it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from support.clock import local
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule

SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
OLD_ID = 1400000


def make_deal(
    deal_id: int = 1400001,
    *,
    title: str = "Procesor Ryzen 7",
    published: str = "2027-01-12 08:20",
    temperature: float = 300,
    groups: tuple[str, ...] = (SLUG,),
) -> Deal:
    return Deal(
        id=deal_id,
        title=title,
        published=published,
        temperature=temperature,
        groups=groups,
    )


def boot_sim(sim: Sim, when: str = "2027-01-12 08:00") -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)
    booted = local(when)
    published = (booted - timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    old = Deal(OLD_ID, "Stary zasilacz", published=published, temperature=900)
    sim.site.add(old)
    return old


def skip_to(sim: Sim, when: str) -> None:
    if local(when) > sim.now:
        sim.skip_to(when)


def visit(sim: Sim, day: str, start: str = "08:50", end: str = "09:10") -> None:
    skip_to(sim, f"{day} {start}")
    sim.run_until(f"{day} {end}")


def digests(sim: Sim) -> list[Any]:
    return sim.discord.sent(channel=CHANNEL)


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(9, id="control"),
        pytest.param(
            13,
            marks=failing("C15: the statistics count deals nobody saw"),
            id="thirteen",
        ),
    ],
)
def test_stats_count_only_shown_deals(sim: Sim, extra: int) -> None:
    """C15: the recorded number of sent deals matches the digest."""
    old = boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deals = [
        make_deal(1400001 + index, temperature=300 + index, published="2027-01-12 08:20")
        for index in range(extra)
    ]
    sim.site.add(*deals)
    visit(sim, "2027-01-12")
    messages = digests(sim)
    require(messages, "no digest was sent")
    shown = [
        deal.id for deal in [old, *deals] if any(message.shows(deal.id) for message in messages)
    ]
    rows = sim.sql("SELECT SUM(deals_sent) FROM category_stats")
    recorded = rows[0][0]
    assert recorded == len(shown), (
        f"statistics reported {recorded} sent deals, digest showed {len(shown)}"
    )


def drop_temperature(thread: dict[str, Any]) -> dict[str, Any]:
    thread.pop("temperature", None)
    return thread


@failing("X3: a changed field is not counted as a scrape error")
def test_unreadable_page_counts_as_a_scrape_error(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.thread_filters.append(drop_temperature)
    sim.run_until("2027-01-12 09:10")
    rows = sim.sql("SELECT COALESCE(SUM(scrape_errors), 0) FROM category_stats")
    value = rows[0][0]
    assert value >= 1, f"scrape_errors summed to {value}, expected at least 1"
