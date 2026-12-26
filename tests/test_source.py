from __future__ import annotations

import datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.clock import WARSAW, as_local
from support.marks import failing
from support.pepper import Deal, Request
from support.sim import Sim, require
from support.steps import add_schedule, newcomers, says_blocked_since, watch

DAY = "2027-01-12"
NEXT_DAY = "2027-01-13"
SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
FEED_XML = Path(__file__).resolve().parent / "fixtures" / "feed.xml"
BOT_CHECK_HTML = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    "<body><p>Checking your browser</p></body></html>"
)
FEED_REASON = "design: the bot does not read the feed yet"
PAGE_REASON = "design: a refused group page is asked again for every digest"
X2_REASON = "X2: a page that lost a field is treated as a quiet day"
MISSING_FIELD_REASON = "design: a deal with a missing field is still shown"
COMMAND_REASON = "design: commands still ask a source that refused"


def boot(sim: Sim, when: str) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)


def feed_requests(sim: Sim, since: str | datetime.datetime | None = None) -> list[Request]:
    cutoff = as_local(since) if since is not None else None
    return [
        request
        for request in sim.site.requests
        if request.path_qs.startswith("/rss") and (cutoff is None or request.at >= cutoff)
    ]


def page_requests(sim: Sim, since: str | datetime.datetime | None = None) -> list[Request]:
    cutoff = as_local(since) if since is not None else None
    return [
        request
        for request in sim.site.requests
        if request.path_qs.startswith("/grupa") and (cutoff is None or request.at >= cutoff)
    ]


def gaps(requests: list[Request]) -> list[datetime.timedelta]:
    return [requests[index + 1].at - requests[index].at for index in range(len(requests) - 1)]


def stamps(requests: list[Request]) -> list[str]:
    return [request.at.astimezone(WARSAW).strftime("%m-%d %H:%M") for request in requests]


def minutes(delta: datetime.timedelta) -> float:
    return round(delta.total_seconds() / 60, 1)


def clock_time(request: Request) -> str:
    return request.at.astimezone(WARSAW).strftime("%H:%M")


def drop_feed_field(field: str, guids: set[str]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def drop(item: dict[str, Any]) -> dict[str, Any]:
        if item.get("guid") in guids:
            item.pop(field, None)
        return item

    return drop


def drop_thread_field(field: str, drop_ids: set[str]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def drop(thread: dict[str, Any]) -> dict[str, Any]:
        if thread.get("threadId") in drop_ids:
            thread.pop(field, None)
        return thread

    return drop


def group_deals(count: int = 5) -> list[Deal]:
    return [
        Deal(
            1400001 + index,
            f"Kubek {index + 1}",
            published=f"{DAY} 07:00",
            temperature=120,
            groups=(SLUG,),
        )
        for index in range(count)
    ]


def group_setup(sim: Sim, hours: list[int]) -> None:
    boot(sim, f"{DAY} 08:30")
    for index, hour in enumerate(hours):
        slug = f"grupa-{hour:02d}"
        sim.site.add(
            Deal(
                1400001 + index,
                f"Kubek {hour:02d}",
                published="2027-01-11 10:00",
                temperature=120,
                groups=(slug,),
            )
        )
        add_schedule(sim, f"{slug} daily {hour:02d}:30 <#{CHANNEL}>")


def run_a_day(sim: Sim) -> list[Request]:
    boot(sim, f"{DAY} 12:00")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 11:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY} 11:00", groups=("monitory",)),
        Deal(
            1400003,
            "Lot do Rzymu",
            published=f"{DAY} 11:00",
            groups=("bilety-lotnicze",),
        ),
    )
    watch(sim, "ryzen")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"monitory daily 09:00 <#{CHANNEL}>")
    mark = len(sim.site.requests)
    sim.run_until(f"{NEXT_DAY} 12:00")
    return sim.site.requests[mark:]


@failing(FEED_REASON)
def test_saved_feed_is_read(sim: Sim) -> None:
    feed_text = FEED_XML.read_text("utf-8")
    sim.site.replace(feed_text, "/rss", content_type="text/xml; charset=utf-8")
    boot(sim, "2026-12-25 20:30")
    watch(sim, "telewizor < 2300", user=2)
    watch(sim, "baseus", user=2)
    watch(sim, "wolt", user=2)
    watch(sim, "hyperx", user=2)
    watch(sim, "telewizor < 2000", user=3)
    sim.run_until("2026-12-25 21:05")
    counts = {
        (2, 1421721): len(sim.discord.delivered(1421721, user=2)),
        (2, 1421735): len(sim.discord.delivered(1421735, user=2)),
        (2, 1421734): len(sim.discord.delivered(1421734, user=2)),
        (2, 1421831): len(sim.discord.delivered(1421831, user=2)),
        (3, 1421721): len(sim.discord.delivered(1421721, user=3)),
    }
    expected = {
        (2, 1421721): 1,
        (2, 1421735): 1,
        (2, 1421734): 1,
        (2, 1421831): 1,
        (3, 1421721): 0,
    }
    assert counts == expected, f"deliveries by (user, deal): {counts}, expected {expected}"


def test_new_alert_sees_a_deal_that_left_the_feed(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    target = Deal(
        1400001,
        "Procesor Ryzen 7",
        published=f"{DAY} 08:05",
        temperature=120,
        groups=(),
    )
    sim.site.add(target, *newcomers(30, f"{DAY} 08:20"))
    sim.run_until(f"{DAY} 09:05")
    watch(sim, "ryzen")
    sim.run_until(f"{DAY} 09:35")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("shared", marks=failing(FEED_REASON), id="shared"),
        pytest.param("gap", marks=failing(FEED_REASON), id="gap"),
        pytest.param("restart", marks=failing(FEED_REASON), id="restart"),
    ],
)
def test_feed_gap_is_logged(sim: Sim, case: str) -> None:
    if case == "restart":
        boot(sim, f"{DAY} 10:00")
        sim.run_until(f"{DAY} 10:05")
        sim.site.add(*newcomers(30, f"{DAY} 11:00"))
        sim.kill()
        sim.boot(f"{DAY} 13:00")
        sim.run_until(f"{DAY} 13:05")
    else:
        boot(sim, f"{DAY} 10:00")
        count = 29 if case == "shared" else 30
        sim.site.add(*newcomers(count, f"{DAY} 10:03", spacing=0.3))
        sim.run_until(f"{DAY} 10:20")
    feed = feed_requests(sim)
    assert len(feed) >= 2, f"feed polled {len(feed)} times, expected at least 2"
    warnings = sim.logged("WARNING", since=f"{DAY} 10:00")
    if case == "shared":
        assert not warnings, (
            f"{len(warnings)} WARNING records after 29 new deals shared the feed: "
            f"{[record.getMessage()[:120] for record in warnings][:5]}"
        )
        return
    last_two = feed[-2:]
    times = [clock_time(request) for request in last_two]
    messages = [record.getMessage() for record in warnings]
    matched = [message for message in messages if all(moment in message for moment in times)]
    assert matched, (
        f"{len(warnings)} WARNING records since 10:00, none names both poll times "
        f"{' and '.join(times)}: {[message[:120] for message in messages][:5]}"
    )


@failing("design: alerts still ask /search, which robots.txt disallows")
def test_scheduled_work_never_asks_search(sim: Sim) -> None:
    requests = run_a_day(sim)
    search = [request for request in requests if request.path_qs.startswith("/search")]
    assert not search, (
        f"{len(search)} /search requests during the day, first at "
        f"{stamps(search[:1])}: {[request.path_qs for request in search][:5]}"
    )


@failing(FEED_REASON)
def test_feed_is_polled_every_fifteen_minutes(sim: Sim) -> None:
    requests = run_a_day(sim)
    feed = [request for request in requests if request.path_qs.startswith("/rss")]
    paths = sorted({request.path_qs for request in feed})
    assert paths == ["/rss/wszystkie"], f"feed request paths {paths}, expected only /rss/wszystkie"
    assert 94 <= len(feed) <= 98, f"{len(feed)} feed requests in the day, expected 94 to 98"
    deltas = gaps(feed)
    shortest = min(deltas)
    longest = max(deltas)
    assert all(
        datetime.timedelta(minutes=14) <= gap <= datetime.timedelta(minutes=16) for gap in deltas
    ), f"feed gaps ranged from {minutes(shortest)} to {minutes(longest)} min, expected 14 to 16 min"


@failing("design: a digest asks for its page again on every minute of its window")
def test_each_digest_asks_its_page_once_a_day(sim: Sim) -> None:
    requests = run_a_day(sim)
    pages = [request for request in requests if request.path_qs.startswith("/grupa")]
    counts: dict[str, int] = {}
    for request in pages:
        path = request.path_qs.split("?", 1)[0]
        counts[path] = counts.get(path, 0) + 1
    expected = {f"/grupa/{SLUG}": 1, "/grupa/monitory": 1}
    assert counts, "no group page requests during the day"
    assert all(count == 1 for count in counts.values()), (
        f"group page requests during the day: {counts}, expected every path once"
    )
    assert expected.items() <= counts.items(), (
        f"group page requests during the day: {counts}, expected at least {expected}"
    )


@failing("design: requests to Pepper are not spaced three seconds apart")
def test_requests_are_three_seconds_apart(sim: Sim) -> None:
    requests = run_a_day(sim)
    assert len(requests) >= 2, f"only {len(requests)} Pepper requests during the day"
    deltas = gaps(requests)
    shortest = min(deltas)
    worst = min(range(len(deltas)), key=lambda index: deltas[index])
    pair = requests[worst : worst + 2]
    assert shortest >= datetime.timedelta(seconds=2.99), (
        f"shortest gap between Pepper requests was {shortest.total_seconds():.2f} s between "
        f"{[request.path_qs for request in pair]} at {stamps(pair)}"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("403", marks=failing(FEED_REASON), id="403"),
        pytest.param("429", marks=failing(FEED_REASON), id="429"),
        pytest.param("bot_check", marks=failing(FEED_REASON), id="bot_check"),
    ],
)
def test_blocked_feed_is_asked_ever_more_rarely(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    outage = sim.now
    if case == "bot_check":
        sim.site.replace(BOT_CHECK_HTML, "/rss")
    else:
        sim.site.fail(int(case), "/rss")
    sim.run_until(f"{NEXT_DAY} 08:05")
    feed = feed_requests(sim, since=outage)
    assert len(feed) == 5, f"{len(feed)} feed requests during the outage: {stamps(feed)}"
    deltas = gaps(feed)
    first = deltas[0]
    assert datetime.timedelta(hours=1) <= first <= datetime.timedelta(hours=1, minutes=16), (
        f"first gap after the feed was refused was {minutes(first)} min: {stamps(feed)}"
    )
    later = deltas[1:]
    assert all(
        datetime.timedelta(hours=6) <= gap <= datetime.timedelta(hours=6, minutes=16)
        for gap in later
    ), f"gaps after the first were {[minutes(gap) for gap in later]} min: {stamps(feed)}"


@pytest.mark.parametrize(
    ("retry_after", "low_minutes"),
    [
        pytest.param(7200, 120, marks=failing(FEED_REASON), id="7200"),
        pytest.param(60, 60, marks=failing(FEED_REASON), id="60"),
    ],
)
def test_retry_after_is_respected(sim: Sim, retry_after: int, low_minutes: int) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    outage = sim.now
    sim.site.fail(429, "/rss", retry_after=retry_after)
    sim.run_until(f"{DAY} 13:05")
    feed = feed_requests(sim, since=outage)
    assert len(feed) >= 2, (
        f"{len(feed)} feed requests after a 429 with retry_after {retry_after}: {stamps(feed)}"
    )
    first = gaps(feed)[0]
    low = datetime.timedelta(minutes=low_minutes)
    high = datetime.timedelta(minutes=low_minutes + 16)
    assert low <= first <= high, (
        f"first gap after a 429 with retry_after {retry_after} was {minutes(first)} min, "
        f"expected {low_minutes} to {low_minutes + 16} min"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("503", marks=failing(FEED_REASON), id="503"),
        pytest.param("timeout", marks=failing(FEED_REASON), id="timeout"),
    ],
)
def test_feed_error_waits_for_the_next_poll(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    outage = sim.now
    if case == "timeout":
        sim.site.timeout("/rss")
    else:
        sim.site.fail(int(case), "/rss")
    sim.run_until(f"{DAY} 10:50")
    feed = feed_requests(sim, since=outage)
    assert len(feed) == 3, f"{len(feed)} feed requests during the outage: {stamps(feed)}"
    deltas = gaps(feed)
    assert all(
        datetime.timedelta(minutes=14) <= gap <= datetime.timedelta(minutes=16) for gap in deltas
    ), f"gaps between feed requests were {[minutes(gap) for gap in deltas]} min: {stamps(feed)}"


@failing(FEED_REASON)
def test_restart_does_not_ask_a_blocked_feed_again(sim: Sim) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 12:00")
    sim.kill()
    sim.boot(f"{DAY} 12:01")
    sim.run_until(f"{DAY} 17:00")
    early = len(feed_requests(sim, since=f"{DAY} 12:01"))
    sim.run_until(f"{DAY} 17:35")
    after = feed_requests(sim, since=f"{DAY} 12:01")
    assert (early, len(after)) == (0, 1), (
        f"{early} feed requests from 12:01 to 17:00 and {len(after)} from 12:01 to 17:35, "
        f"expected 0 and 1: {stamps(after)}"
    )


@failing(PAGE_REASON)
def test_blocked_group_pages_are_asked_ever_more_rarely(sim: Sim) -> None:
    group_setup(sim, list(range(9, 24)) + list(range(0, 5)))
    sim.run_until(f"{DAY} 09:10")
    outage = sim.now
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{NEXT_DAY} 23:00")
    pages = page_requests(sim, since=outage)
    assert len(pages) == 4, f"{len(pages)} page requests since 09:10: {stamps(pages)}"
    deltas = gaps(pages)
    bounds = [
        (
            datetime.timedelta(hours=1) - datetime.timedelta(seconds=2),
            datetime.timedelta(hours=2, minutes=10),
        ),
        (datetime.timedelta(hours=6), datetime.timedelta(hours=7, minutes=10)),
        (datetime.timedelta(hours=24), datetime.timedelta(hours=25, minutes=10)),
    ]
    for index in range(3):
        low, high = bounds[index]
        assert low <= deltas[index] <= high, (
            f"gap {index + 1} between blocked page requests was "
            f"{minutes(deltas[index])} min: {stamps(pages)}"
        )


@failing(PAGE_REASON)
def test_longer_retry_after_wins_for_group_pages(sim: Sim) -> None:
    group_setup(sim, list(range(9, 15)))
    sim.run_until(f"{DAY} 09:10")
    outage = sim.now
    sim.site.fail(429, "/grupa", retry_after=9000)
    sim.run_until(f"{DAY} 14:50")
    pages = page_requests(sim, since=outage)
    assert len(pages) >= 2, (
        f"{len(pages)} page requests since 09:10 after a 429 with retry_after 9000: {stamps(pages)}"
    )
    first = gaps(pages)[0]
    low = datetime.timedelta(hours=2, minutes=29)
    high = datetime.timedelta(hours=3, minutes=10)
    assert low <= first <= high, (
        f"first gap after a 429 with retry_after 9000 was {minutes(first)} min, "
        f"expected 149 to 190 min: {stamps(pages)}"
    )


def test_server_error_on_group_pages_is_not_a_block(sim: Sim) -> None:
    group_setup(sim, list(range(9, 15)))
    sim.run_until(f"{DAY} 09:10")
    outage = sim.now
    sim.site.fail(503, "/grupa")
    sim.run_until(f"{DAY} 14:50")
    pages = page_requests(sim, since=outage)
    requested = {request.path_qs.split("?", 1)[0] for request in pages}
    expected = {f"/grupa/grupa-{hour:02d}" for hour in range(9, 15)}
    missing = sorted(expected - requested)
    assert not missing, (
        f"group pages never requested since 09:10 after 503 errors: {missing}; "
        f"requested {sorted(requested)}"
    )


@failing(PAGE_REASON)
def test_blocked_group_page_is_asked_only_for_a_digest(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    sim.site.add(Deal(1400001, "Procesor Ryzen 7", published="2027-01-11 10:00", groups=(SLUG,)))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:50")
    outage = sim.now
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 23:00")
    pages = page_requests(sim, since=outage)
    assert len(pages) == 1, f"{len(pages)} page requests since 08:50: {stamps(pages)}"


@pytest.mark.parametrize(
    "field",
    [
        pytest.param("title", marks=failing(FEED_REASON), id="title"),
        pytest.param("link", marks=failing(FEED_REASON), id="link"),
        pytest.param("pubDate", marks=failing(FEED_REASON), id="pubDate"),
        pytest.param("no_items", marks=failing(FEED_REASON), id="no_items"),
        pytest.param("not_xml", marks=failing(FEED_REASON), id="not_xml"),
    ],
)
def test_feed_without_a_required_field_is_an_error(sim: Sim, field: str) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    outage = sim.now
    if field in ("title", "link", "pubDate"):
        guids = {deal.url for deal in sim.site.filler[:16]}
        sim.site.feed_filters.append(drop_feed_field(field, guids))
    elif field == "no_items":
        head = FEED_XML.read_text("utf-8").split("<item>", 1)[0] + "</channel></rss>"
        sim.site.replace(head, "/rss", content_type="text/xml; charset=utf-8")
    else:
        sim.site.replace("<rss><channel>", "/rss", content_type="text/xml; charset=utf-8")
    sim.run_until(f"{DAY} 10:20")
    errors = sim.logged("ERROR", since=outage)
    assert errors, f"feed case {field} left {len(errors)} ERROR records since 10:05"


@pytest.mark.parametrize(
    "field",
    [
        pytest.param("title", marks=failing(MISSING_FIELD_REASON), id="title"),
        pytest.param("link", marks=failing(MISSING_FIELD_REASON), id="link"),
        pytest.param("pubDate", marks=failing(MISSING_FIELD_REASON), id="pubDate"),
    ],
)
def test_one_bad_feed_item_is_skipped_and_logged(sim: Sim, field: str) -> None:
    boot(sim, f"{DAY} 10:00")
    watch(sim, "ryzen")
    good = Deal(
        1400001,
        "Procesor Ryzen 7",
        published=f"{DAY} 10:03",
        temperature=120,
        groups=(),
    )
    bad = Deal(
        1400002,
        "Procesor Ryzen 8",
        published=f"{DAY} 10:03",
        temperature=120,
        groups=(),
        feed_patch={field: None},
    )
    sim.site.add(good, bad)
    sim.run_until(f"{DAY} 10:20")
    got = sim.discord.delivered(good, user=2)
    assert len(got) == 1, f"good deal {good.id} delivered {len(got)} times, expected 1"
    bad_got = sim.discord.delivered(bad, user=2)
    assert not bad_got, (
        f"bad deal {bad.id} missing {field!r} delivered {len(bad_got)} times, expected 0"
    )
    warnings = sim.logged("WARNING", since=f"{DAY} 10:05")
    errors = sim.logged("ERROR", since=f"{DAY} 10:05")
    assert warnings, f"no WARNING record since 10:05 after a bad {field}"
    assert not errors, f"{len(errors)} ERROR records since 10:05 after a bad {field}, expected none"


@pytest.mark.parametrize(
    "field",
    [
        pytest.param("temperature", marks=failing(X2_REASON), id="temperature"),
        pytest.param("publishedAt", marks=failing(X2_REASON), id="publishedAt"),
        pytest.param("title", marks=failing(X2_REASON), id="title"),
        pytest.param("threadId", marks=failing(X2_REASON), id="threadId"),
    ],
)
def test_page_without_a_required_field_is_an_error(sim: Sim, field: str) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(
        Deal(1400100, "Lot do Rzymu", published=f"{DAY} 07:00", groups=("bilety-lotnicze",)),
        *group_deals(5),
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    drop_ids = {str(1400001 + index) for index in range(3)}
    sim.site.thread_filters.append(drop_thread_field(field, drop_ids))
    sim.run_until(f"{DAY} 09:10")
    errors = sim.logged("ERROR")
    assert errors, f"3 of 5 threads missing {field!r} left {len(errors)} ERROR records"


@pytest.mark.parametrize(
    "field",
    [
        pytest.param("temperature", marks=failing(MISSING_FIELD_REASON), id="temperature"),
        pytest.param("publishedAt", marks=failing(MISSING_FIELD_REASON), id="publishedAt"),
        pytest.param("title", marks=failing(MISSING_FIELD_REASON), id="title"),
        pytest.param("threadId", marks=failing(MISSING_FIELD_REASON), id="threadId"),
    ],
)
def test_one_bad_thread_is_skipped_and_logged(sim: Sim, field: str) -> None:
    boot(sim, f"{DAY} 08:00")
    deals = group_deals(5)
    sim.site.add(
        Deal(1400100, "Lot do Rzymu", published=f"{DAY} 07:00", groups=("bilety-lotnicze",)),
        *deals,
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.thread_filters.append(drop_thread_field(field, {str(deals[0].id)}))
    sim.run_until(f"{DAY} 09:10")
    good = deals[1:]
    counts = {deal.id: len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in good}
    expected = {deal.id: 1 for deal in good}
    assert counts == expected, f"deliveries for the four good threads {counts}, expected {expected}"
    bad_got = sim.discord.delivered(deals[0], channel=CHANNEL)
    assert not bad_got, (
        f"bad thread {deals[0].id} missing {field!r} delivered {len(bad_got)} times to channel "
        f"{CHANNEL}, expected 0"
    )
    warnings = sim.logged("WARNING", since=f"{DAY} 09:00")
    errors = sim.logged("ERROR", since=f"{DAY} 09:00")
    assert warnings, f"no WARNING record after one bad thread missing {field!r}"
    assert not errors, (
        f"{len(errors)} ERROR records after one bad thread missing {field!r}, expected none"
    )


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("p hot", marks=failing(COMMAND_REASON), id="hot"),
        pytest.param("p group:podzespoly-komputerowe", marks=failing(COMMAND_REASON), id="group"),
    ],
)
def test_blocked_page_commands_do_not_ask_again(sim: Sim, command: str) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 07:00", groups=(SLUG,)))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(403, exclude="/rss")
    sim.run_until(f"{DAY} 09:10")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(3, command)
    new_requests = sim.site.requests[mark_requests:]
    offending = [
        request
        for request in new_requests
        if request.path_qs.split("?", 1)[0] == "/" or request.path_qs.startswith("/grupa")
    ]
    assert not offending, (
        f"{len(offending)} page or '/' requests after {command!r}: "
        f"{[(request.path_qs, request.status) for request in offending]}"
    )
    replies = [
        message for message in sim.discord.messages[mark_messages:] if message.kind == "reply"
    ]
    refused = [request for request in sim.site.requests if request.status == 403]
    require(refused, "no Pepper request was refused with 403 before the command")
    moment = refused[0].at
    assert any(says_blocked_since(message.text, moment) for message in replies), (
        f"{len(replies)} replies after {command!r}, none says blocked since "
        f"{moment.astimezone(WARSAW):%Y-%m-%d %H:%M}: {[message.text[:100] for message in replies]}"
    )


@failing("design: the search command still asks /search")
def test_search_command_uses_the_kept_feed_deals(sim: Sim) -> None:
    boot(sim, f"{DAY} 10:00")
    deal = Deal(
        1400001,
        "Procesor Ryzen 7",
        published=f"{DAY} 09:50",
        temperature=10,
        groups=(),
    )
    sim.site.add(deal)
    sim.run_until(f"{DAY} 10:16")
    sim.site.add(*newcomers(30, f"{DAY} 10:20"))
    sim.run_until(f"{DAY} 11:20")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(3, "p ryzen")
    new_requests = sim.site.requests[mark_requests:]
    search = [request for request in new_requests if request.path_qs.startswith("/search")]
    assert not search, (
        f"{len(search)} /search requests after 'p ryzen': {[request.path_qs for request in search]}"
    )
    replies = [
        message for message in sim.discord.messages[mark_messages:] if message.kind == "reply"
    ]
    assert any(reply.shows(deal) for reply in replies), (
        f"{len(replies)} replies after 'p ryzen', none shows deal {deal.id}: "
        f"{[message.text[:100] for message in replies]}"
    )
