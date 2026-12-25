from __future__ import annotations

import datetime
import json
from typing import Any

import pytest
from support.clock import local
from support.marks import failing
from support.pepper import Deal, group_page
from support.sim import Sim, require
from support.steps import add_schedule, watch

SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
USER = 2
OLD_ID = 1400000
MAIN_ID = 1400001
OTHER_ID = 1400002
FLIGHT_ID = 1400003
NO_MATCH = "smartfon"
EXCLUDE_FLIGHT = f"/grupa/{FLIGHT_SLUG}"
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


def groups_for(path: str) -> tuple[str, ...]:
    return (SLUG, FLIGHT_SLUG) if path == "flight" else (SLUG,)


def setup_path(sim: Sim, path: str, when: str = f"{DAY_ONE} 07:30") -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)
    booted = local(when)
    long_ago = (booted - datetime.timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    old = Deal(
        OLD_ID,
        "Stary zasilacz",
        published=long_ago,
        temperature=900,
        groups=groups_for(path),
    )
    deal = Deal(
        MAIN_ID,
        "Procesor Ryzen 7",
        published=f"{booted:%Y-%m-%d} 06:00",
        temperature=300,
        groups=groups_for(path),
    )
    sim.site.add(old, deal)
    if path != "flight":
        sim.site.add(
            Deal(
                FLIGHT_ID,
                "Lot do Rzymu",
                published=long_ago,
                temperature=400,
                groups=(FLIGHT_SLUG,),
            )
        )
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
    main_group = thread.get("mainGroup")
    if isinstance(main_group, dict) and main_group.get("threadGroupUrlName") == FLIGHT_SLUG:
        return thread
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
        pytest.param("category", id="category-control"),
        pytest.param("alert", marks=failing(X1), id="alert-outage"),
        pytest.param("flight", marks=failing(X1), id="flight-outage"),
    ],
)
def test_day_long_outage_is_logged_as_an_error(sim: Sim, path: str) -> None:
    """X1: a whole day of HTTP 403 from the site leaves an ERROR record."""
    setup_path(sim, path, f"{DAY_ONE} 07:20")
    fault_at = sim.now
    sim.site.fail(403, exclude=None if path == "flight" else EXCLUDE_FLIGHT)
    sim.run_until(f"{DAY_TWO} 07:20")
    require(
        any(request.status == 403 for request in sim.site.requests),
        "the site never answered 403 during the outage",
    )
    errors = sim.logged("ERROR", since=fault_at)
    assert errors, f"a day of HTTP 403 left no ERROR record on the {path} path"


@pytest.mark.parametrize(
    ("path", "case"),
    [
        pytest.param("alert", None, id="alert-control"),
        pytest.param("category", None, id="category-control"),
        pytest.param("flight", None, id="flight-control"),
        pytest.param("alert", "no_match", id="alert-no_match"),
        pytest.param("alert", "bot_check", marks=failing(X2), id="alert-bot_check"),
        pytest.param("category", "bot_check", marks=failing(X2), id="category-bot_check"),
        pytest.param("flight", "bot_check", marks=failing(X2), id="flight-bot_check"),
        pytest.param("category", "new_layout", marks=failing(X2), id="category-new_layout"),
        pytest.param("flight", "new_layout", marks=failing(X2), id="flight-new_layout"),
    ],
)
def test_unreadable_page_is_not_a_quiet_day(sim: Sim, path: str, case: str | None) -> None:
    """X2: a page without any deal the bot can read is reported as a WARNING."""
    deal = setup_path(sim, path, f"{DAY_ONE} 07:30")
    if case == "no_match":
        watch(sim, NO_MATCH)
    sim.run_until(f"{DAY_ONE} {MORNING_END}")
    require(
        len(delivered(sim, path, deal)) == 1,
        "the deal was not delivered on the working morning",
    )
    sim.skip_to(f"{DAY_TWO} 07:20")
    fault_at = sim.now
    exclude = None if path == "flight" else EXCLUDE_FLIGHT
    if case == "bot_check":
        sim.site.replace(BOT_CHECK_HTML, exclude=exclude)
    elif case == "new_layout":
        sim.site.replace(NEW_LAYOUT_HTML, exclude=exclude)
    sim.run_until(f"{DAY_TWO} 10:45")
    warnings = sim.logged("WARNING", since=fault_at)
    label = case or "control"
    broken = case in ("bot_check", "new_layout")
    wanted = "at least one" if broken else "none"
    assert bool(warnings) == broken, (
        f"the {path} path logged {len(warnings)} WARNING or higher records "
        f"for the second morning (case {label}), expected {wanted}"
    )


@pytest.mark.parametrize(
    ("path", "broken"),
    [
        pytest.param("alert", False, id="alert-control"),
        pytest.param("category", False, id="category-control"),
        pytest.param("flight", False, id="flight-control"),
        pytest.param("alert", True, marks=failing(X3), id="alert-temperature_object"),
        pytest.param("category", True, marks=failing(X3), id="category-temperature_object"),
        pytest.param("flight", True, marks=failing(X3), id="flight-temperature_object"),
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
            groups=groups_for(path),
        )
    )
    sim.run_until(f"{DAY_TWO} {MORNING_END}")
    warnings = sim.logged("WARNING", since=since)
    want = "at least one" if broken else "none"
    assert bool(warnings) == broken, (
        f"the {path} path logged {len(warnings)} WARNING or higher records "
        f"on the second morning, expected {want}"
    )


@pytest.mark.parametrize(
    ("path", "broken"),
    [
        pytest.param("alert", False, id="alert-control"),
        pytest.param("category", False, id="category-control"),
        pytest.param("flight", False, id="flight-control"),
        pytest.param("alert", True, marks=failing(X4), id="alert-null_props"),
        pytest.param("category", True, marks=failing(X4), id="category-null_props"),
        pytest.param("flight", True, marks=failing(X4), id="flight-null_props"),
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
        pytest.param("alert", {}, id="alert-control"),
        pytest.param("category", {}, id="category-control"),
        pytest.param("flight", {}, id="flight-control"),
        pytest.param("alert", {"title": None}, marks=failing(X5), id="alert-no_title"),
        pytest.param("category", {"title": None}, marks=failing(X5), id="category-no_title"),
        pytest.param("flight", {"title": None}, marks=failing(X5), id="flight-no_title"),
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
            groups=groups_for(path),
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
        pytest.param("alert", "control", id="alert-control"),
        pytest.param("category", "control", id="category-control"),
        pytest.param("flight", "control", id="flight-control"),
        pytest.param("alert", "retitle", marks=failing(X6), id="alert-retitle"),
        pytest.param("category", "retitle", marks=failing(X6), id="category-retitle"),
        pytest.param("flight", "retitle", marks=failing(X6), id="flight-retitle"),
        pytest.param("alert", "no_slug", marks=failing(X6), id="alert-no_slug"),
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
    elif case == "retitle" and path == "alert":
        sim.run_until(f"{DAY_ONE} 10:45")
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
