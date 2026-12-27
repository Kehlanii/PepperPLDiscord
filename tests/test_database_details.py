"""Bound to the present database layout. Change these with it."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest
from support.clock import local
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
        pytest.param(13, id="thirteen"),
    ],
)
def test_logged_sent_deals_match_the_digest(sim: Sim, extra: int) -> None:
    """C15: the number of sent deals in the log matches the digest."""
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
    done = [r.getMessage() for r in sim.logged(logging.INFO) if "done," in r.getMessage()]
    require(len(done) == 1, f"logged {done}")
    recorded = int(done[0].split(" done, ", 1)[1].split(" ", 1)[0])
    assert recorded == len(shown), (
        f"the log reported {recorded} sent deals, digest showed {len(shown)}"
    )


def drop_temperature(thread: dict[str, Any]) -> dict[str, Any]:
    thread.pop("temperature", None)
    return thread


def test_unreadable_page_is_logged_as_a_scrape_error(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.thread_filters.append(drop_temperature)
    sim.run_until("2027-01-12 09:10")
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    logged = [text for text in errors if text.startswith(f"Scrape failed for {SLUG}")]
    assert logged, f"no scrape error was logged, errors were {errors}"


def test_scheduled_digest_leaves_statistics_empty(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.add(make_deal(published="2027-01-12 08:20"))
    visit(sim, "2027-01-12")
    require(digests(sim), "no digest was sent")
    assert sim.sql("SELECT * FROM category_stats") == []
