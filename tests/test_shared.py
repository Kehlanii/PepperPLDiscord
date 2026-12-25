from __future__ import annotations

import datetime
import json
from typing import Any

import pytest
from support.clock import local
from support.marks import failing
from support.pepper import Deal, group_page
from support.sim import Sim, require

SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
USER = 2
OLD_ID = 1400000
MAIN_ID = 1400001
OTHER_ID = 1400002
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
MORNING_END = "10:30"
EDITED_TITLE = "Procesor Ryzen 7 8700X"
BOT_CHECK_HTML = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    "<body><p>Checking your browser</p></body></html>"
)
NEW_LAYOUT_HTML = group_page().replace("ThreadMainListItemNormalizer", "ThreadCardNext")
BROKEN_COMPONENT = json.dumps({"name": "ThreadMainListItemNormalizer", "props": None})

X1 = "X1: a whole day of site failures leaves no ERROR record"
X2 = "X2: a page the bot cannot read is treated as a quiet day"
X3 = "X3: a changed field type is swallowed without a record"
X4 = "X4: one broken component hides the rest of the page"
X5 = "X5: one deal without a title stops the whole message"
X6 = "X6: an edited title makes a deal new again"


def watch(sim: Sim, query: str = "ryzen") -> None:
    mark = len(sim.discord.messages)
    sim.say(USER, f"p watch:{query}")
    require(
        any(
            "Watching" in message.text
            for message in sim.discord.messages[mark:]
            if message.kind == "reply"
        ),
        f"user {USER} was not told the bot watches {query!r}",
    )


def add_schedule(sim: Sim, text: str) -> None:
    mark = len(sim.discord.messages)
    sim.say(USER, f"p cat add:{text}", admin=True)
    require(
        any("Added" in message.text for message in sim.discord.messages[mark:]),
        f"schedule {text!r} was not accepted",
    )


def setup_path(sim: Sim, path: str, when: str = f"{DAY_ONE} 07:30") -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)
    booted = local(when)
    old = Deal(
        OLD_ID,
        "Stary zasilacz",
        published=(booted - datetime.timedelta(days=10)).strftime("%Y-%m-%d %H:%M"),
        temperature=900,
        groups=(SLUG, FLIGHT_SLUG),
    )
    deal = Deal(
        MAIN_ID,
        "Procesor Ryzen 7",
        published=f"{booted:%Y-%m-%d} 06:00",
        temperature=300,
        groups=(SLUG, FLIGHT_SLUG),
    )
    sim.site.add(old, deal)
    if path == "alert":
        watch(sim)
    elif path == "category":
        add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    return deal


def delivered(sim: Sim, path: str, deal: Deal) -> list[Any]:
    if path == "alert":
        return sim.discord.delivered(deal, user=USER)
    if path == "category":
        return sim.discord.delivered(deal, channel=CHANNEL)
    return sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)


def wrap_temperature(thread: dict[str, Any]) -> dict[str, Any]:
    wrapped = dict(thread)
    wrapped["temperature"] = {"value": thread["temperature"]}
    return wrapped


def drop_title_slug(thread: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in thread.items() if key != "titleSlug"}


@pytest.mark.parametrize("path", ["alert", "category", "flight"])
def test_morning_delivers_the_deal_on_every_path(sim: Sim, path: str) -> None:
    deal = setup_path(sim, path)
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    got = delivered(sim, path, deal)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times on the {path} path, expected 1"
    )


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("category", id="control"),
        pytest.param("alert", marks=failing(X1), id="alert"),
        pytest.param("flight", marks=failing(X1), id="flight"),
    ],
)
def test_day_long_outage_is_logged_as_an_error(sim: Sim, path: str) -> None:
    """X1: a whole day of HTTP 403 from the site leaves an ERROR record."""
    if path == "alert":
        setup_path(sim, path, f"{DAY_ONE} 07:30")
        sim.run_until(f"{DAY_ONE} 10:45")
        until = f"{DAY_TWO} 07:20"
    else:
        setup_path(sim, path, f"{DAY_ONE} 07:20")
        until = f"{DAY_ONE} 10:45"
    fault_at = sim.now
    sim.site.fail(403)
    sim.run_until(until)
    require(
        any(request.status == 403 for request in sim.site.requests),
        "the site never answered 403 during the outage",
    )
    errors = sim.logged("ERROR", since=fault_at)
    assert errors, f"a day of HTTP 403 left no ERROR record on the {path} path"


@pytest.mark.parametrize(
    ("path", "fault"),
    [
        pytest.param("alert", None, id="control"),
        pytest.param("category", None, id="control"),
        pytest.param("flight", None, id="control"),
        pytest.param("alert", "bot_check", marks=failing(X2), id="bot_check"),
        pytest.param("category", "bot_check", marks=failing(X2), id="bot_check"),
        pytest.param("flight", "bot_check", marks=failing(X2), id="bot_check"),
        pytest.param("category", "new_layout", marks=failing(X2), id="new_layout"),
        pytest.param("flight", "new_layout", marks=failing(X2), id="new_layout"),
    ],
)
def test_unreadable_page_is_not_a_quiet_day(sim: Sim, path: str, fault: str | None) -> None:
    """X2: a page without any deal the bot can read is reported as a WARNING."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    require(
        len(delivered(sim, path, deal)) == 1,
        "the deal was not delivered on the working morning",
    )
    sim.skip_to(f"{DAY_TWO} 07:20")
    fault_at = sim.now
    if fault == "bot_check":
        sim.site.replace(BOT_CHECK_HTML)
    elif fault == "new_layout":
        sim.site.replace(NEW_LAYOUT_HTML)
    sim.run_until(f"{DAY_TWO} 10:45")
    warnings = sim.logged("WARNING", since=fault_at)
    label = fault or "control"
    broken = fault is not None
    wanted = "at least one" if broken else "none"
    assert bool(warnings) == broken, (
        f"the {path} path logged {len(warnings)} WARNING or higher records "
        f"for the second morning (case {label}), expected {wanted}"
    )


@pytest.mark.parametrize(
    ("path", "broken"),
    [
        pytest.param("alert", False, id="control"),
        pytest.param("category", False, id="control"),
        pytest.param("flight", False, id="control"),
        pytest.param("alert", True, marks=failing(X3), id="temperature_object"),
        pytest.param("category", True, marks=failing(X3), id="temperature_object"),
        pytest.param("flight", True, marks=failing(X3), id="temperature_object"),
    ],
)
def test_changed_temperature_type_is_reported(sim: Sim, path: str, broken: bool) -> None:
    """X3: a temperature that changed type is reported instead of silently dropped."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    require(
        len(delivered(sim, path, deal)) == 1,
        "the deal was not delivered on the first morning",
    )
    sim.skip_to(f"{DAY_TWO} 07:20")
    since = sim.now
    if broken:
        sim.site.thread_filters.append(wrap_temperature)
    sim.site.add(
        Deal(
            OTHER_ID,
            "Karta graficzna RTX",
            published=f"{DAY_TWO} 07:00",
            temperature=400,
            groups=(SLUG, FLIGHT_SLUG),
        )
    )
    sim.run_until(f"{DAY_TWO} {MORNING_END}")
    errors = sim.logged("ERROR", since=since)
    want = "at least one" if broken else "none"
    assert bool(errors) == broken, (
        f"the {path} path logged {len(errors)} ERROR records on the second morning, expected {want}"
    )


@pytest.mark.parametrize(
    ("path", "broken"),
    [
        pytest.param("alert", False, id="control"),
        pytest.param("category", False, id="control"),
        pytest.param("flight", False, id="control"),
        pytest.param("alert", True, marks=failing(X4), id="null_props"),
        pytest.param("category", True, marks=failing(X4), id="null_props"),
        pytest.param("flight", True, marks=failing(X4), id="null_props"),
    ],
)
def test_broken_component_does_not_hide_the_deal(sim: Sim, path: str, broken: bool) -> None:
    """X4: a component with null props does not hide the deals behind it."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    if broken:
        sim.site.extra_components.append(BROKEN_COMPONENT)
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    got = delivered(sim, path, deal)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times on the {path} path, expected 1"
    )


@pytest.mark.parametrize(
    ("path", "patch"),
    [
        pytest.param("alert", {}, id="control"),
        pytest.param("category", {}, id="control"),
        pytest.param("flight", {}, id="control"),
        pytest.param("alert", {"title": None}, marks=failing(X5), id="no_title"),
        pytest.param("category", {"title": None}, marks=failing(X5), id="no_title"),
        pytest.param("flight", {"title": None}, marks=failing(X5), id="no_title"),
    ],
)
def test_deal_without_title_does_not_stop_the_message(
    sim: Sim, path: str, patch: dict[str, Any]
) -> None:
    """X5: a deal without a title does not keep the good deal from being delivered."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    sim.site.add(
        Deal(
            OTHER_ID,
            "Procesor Ryzen bez nazwy",
            temperature=500,
            patch=patch,
            groups=(SLUG, FLIGHT_SLUG),
        )
    )
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    sim.skip_to(f"{DAY_TWO} 07:30")
    sim.run_until(f"{DAY_TWO} {MORNING_END}")
    got = delivered(sim, path, deal)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times on the {path} path, expected 1"
    )


@pytest.mark.parametrize(
    ("path", "case"),
    [
        pytest.param("alert", "control", id="control"),
        pytest.param("category", "control", id="control"),
        pytest.param("flight", "control", id="control"),
        pytest.param("alert", "retitle", marks=failing(X6), id="retitle"),
        pytest.param("category", "retitle", marks=failing(X6), id="retitle"),
        pytest.param("flight", "retitle", marks=failing(X6), id="retitle"),
        pytest.param("alert", "no_slug", marks=failing(X6), id="no_slug"),
    ],
)
def test_edited_title_does_not_deliver_the_deal_again(sim: Sim, path: str, case: str) -> None:
    """X6: a deal whose title was edited is still the same deal."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    require(
        len(delivered(sim, path, deal)) == 1,
        "the deal was not delivered on the first morning",
    )
    if case == "no_slug":
        sim.run_until(f"{DAY_ONE} 10:45")
        sim.site.thread_filters.append(drop_title_slug)
        deal.title = EDITED_TITLE
        sim.run_until(f"{DAY_ONE} 13:00")
    else:
        if case == "retitle":
            deal.title = EDITED_TITLE
        sim.skip_to(f"{DAY_TWO} 07:30")
        sim.run_until(f"{DAY_TWO} {MORNING_END}")
    got = delivered(sim, path, deal)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times on the {path} path, expected 1"
    )


def test_out_of_range_flight_hour_is_reported(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.env["FLIGHT_SCHEDULE_HOUR"] = "24"
    started = True
    try:
        sim.boot(f"{DAY_ONE} 07:30")
    except Exception:
        started = False
    errors = sim.logged("ERROR", since=f"{DAY_ONE} 07:30")
    assert not started or errors, "FLIGHT_SCHEDULE_HOUR=24 started with no ERROR record"
