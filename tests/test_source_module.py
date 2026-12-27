from __future__ import annotations

import asyncio
import datetime
import email.utils
import json
import sys
from typing import Any, cast

import aiohttp
import pytest
from aiohttp.helpers import sentinel
from support.clock import local
from support.pepper import Deal, group_page
from support.sim import Sim
from support.steps import add_schedule, newcomers

DAY = "2027-01-12"
SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
BOT_CHECK_HTML = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    "<body><p>Checking your browser</p></body></html>"
)
NEW_LAYOUT_HTML = group_page().replace("ThreadMainListItemNormalizer", "ThreadCardNext")


def feed_status(sim: Sim) -> Any:
    return sim.call(lambda bot: bot.source.status()).feed


def pages_status(sim: Sim) -> Any:
    return sim.call(lambda bot: bot.source.status()).pages


def refused(sim: Sim, status: int) -> list[Any]:
    return [request for request in sim.site.requests if request.status == status]


def unavailable(sim: Sim) -> Any:
    return cast(Any, sys.modules["utils.source"]).SourceUnavailable


def unknown_group(sim: Sim) -> Any:
    return cast(Any, sys.modules["utils.source"]).UnknownGroup


def page_requests(sim: Sim, mark: int) -> list[Any]:
    return [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs.startswith("/grupa") or request.path_qs == "/"
    ]


def redirect_path(
    sim: Sim, path: str, location: str
) -> list[tuple[str, datetime.datetime]]:
    original = sim.site.handle
    seen: list[tuple[str, datetime.datetime]] = []

    async def handle(
        session: Any, method: str, url: Any, timeout: Any = sentinel
    ) -> tuple[int, bytes, dict[str, str]]:
        seen.append((url.path, sim.now))
        if url.path == path:
            return 301, b"", {"Location": location}
        result: tuple[int, bytes, dict[str, str]] = await original(
            session, method, url, timeout
        )
        return result

    sim.monkeypatch.setattr(sim.site, "handle", handle)
    return seen


def test_new_deals_returns_a_deal_with_its_fields(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    added = Deal(
        1400001,
        "Procesor Ryzen 7",
        published=f"{DAY} 09:55",
        price=199.5,
        merchant="x-kom",
        category="Elektronika",
        description="Opis okazji",
    )
    sim.site.add(added)
    deals = sim.call(lambda bot: bot.source.new_deals())
    found = [item for item in deals if item.thread_id == added.id]
    assert len(found) == 1, (
        f"deal {added.id} found {len(found)} times among {len(deals)} kept deals"
    )
    item = found[0]
    assert item.title == added.title, f"title {item.title!r}"
    assert item.link == added.url, f"link {item.link!r}, expected {added.url!r}"
    assert item.posted_at == local(f"{DAY} 09:55"), f"posted_at {item.posted_at}"
    assert item.price == 199.5, f"price {item.price!r}"
    assert item.merchant == "x-kom", f"merchant {item.merchant!r}"
    assert item.description == "Opis okazji", f"description {item.description!r}"
    assert item.category == "Elektronika", f"category {item.category!r}"
    picture = item.picture or ""
    assert picture.endswith(f"/{added.id}_1.jpg"), f"picture {item.picture!r}"
    extra = (item.temperature, item.expired, item.voucher_code, item.previous_price)
    assert extra == (None, None, None, None), f"feed deal carries extra fields {extra}"


def test_deal_that_left_the_feed_stays_in_kept_deals(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    gone = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50")
    sim.site.add(gone)
    sim.call(lambda bot: bot.source.new_deals())
    sim.site.remove(gone)
    sim.site.add(*newcomers(30, f"{DAY} 10:00", spacing=0.01))
    sim.call(lambda bot: bot.source.new_deals())
    kept = sim.call(lambda bot: bot.source.kept_deals())
    ids = {item.thread_id for item in kept}
    assert gone.id in ids, (
        f"deal {gone.id} left the feed but is missing from {len(kept)} kept deals"
    )


def test_kept_deals_survive_a_restart(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    gone = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50")
    sim.site.add(gone)
    sim.call(lambda bot: bot.source.new_deals())
    sim.site.remove(gone)
    sim.site.add(*newcomers(30, f"{DAY} 10:00", spacing=0.01))
    sim.call(lambda bot: bot.source.new_deals())
    sim.kill()
    sim.boot(f"{DAY} 10:20")
    kept = sim.call(lambda bot: bot.source.kept_deals())
    ids = {item.thread_id for item in kept}
    assert gone.id in ids, (
        f"after a restart deal {gone.id} is missing from {len(kept)} kept deals"
    )


def test_edited_deal_moved_to_vouchers_stays_one_deal(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    changed = Deal(1400001, "Kupon testowy", published=f"{DAY} 09:50")
    sim.site.add(changed)
    sim.call(lambda bot: bot.source.new_deals())
    changed.title = "Nowy kupon testowy"
    changed.voucher = True
    sim.call(lambda bot: bot.source.new_deals())
    kept = sim.call(lambda bot: bot.source.kept_deals())
    mine = [item for item in kept if item.thread_id == changed.id]
    assert len(mine) == 1, (
        f"deal {changed.id} appears {len(mine)} times among {len(kept)} kept deals"
    )
    assert mine[0].title == "Nowy kupon testowy", f"title {mine[0].title!r}"
    assert mine[0].link == changed.url, f"link {mine[0].link!r}, expected {changed.url!r}"


def test_kept_deals_keeps_only_deals_within_max_age(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    old = Deal(1400001, "Stary procesor", published=f"{DAY} 09:00")
    fresh = Deal(1400002, "Nowy procesor", published=f"{DAY} 09:55")
    sim.site.add(old, fresh)
    sim.call(lambda bot: bot.source.new_deals())
    kept = sim.call(
        lambda bot: bot.source.kept_deals(datetime.timedelta(minutes=30))
    )
    ids = {item.thread_id for item in kept}
    assert fresh.id in ids, f"deal {fresh.id} posted minutes ago is not in {ids}"
    assert old.id not in ids, f"deal {old.id} posted an hour ago is in {ids}"


def test_rows_older_than_sixty_days_are_deleted(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    stale = (sim.now - datetime.timedelta(days=61)).timestamp()

    async def insert_stale(bot: Any) -> None:
        await bot.db.conn.execute(
            "INSERT INTO feed_deals (thread_id, title, link, posted_at, description,"
            " seen_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                990001,
                "Stara okazja",
                "https://www.pepper.pl/promocje/stara-990001",
                stale,
                "",
                stale,
            ),
        )
        await bot.db.conn.commit()

    sim.call(insert_stale)
    sim.run_until(f"{DAY} 10:16")
    rows = sim.sql("SELECT thread_id FROM feed_deals WHERE thread_id = ?", 990001)
    assert not rows, f"row older than sixty days still in feed_deals: {rows}"


def test_blocked_feed_refuses_without_a_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    kept_deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55")
    sim.site.add(kept_deal)
    sim.run_until(f"{DAY} 10:16")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:31")
    refusals = refused(sim, 403)
    assert refusals, "no feed request was refused with 403"
    mark = len(sim.site.requests)
    errors_before = len(sim.logged("ERROR"))
    unavailable = cast(Any, sys.modules["utils.source"]).SourceUnavailable
    with pytest.raises(unavailable) as caught:
        sim.call(lambda bot: bot.source.new_deals())
    error = caught.value
    assert type(error).__name__ == "SourceUnavailable", f"raised {type(error).__name__}"
    assert getattr(error, "problem", None) == "blocked", (
        f"problem {getattr(error, 'problem', None)!r}"
    )
    assert getattr(error, "since", None) == refusals[0].at, (
        f"since {getattr(error, 'since', None)} is not the refusal at {refusals[0].at}"
    )
    assert len(sim.site.requests) == mark, (
        f"{len(sim.site.requests) - mark} requests made while blocked"
    )
    assert len(sim.logged("ERROR")) == errors_before, "a refusal without a request logged"
    kept = sim.call(lambda bot: bot.source.kept_deals())
    ids = {item.thread_id for item in kept}
    assert kept_deal.id in ids, f"kept_deals lost deal {kept_deal.id} while blocked"


def test_status_reports_a_readable_feed(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    status = sim.call(lambda bot: bot.source.status())
    feed = status.feed
    assert feed.state == "ok", f"state {feed.state!r}"
    assert feed.failures == 0, f"failures {feed.failures}"
    assert feed.next_attempt is None, f"next_attempt {feed.next_attempt}"
    assert feed.last_read is not None, "last_read is None after a readable poll"
    assert feed.since == feed.last_read, (
        f"since {feed.since} differs from last_read {feed.last_read}"
    )
    pages = status.pages
    pages_fields = (pages.state, pages.since, pages.failures, pages.last_read)
    assert pages_fields == ("ok", None, 0, None), f"pages status {pages}"


def test_status_reports_blocked_feed_failures(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    refusals = refused(sim, 403)
    first = feed_status(sim)
    assert len(refusals) == 1, f"{len(refusals)} refusals by 10:16"
    assert (first.state, first.failures) == ("blocked", 1), f"first status {first}"
    assert first.since == refusals[0].at, (
        f"since {first.since} is not the first refusal at {refusals[0].at}"
    )
    assert local(f"{DAY} 11:15") <= first.next_attempt < local(f"{DAY} 11:16"), (
        f"next_attempt {first.next_attempt} is not an hour after the first refusal"
    )
    sim.run_until(f"{DAY} 11:16")
    second = feed_status(sim)
    refusals = refused(sim, 403)
    assert len(refusals) == 2, f"{len(refusals)} refusals by 11:16"
    assert (second.state, second.failures) == ("blocked", 2), f"second status {second}"
    assert second.since == first.since, (
        f"since moved from {first.since} to {second.since} on a second refusal"
    )


def test_status_reports_an_unreadable_feed(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.replace("<rss><channel>", "/rss", content_type="text/xml; charset=utf-8")
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "unreadable", f"state {feed.state!r}"
    assert feed.failures == 1, f"failures {feed.failures}"
    assert feed.next_attempt is None, f"next_attempt {feed.next_attempt}"
    assert feed.last_read is not None, "last_read lost after an unreadable poll"
    errors = sim.logged("ERROR", since=f"{DAY} 10:05")
    assert any("unreadable" in record.getMessage() for record in errors), (
        f"no ERROR names the unreadable feed: {[r.getMessage()[:80] for r in errors]}"
    )


def test_status_reports_a_down_feed(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(503, "/rss")
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "down", f"state {feed.state!r}"
    assert feed.failures == 1, f"failures {feed.failures}"
    assert feed.next_attempt is None, f"next_attempt {feed.next_attempt}"
    warnings = sim.logged("WARNING", since=f"{DAY} 10:05")
    errors = sim.logged("ERROR", since=f"{DAY} 10:05")
    assert warnings, "a 503 logged no WARNING"
    assert not errors, f"a 503 logged {len(errors)} ERROR records before three hours"


def test_status_survives_a_restart(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    before = feed_status(sim)
    mark = len(sim.site.requests)
    sim.kill()
    sim.boot(f"{DAY} 10:20")
    sim.run_until(f"{DAY} 10:40")
    after = feed_status(sim)
    fields = (after.state, after.since, after.failures, after.last_read, after.next_attempt)
    expected = (before.state, before.since, before.failures, before.last_read, before.next_attempt)
    assert fields == expected, f"status changed across a restart: {before} -> {after}"
    feed = [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs.startswith("/rss")
    ]
    assert not feed, f"{len(feed)} feed requests after restart while still blocked"


def test_server_error_while_blocked_keeps_the_block(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    blocked = feed_status(sim)
    sim.site.fail(503, "/rss")
    sim.run_until(f"{DAY} 11:16")
    after = feed_status(sim)
    fields = (after.state, after.failures, after.since, after.next_attempt)
    expected = ("blocked", blocked.failures, blocked.since, blocked.next_attempt)
    assert fields == expected, f"a 503 while blocked changed the state: {blocked} -> {after}"
    server_errors = refused(sim, 503)
    assert len(server_errors) == 1, f"{len(server_errors)} requests got 503 by 11:16"
    sim.run_until(f"{DAY} 11:31")
    server_errors = refused(sim, 503)
    assert len(server_errors) == 2, (
        f"{len(server_errors)} requests got 503 by 11:31, expected the next poll to ask again"
    )


def test_retry_after_http_date_is_respected(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    retry_when = local(f"{DAY} 12:05").astimezone(datetime.timezone.utc)
    header = email.utils.format_datetime(retry_when, usegmt=True)
    sim.site.fail(429, "/rss", retry_after=cast(Any, header))
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "blocked", f"state {feed.state!r}"
    assert feed.next_attempt == retry_when, (
        f"next_attempt {feed.next_attempt}, expected the Retry-After date {retry_when}"
    )
    sim.run_until(f"{DAY} 12:04")
    refusals = refused(sim, 429)
    assert len(refusals) == 1, f"{len(refusals)} feed refusals by 12:04"
    sim.run_until(f"{DAY} 12:20")
    refusals = refused(sim, 429)
    assert len(refusals) == 2, (
        f"{len(refusals)} feed refusals by 12:20, expected one after {retry_when}"
    )


def test_three_hours_of_server_errors_log_one_error(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(503, "/rss")
    sim.run_until(f"{DAY} 14:00")
    errors = sim.logged("ERROR", since=f"{DAY} 10:05")
    assert len(errors) == 1, (
        f"{len(errors)} ERROR records during three hours of 503: "
        f"{[record.getMessage()[:80] for record in errors]}"
    )
    assert "down" in errors[0].getMessage(), (
        f"ERROR record {errors[0].getMessage()!r} does not name the down feed"
    )


def test_poll_that_comes_early_waits_for_next_attempt(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(429, "/rss", retry_after=7230)
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "blocked", f"state {feed.state!r}"
    target = feed.next_attempt
    retry = cast(Any, sys.modules["utils.source"]).SourceUnavailable
    mark = len(sim.site.requests)
    sim.run_until(target - datetime.timedelta(seconds=20))
    with pytest.raises(retry):
        sim.call(lambda bot: bot.source.new_deals())
    added = [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs.startswith("/rss")
    ]
    assert len(added) == 1, f"{len(added)} feed requests after an early poll"
    assert added[0].at >= target, (
        f"the early poll asked at {added[0].at}, before next_attempt {target}"
    )


def test_two_reads_of_a_refusing_feed_make_one_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    mark = len(sim.site.requests)

    async def two_reads(bot: Any) -> list[Any]:
        results: list[Any] = list(
            await asyncio.gather(
                bot.source.new_deals(), bot.source.new_deals(), return_exceptions=True
            )
        )
        return results

    results = sim.call(two_reads)
    added = sim.site.requests[mark:]
    assert len(added) == 1, (
        f"{len(added)} requests made by two simultaneous readers: "
        f"{[(request.path_qs, request.status) for request in added]}"
    )
    problems = [getattr(result, "problem", None) for result in results]
    assert problems == ["blocked", "blocked"], f"results were {results}"
    first_since = getattr(results[0], "since", None)
    second_since = getattr(results[1], "since", None)
    assert first_since is not None, f"the first refusal has no since: {results[0]}"
    assert first_since == second_since, (
        f"the two refusals began at {first_since} and {second_since}"
    )


def test_request_gate_spaces_turns_three_seconds(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")

    async def two_turns(bot: Any) -> tuple[float, float]:
        gate = bot.source.gate
        loop = asyncio.get_running_loop()
        async with gate.turn():
            pass
        ended = loop.time()
        async with gate.turn():
            started = loop.time()
        return ended, started

    ended, started = sim.call(two_turns)
    gap = started - ended
    assert gap >= 3.0, f"second turn started {gap:.3f} s after the first ended"


def test_request_gate_counts_from_the_end_of_a_failed_turn(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")

    async def failed_then_turn(bot: Any) -> tuple[float, float]:
        gate = bot.source.gate
        loop = asyncio.get_running_loop()
        ended = 0.0
        try:
            async with gate.turn():
                raise ValueError("boom")
        except ValueError:
            ended = loop.time()
        async with gate.turn():
            started = loop.time()
        return ended, started

    ended, started = sim.call(failed_then_turn)
    gap = started - ended
    assert gap >= 3.0, f"second turn started {gap:.3f} s after a failed turn ended"


def test_blocked_feed_answering_503_for_hours_logs_warnings(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    mark = len(sim.logs)
    sim.site.fail(503, "/rss")
    sim.run_until(f"{DAY} 14:30")
    server_errors = refused(sim, 503)
    warnings = sim.logged("WARNING", since=mark)
    errors = sim.logged("ERROR", since=mark)
    assert server_errors, "no feed request got 503 while the feed was blocked"
    assert warnings, (
        f"{len(server_errors)} 503 answers while blocked logged {len(warnings)} WARNING records"
    )
    assert not errors, (
        f"{len(server_errors)} 503 answers over three hours while blocked logged "
        f"{len(errors)} ERROR records: {[record.getMessage()[:80] for record in errors]}"
    )


def test_blocked_feed_that_answers_again_is_readable(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    blocked = feed_status(sim)
    mark = len(sim.logs)
    sim.site.heal()
    sim.run_until(f"{DAY} 11:16")
    infos = [record.getMessage() for record in sim.logged("INFO", since=mark)]
    feed = feed_status(sim)
    assert any("readable again" in message for message in infos), (
        f"{len(infos)} INFO records after the feed answered again, none says readable again: "
        f"{infos[:5]}"
    )
    fields = (feed.state, feed.failures, feed.next_attempt)
    assert fields == ("ok", 0, None), f"status after the feed answered again is {feed}"
    assert feed.since is not None, f"since is None after the feed answered again: {feed}"
    assert feed.since != blocked.since, (
        f"since stayed at the blocked moment {blocked.since} instead of moving to {feed.since}"
    )
    assert feed.since == feed.last_read, (
        f"since {feed.since} differs from last_read {feed.last_read}"
    )


def answer_feed(sim: Sim, status: int, body: bytes, headers: dict[str, str]) -> None:
    original = sim.site.handle

    async def handle(
        session: Any, method: str, url: Any, timeout: Any = sentinel
    ) -> tuple[int, bytes, dict[str, str]]:
        if url.path == "/rss/wszystkie":
            return status, body, headers
        result: tuple[int, bytes, dict[str, str]] = await original(session, method, url, timeout)
        return result

    sim.monkeypatch.setattr(sim.site, "handle", handle)


def break_body_read(sim: Sim) -> None:
    original = aiohttp.ClientResponse.read

    async def read(self: aiohttp.ClientResponse) -> bytes:
        if self.url.path.startswith("/rss"):
            raise aiohttp.ClientPayloadError("body cannot be read")
        result: bytes = await original(self)
        return result

    sim.monkeypatch.setattr(aiohttp.ClientResponse, "read", read)


def test_refusal_with_an_unreadable_body_is_blocked(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    break_body_read(sim)
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert (feed.state, feed.failures) == ("blocked", 1), f"feed status {feed}"


def test_feed_with_an_unreadable_body_is_down(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    break_body_read(sim)
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert (feed.state, feed.failures) == ("down", 1), f"feed status {feed}"


def test_overflowing_retry_after_date_is_ignored(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    answer_feed(
        sim,
        429,
        b"",
        {
            "Content-Type": "text/html",
            "Retry-After": "Fri, 25 Dec 2026 14:40:24 +999999999999999",
        },
    )
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert (feed.state, feed.failures) == ("blocked", 1), f"feed status {feed}"
    assert feed.next_attempt is not None, f"next_attempt is None: {feed}"
    assert local(f"{DAY} 11:15") <= feed.next_attempt < local(f"{DAY} 11:16"), (
        f"next_attempt {feed.next_attempt} is not the one hour pacing step"
    )


def test_unparseable_redirect_location_is_blocked(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    answer_feed(sim, 301, b"", {"Location": "https://[bad"})
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert (feed.state, feed.failures) == ("blocked", 1), f"feed status {feed}"


def test_redirect_with_an_impossible_port_is_down(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    answer_feed(
        sim, 301, b"", {"Location": "https://www.pepper.pl:99999999999999/rss/wszystkie"}
    )
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert (feed.state, feed.failures) == ("down", 1), f"feed status {feed}"


def test_parser_crash_is_unreadable_and_leaves_a_state_row(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    source_module = sys.modules["utils.source"]
    unavailable = cast(Any, source_module).SourceUnavailable

    def crash(text: str) -> Any:
        raise RuntimeError("parser gave up")

    sim.monkeypatch.setattr(source_module, "parse_feed", crash)
    with pytest.raises(unavailable):
        sim.call(lambda bot: bot.source.new_deals())
    feed = feed_status(sim)
    errors = [record.getMessage() for record in sim.logged("ERROR", since=f"{DAY} 10:05")]
    assert feed.state == "unreadable", f"feed state {feed.state!r}"
    assert any("RuntimeError" in message for message in errors), (
        f"no ERROR names the parser error type: {errors}"
    )


def test_bot_check_200_honours_retry_after(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    answer_feed(
        sim,
        200,
        b"<!DOCTYPE html><html><body>checking</body></html>",
        {"Content-Type": "text/html", "Retry-After": "7200"},
    )
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "blocked", f"feed state {feed.state!r}"
    assert feed.next_attempt is not None, f"next_attempt is None: {feed}"
    assert local(f"{DAY} 12:15") <= feed.next_attempt < local(f"{DAY} 12:16"), (
        f"next_attempt {feed.next_attempt} does not honour Retry-After 7200"
    )


def test_redirect_elsewhere_honours_retry_after(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    answer_feed(
        sim,
        301,
        b"",
        {"Location": "https://example.com/", "Retry-After": "7200"},
    )
    sim.run_until(f"{DAY} 10:16")
    feed = feed_status(sim)
    assert feed.state == "blocked", f"feed state {feed.state!r}"
    assert feed.next_attempt is not None, f"next_attempt is None: {feed}"
    assert local(f"{DAY} 12:15") <= feed.next_attempt < local(f"{DAY} 12:16"), (
        f"next_attempt {feed.next_attempt} does not honour Retry-After 7200"
    )


def test_future_posted_date_is_stored_as_the_poll_time(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    ahead = email.utils.format_datetime(
        local(f"{DAY} 12:00").astimezone(datetime.timezone.utc)
    )
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55")

    def stamp_future(item: dict[str, Any]) -> dict[str, Any]:
        if item.get("guid") == deal.url:
            item["pubDate"] = ahead
        return item

    sim.site.feed_filters.append(stamp_future)
    sim.site.add(deal)
    sim.run_until(f"{DAY} 10:16")
    rows = sim.sql("SELECT posted_at FROM feed_deals WHERE thread_id = ?", deal.id)
    assert len(rows) == 1, f"deal {deal.id} left {len(rows)} rows in feed_deals"
    stored = datetime.datetime.fromtimestamp(float(rows[0][0]), tz=datetime.timezone.utc)
    early = local(f"{DAY} 10:15").astimezone(datetime.timezone.utc)
    late = local(f"{DAY} 10:16").astimezone(datetime.timezone.utc)
    assert early <= stored <= late, (
        f"posted_at stored as {stored}, expected the poll time between {early} and {late}"
    )


def test_group_returns_deals_with_page_fields(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    normal = Deal(
        1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", price=119,
        temperature=120, groups=(SLUG,),
    )
    free = Deal(
        1400002, "Kubek za darmo", published=f"{DAY} 09:56", price=0,
        temperature=80, groups=(SLUG,),
    )
    unpriced = Deal(
        1400003, "Kubek bez ceny", published=f"{DAY} 09:57", price=None,
        temperature=70, groups=(SLUG,),
    )
    expired = Deal(
        1400004, "Fotel biurowy", published=f"{DAY} 09:58", price=50,
        temperature=60, groups=(SLUG,), expired=True,
    )
    sim.site.add(normal, free, unpriced, expired)
    deals = sim.call(lambda bot: bot.source.group(SLUG))
    by_id = {deal.thread_id: deal for deal in deals}
    assert [deal.thread_id for deal in deals] == [
        normal.id, free.id, unpriced.id, expired.id,
    ], f"page order was {[deal.thread_id for deal in deals]}"
    assert by_id[normal.id].title == normal.title, f"title {by_id[normal.id].title!r}"
    assert by_id[normal.id].link == normal.url, f"link {by_id[normal.id].link!r}"
    assert by_id[normal.id].price == 119.0, f"price {by_id[normal.id].price!r}"
    assert by_id[normal.id].temperature == 120.0, (
        f"temperature {by_id[normal.id].temperature!r}"
    )
    assert by_id[free.id].price == 0.0, f"free price {by_id[free.id].price!r}"
    assert by_id[unpriced.id].price is None, f"unpriced price {by_id[unpriced.id].price!r}"
    flags = {deal.thread_id: deal.expired for deal in deals}
    expected = {normal.id: False, free.id: False, unpriced.id: False, expired.id: True}
    assert flags == expected, f"expired flags were {flags}"


def test_expired_deal_is_not_shown_by_group_command(sim: Sim) -> None:
    sim.boot(f"{DAY} 08:00")
    sim.run_until(f"{DAY} 08:01")
    good = Deal(
        1400001, "Procesor Ryzen 7", published=f"{DAY} 07:00", temperature=300,
        price=99.99, groups=(SLUG,),
    )
    expired = Deal(
        1400002, "Fotel biurowy", published=f"{DAY} 07:00", temperature=400,
        price=99.99, groups=(SLUG,), expired=True,
    )
    sim.site.add(good, expired)
    mark = len(sim.discord.messages)
    sim.say(3, f"p group:{SLUG}")
    replies = [message for message in sim.discord.messages[mark:] if message.kind == "reply"]
    assert any(message.shows(good) for message in replies), (
        f"good deal {good.id} missing from {len(replies)} replies"
    )
    assert not any(message.shows(expired) for message in replies), (
        f"expired deal {expired.id} shown in {len(replies)} replies"
    )


def test_unknown_group_leaves_the_state_alone(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", groups=(SLUG,))
    sim.site.add(deal)
    sim.call(lambda bot: bot.source.group(SLUG))
    before = pages_status(sim)
    mark_requests = len(sim.site.requests)
    mark_logs = len(sim.logs)
    with pytest.raises(unknown_group(sim)):
        sim.call(lambda bot: bot.source.group("nie-ma"))
    after = pages_status(sim)
    assert after == before, f"pages status changed: {before} -> {after}"
    requests = page_requests(sim, mark_requests)
    assert [request.status for request in requests] == [404], (
        f"unknown group answers were {[request.status for request in requests]}"
    )
    warnings = sim.logged("WARNING", since=mark_logs)
    assert not warnings, (
        f"unknown group logged {len(warnings)} WARNING records: "
        f"{[record.getMessage()[:80] for record in warnings]}"
    )


def test_unknown_group_while_down_leaves_the_state_alone(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(503, f"/grupa/{SLUG}")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG))
    before = pages_status(sim)
    assert before.state == "down", f"pages state {before.state!r}"
    mark_requests = len(sim.site.requests)
    mark_logs = len(sim.logs)
    with pytest.raises(unknown_group(sim)):
        sim.call(lambda bot: bot.source.group("nie-ma"))
    after = pages_status(sim)
    assert after == before, f"pages status changed: {before} -> {after}"
    requests = page_requests(sim, mark_requests)
    assert [request.status for request in requests] == [404], (
        f"unknown group answers were {[request.status for request in requests]}"
    )
    warnings = sim.logged("WARNING", since=mark_logs)
    assert not warnings, (
        f"unknown group while down logged {len(warnings)} WARNING records: "
        f"{[record.getMessage()[:80] for record in warnings]}"
    )


def test_empty_group_returns_no_deals_and_no_warning(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    future = Deal(
        1400001, "Przyszla okazja", published=f"{DAY} 23:00", groups=("pusta-grupa",)
    )
    sim.site.add(future)
    mark_logs = len(sim.logs)
    deals = sim.call(lambda bot: bot.source.group("pusta-grupa"))
    assert deals == [], f"empty group returned {deals}"
    warnings = sim.logged("WARNING", since=mark_logs)
    assert not warnings, (
        f"empty group logged {len(warnings)} WARNING records: "
        f"{[record.getMessage()[:80] for record in warnings]}"
    )


def test_blocked_page_command_after_next_attempt_makes_no_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(403, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    target = pages_status(sim).next_attempt
    assert target is not None, "blocked pages have no next_attempt"
    sim.run_until(target + datetime.timedelta(seconds=5))
    for command in (f"p group:{SLUG}", "p hot"):
        mark = len(sim.site.requests)
        sim.say(3, command)
        requests = page_requests(sim, mark)
        assert not requests, (
            f"{command!r} asked after next_attempt: "
            f"{[(request.path_qs, request.status) for request in requests]}"
        )
    mark = len(sim.site.requests)
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    requests = page_requests(sim, mark)
    assert len(requests) == 1, (
        f"a digest call after next_attempt made {len(requests)} requests: "
        f"{[request.path_qs for request in requests]}"
    )


def test_a_digest_can_be_added_once_a_refusal_is_over(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.add(Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", groups=(SLUG,)))
    sim.site.fail(403, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG))
    sim.site.heal()
    sim.run_until(f"{DAY} 11:05")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    assert pages_status(sim).state == "ok", f"pages status {pages_status(sim)}"


def test_two_digest_calls_at_once_make_one_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(403, "/grupa")
    mark = len(sim.site.requests)

    async def two_digest_calls(bot: Any) -> list[Any]:
        results: list[Any] = list(
            await asyncio.gather(
                bot.source.group(SLUG, for_digest=True),
                bot.source.group(SLUG, for_digest=True),
                return_exceptions=True,
            )
        )
        return results

    results = sim.call(two_digest_calls)
    requests = page_requests(sim, mark)
    assert len(requests) == 1, (
        f"two digest calls made {len(requests)} requests: "
        f"{[(request.path_qs, request.status) for request in requests]}"
    )
    problems = [getattr(result, "problem", None) for result in results]
    assert problems == ["blocked", "blocked"], f"results were {results}"
    since = [getattr(result, "since", None) for result in results]
    assert since[0] is not None, f"the first refusal has no since: {results[0]}"
    assert since[0] == since[1], f"the two refusals began at {since[0]} and {since[1]}"


def test_blocked_pages_are_asked_with_one_six_and_day_pacing(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(403, "/grupa")
    stamps: list[datetime.datetime] = []
    nexts: list[datetime.datetime] = []
    target: datetime.datetime | None = None
    for _ in range(4):
        if target is not None:
            sim.run_until(target + datetime.timedelta(seconds=5))
        mark = len(sim.site.requests)
        with pytest.raises(unavailable(sim)):
            sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
        requests = page_requests(sim, mark)
        assert len(requests) == 1, (
            f"a digest call made {len(requests)} requests: "
            f"{[(request.path_qs, request.status) for request in requests]}"
        )
        stamps.append(requests[0].at)
        next_attempt = pages_status(sim).next_attempt
        assert next_attempt is not None, "blocked pages have no next_attempt"
        nexts.append(next_attempt)
        target = next_attempt
    gaps = [nexts[index] - stamps[index] for index in range(4)]
    expected = [datetime.timedelta(hours=hours) for hours in (1, 6, 24, 24)]
    tolerance = datetime.timedelta(minutes=1)
    wrong = [
        (expected[index], gaps[index])
        for index in range(4)
        if abs(gaps[index] - expected[index]) > tolerance
    ]
    assert not wrong, f"pacing gaps were {gaps}, expected {expected}"


def test_digest_call_thirty_seconds_early_waits_and_asks(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(403, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    target = pages_status(sim).next_attempt
    assert target is not None, "blocked pages have no next_attempt"
    sim.run_until(target - datetime.timedelta(seconds=30))
    started = sim.now
    mark = len(sim.site.requests)
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    requests = page_requests(sim, mark)
    assert len(requests) == 1, (
        f"an early digest call made {len(requests)} requests: "
        f"{[(request.path_qs, request.status) for request in requests]}"
    )
    assert requests[0].at >= target, (
        f"the early digest asked at {requests[0].at}, before next_attempt {target}"
    )
    delay = requests[0].at - started
    assert delay >= datetime.timedelta(seconds=29), (
        f"the early digest waited {delay.total_seconds():.2f} s, expected about 30 s"
    )


def test_server_error_on_page_is_down_and_next_call_asks_again(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", groups=(SLUG,))
    sim.site.add(deal)
    sim.site.fail(503, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG))
    down = pages_status(sim)
    fields = (down.state, down.failures, down.next_attempt)
    assert fields == ("down", 1, None), f"pages status after 503 was {down}"
    sim.site.heal()
    sim.run_for(minutes=6)
    mark = len(sim.site.requests)
    deals = sim.call(lambda bot: bot.source.group(SLUG))
    assert [item.thread_id for item in deals] == [deal.id], (
        f"next call returned {[item.thread_id for item in deals]}"
    )
    requests = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in requests] == [
        (f"/grupa/{SLUG}", 200)
    ], f"next call requests were {[(r.path_qs, r.status) for r in requests]}"
    assert pages_status(sim).state == "ok", "pages did not recover on the next call"


def test_pages_status_survives_a_restart(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(403, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    before = pages_status(sim)
    sim.kill()
    sim.boot(f"{DAY} 10:20")
    sim.run_until(f"{DAY} 10:40")
    after = pages_status(sim)
    fields = (after.state, after.since, after.failures, after.last_read, after.next_attempt)
    expected = (
        before.state, before.since, before.failures, before.last_read, before.next_attempt
    )
    assert fields == expected, f"pages status changed across a restart: {before} -> {after}"


def test_blocked_feed_leaves_pages_working(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", groups=(SLUG,))
    sim.site.add(deal)
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:16")
    assert feed_status(sim).state == "blocked", "feed was not blocked by 10:16"
    deals = sim.call(lambda bot: bot.source.group(SLUG))
    assert [item.thread_id for item in deals] == [deal.id], (
        f"pages returned {[item.thread_id for item in deals]} with the feed blocked"
    )
    assert pages_status(sim).state == "ok", "pages were marked blocked by the feed outage"


def test_blocked_pages_leave_feed_working(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", groups=())
    sim.boot(f"{DAY} 10:00")
    sim.site.add(deal)
    sim.run_until(f"{DAY} 10:05")
    sim.site.fail(403, "/grupa")
    with pytest.raises(unavailable(sim)):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    assert pages_status(sim).state == "blocked", "pages were not blocked"
    mark = len(sim.site.requests)
    kept = sim.call(lambda bot: bot.source.new_deals())
    assert any(item.thread_id == deal.id for item in kept), (
        f"feed lost deal {deal.id} while pages were blocked"
    )
    rss = [
        request for request in sim.site.requests[mark:] if request.path_qs.startswith("/rss")
    ]
    assert [(request.path_qs, request.status) for request in rss] == [
        ("/rss/wszystkie", 200)
    ], f"feed requests were {[(r.path_qs, r.status) for r in rss]}"
    assert feed_status(sim).state == "ok", "feed was marked blocked by the pages outage"


def test_broken_component_beside_good_deals_logs_one_warning(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    good = Deal(
        1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", temperature=120,
        groups=(SLUG,),
    )
    sim.site.add(good)
    sim.site.extra_components.append(
        json.dumps({"name": "ThreadMainListItemNormalizer", "props": None})
    )
    mark_logs = len(sim.logs)
    deals = sim.call(lambda bot: bot.source.group(SLUG))
    assert [item.thread_id for item in deals] == [good.id], (
        f"page returned {[item.thread_id for item in deals]} beside a broken component"
    )
    warnings = sim.logged("WARNING", since=mark_logs)
    assert len(warnings) == 1, (
        f"broken component logged {len(warnings)} WARNING records: "
        f"{[record.getMessage()[:80] for record in warnings]}"
    )
    message = warnings[0].getMessage()
    assert "skipped 1 deals" in message, f"WARNING lacked the skipped count: {message!r}"
    assert "no thread data" in message, f"WARNING lacked the skip reason: {message!r}"


def test_group_redirect_to_another_group_follows_it_after_three_seconds(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:50", groups=("new",))
    sim.site.add(deal)
    seen = redirect_path(sim, "/grupa/old", "https://www.pepper.pl/grupa/new")
    deals = sim.call(lambda bot: bot.source.group("old"))
    assert [item.thread_id for item in deals] == [deal.id], (
        f"redirected group returned {[item.thread_id for item in deals]}"
    )
    hits = [
        (path, at) for path, at in seen if path in ("/grupa/old", "/grupa/new")
    ]
    assert [path for path, _ in hits] == ["/grupa/old", "/grupa/new"], (
        f"redirected request paths were {[path for path, _ in hits]}"
    )
    gap = hits[1][1] - hits[0][1]
    assert gap >= datetime.timedelta(seconds=2.99), (
        f"gap between the redirect and the target was {gap.total_seconds():.2f} s"
    )


def test_group_redirect_outside_groups_is_unknown(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    seen = redirect_path(sim, "/grupa/old", "https://www.pepper.pl/")
    with pytest.raises(unknown_group(sim)):
        sim.call(lambda bot: bot.source.group("old"))
    hits = [path for path, _ in seen if path in ("/grupa/old", "/")]
    assert hits == ["/grupa/old"], f"requests around the redirect were {hits}"


def test_feed_redirect_to_another_host_is_blocked(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:05")
    seen = redirect_path(sim, "/rss/wszystkie", "https://example.com/rss")
    with pytest.raises(unavailable(sim)) as caught:
        sim.call(lambda bot: bot.source.new_deals())
    assert getattr(caught.value, "problem", None) == "blocked", (
        f"redirect elsewhere refused with problem {getattr(caught.value, 'problem', None)!r}"
    )
    assert feed_status(sim).state == "blocked", "feed was not marked blocked"
    asked = [path for path, _ in seen if path == "/rss/wszystkie"]
    assert asked, "the feed redirect path was never requested"


@pytest.mark.parametrize(
    ("path", "case", "word"),
    [
        pytest.param("category", "403", "blocked", id="category-403"),
        pytest.param("category", "bot_check", "blocked", id="category-bot_check"),
        pytest.param("category", "new_layout", "unreadable", id="category-new_layout"),
        pytest.param("flight", "403", "blocked", id="flight-403"),
        pytest.param("flight", "bot_check", "blocked", id="flight-bot_check"),
        pytest.param("flight", "new_layout", "unreadable", id="flight-new_layout"),
    ],
)
def test_broken_group_page_logs_a_source_error(sim: Sim, path: str, case: str, word: str) -> None:
    if path == "category":
        sim.env["FLIGHT_CHANNEL_ID"] = "9999"
        sim.boot(f"{DAY} 08:30")
        sim.site.add(
            Deal(
                1400001, "Procesor Ryzen 7", published=f"{DAY} 08:00",
                temperature=300, groups=(SLUG,),
            )
        )
        add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    else:
        sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
        sim.boot(f"{DAY} 07:30")
    fault_at = sim.now
    if case == "403":
        sim.site.fail(403, "/grupa")
    elif case == "bot_check":
        sim.site.replace(BOT_CHECK_HTML, "/grupa")
    else:
        sim.site.replace(NEW_LAYOUT_HTML, "/grupa")
    sim.run_until(f"{DAY} 10:30")
    errors = sim.logged("ERROR", since=fault_at)
    matching = [
        record for record in errors
        if record.name == "PepperBot.Source"
        and "group pages" in record.getMessage().lower()
        and word in record.getMessage().lower()
    ]
    assert matching, (
        f"{path} digest with {case} left {len(errors)} ERROR records since {fault_at}, "
        f"none from PepperBot.Source names group pages and {word!r}: "
        f"{[(record.name, record.getMessage()[:100]) for record in errors]}"
    )


FLIGHT_SLUG = "bilety-lotnicze"


def flight_requests(sim: Sim, mark: int) -> list[Any]:
    return [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs.startswith(f"/grupa/{FLIGHT_SLUG}")
    ]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("p group:../robots.txt", id="robots"),
        pytest.param("p group:../search?q=rtx", id="search"),
        pytest.param("p group:../rss/wszystkie", id="rss"),
    ],
)
def test_bad_group_slug_command_leaves_the_pages_alone(sim: Sim, command: str) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.add(Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", groups=(SLUG,)))
    sim.call(lambda bot: bot.source.group(SLUG))
    before = pages_status(sim)
    mark = len(sim.site.requests)
    sim.say(3, command)
    asked = sim.site.requests[mark:]
    assert not asked, (
        f"{command!r} asked the site: {[(request.path_qs, request.status) for request in asked]}"
    )
    after = pages_status(sim)
    assert after == before, f"{command!r} changed the pages status: {before} -> {after}"


def test_flight_digest_retries_after_a_server_error(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{DAY} 07:30")
    deal = Deal(
        1400001, "Lot do Rzymu", published=f"{DAY} 06:00", groups=(FLIGHT_SLUG,),
        feed_from="2028-01-01 00:00",
    )
    sim.site.add(deal)
    sim.site.fail(503, f"/grupa/{FLIGHT_SLUG}")
    sim.run_until(f"{DAY} 08:20")
    sim.site.heal()
    sim.run_until(f"{DAY} 10:30")
    messages = sim.discord.sent(channel=FLIGHT_CHANNEL)
    got = sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)
    assert (len(messages), len(got)) == (1, 1), (
        f"by 10:30 the flight digest sent {len(messages)} messages and showed deal {deal.id} "
        f"{len(got)} times, expected 1 and 1"
    )


def test_flight_digest_does_not_retry_a_refusal(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{DAY} 07:30")
    sim.site.add(Deal(1400001, "Lot do Rzymu", published=f"{DAY} 06:00", groups=(FLIGHT_SLUG,)))
    sim.site.fail(403, f"/grupa/{FLIGHT_SLUG}")
    mark = len(sim.site.requests)
    sim.run_until(f"{DAY} 10:30")
    asked = flight_requests(sim, mark)
    assert len(asked) == 1, (
        f"a refused flight page was asked {len(asked)} times: "
        f"{[(request.at.strftime('%H:%M'), request.status) for request in asked]}"
    )


def test_group_command_does_not_retry_a_server_error(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(503, "/grupa")
    mark = len(sim.site.requests)
    messages = len(sim.discord.messages)
    sim.say(3, f"p group:{SLUG}")
    asked = page_requests(sim, mark)
    replies = [
        message for message in sim.discord.messages[messages:] if message.kind == "reply"
    ]
    assert len(asked) == 1, (
        f"a group command made {len(asked)} page requests: "
        f"{[(request.path_qs, request.status) for request in asked]}"
    )
    assert any("down since" in message.text for message in replies), (
        f"no reply says down since: {[message.text[:120] for message in replies]}"
    )


def test_flight_digest_warns_about_a_missing_group(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{DAY} 07:30")
    mark = len(sim.logs)
    sim.run_until(f"{DAY} 10:30")
    warnings = sim.logged("WARNING", since=mark)
    naming = [record for record in warnings if FLIGHT_SLUG in record.getMessage()]
    assert len(naming) == 1, (
        f"{len(warnings)} WARNING records, {len(naming)} name {FLIGHT_SLUG}: "
        f"{[record.getMessage()[:100] for record in warnings]}"
    )


def test_hot_slash_command_is_answered_when_the_page_crashes(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")

    async def boom() -> list[Deal]:
        raise RuntimeError("front page broke")

    sim.monkeypatch.setattr(sim.bot.source, "front_page", boom)
    mark = len(sim.discord.messages)
    errors_before = len(sim.logged("ERROR"))
    sim.slash(3, "pepperhot")
    replies = sim.discord.messages[mark:]
    assert any("front page broke" in message.text for message in replies), (
        f"the slash command got {len(replies)} messages back and none names the error: "
        f"{[message.text[:100] for message in replies]}"
    )
    errors = sim.logged("ERROR")[errors_before:]
    traced = [record for record in errors if record.exc_info is not None]
    assert traced, (
        f"the crash logged {len(errors)} ERROR records, none with a traceback: "
        f"{[record.getMessage()[:100] for record in errors]}"
    )


@pytest.mark.parametrize("problem", ["none", "blocked", "broken"])
def test_first_poll_is_set_after_any_answer_of_the_feed(sim: Sim, problem: str) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    if problem == "blocked":
        sim.site.fail(403, "/rss")

    async def run(bot: Any) -> tuple[bool, bool, str]:
        source = type(bot.source)(bot.source.session, bot.db)
        if problem == "broken":
            async def ask(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("broken")

            source._ask = ask
        before = source.first_poll.is_set()
        error = ""
        try:
            await source.new_deals()
        except Exception as exc:
            error = type(exc).__name__
        return before, source.first_poll.is_set(), error

    expected = {"none": "", "blocked": "SourceUnavailable", "broken": "RuntimeError"}
    assert sim.call(run) == (False, True, expected[problem])


def test_ten_hot_commands_share_one_page_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", groups=(SLUG,))
    sim.site.add(deal)
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    for _ in range(10):
        payload = sim.discord.gateway_message_payload(
            3, "p hot", admin=False, channel_id=CHANNEL
        )
        sim.bot._connection.parse_message_create(payload)
    sim.run_for(minutes=1)
    asked = page_requests(sim, mark_requests)
    assert len(asked) == 1, (
        f"ten p hot commands made {len(asked)} page requests:"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    replies = [
        message
        for message in sim.discord.messages[mark_messages:]
        if message.kind == "reply"
    ]
    shown = [message for message in replies if message.shows(deal)]
    assert len(shown) == 10, (
        f"{len(shown)} of the {len(replies)} replies showed deal {deal.id},"
        f" expected 10: {[message.text[:80] for message in replies]}"
    )
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(3, "p hot")
    asked = page_requests(sim, mark_requests)
    assert not asked, (
        "p hot a minute later asked again:"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    shown = [
        message
        for message in sim.discord.messages[mark_messages:]
        if message.kind == "reply" and message.shows(deal)
    ]
    assert shown, (
        f"p hot a minute later did not show deal {deal.id}:"
        f" {[message.text[:80] for message in sim.discord.messages[mark_messages:]]}"
    )
    sim.run_for(minutes=6)
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(3, "p hot")
    asked = page_requests(sim, mark_requests)
    assert len(asked) == 1, (
        f"p hot after six minutes made {len(asked)} page requests, expected one:"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    assert any(
        message.kind == "reply" and message.shows(deal)
        for message in sim.discord.messages[mark_messages:]
    ), "p hot after six minutes did not show the deal"


def test_group_returns_a_copy_of_kept_deals(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", groups=(SLUG,))
    sim.site.add(deal)
    deals = sim.call(lambda bot: bot.source.group(SLUG))
    deals.clear()
    mark = len(sim.site.requests)
    again = sim.call(lambda bot: bot.source.group(SLUG))
    assert [item.thread_id for item in again] == [deal.id], (
        f"second group call returned {[item.thread_id for item in again]}"
        f" after the first list changed"
    )
    assert not page_requests(sim, mark), (
        "second group call made a request within five minutes:"
        f" {[(request.path_qs, request.status) for request in page_requests(sim, mark)]}"
    )


def test_digest_asks_the_page_even_after_a_command_read_it(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 08:30")
    deal = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 08:20", groups=(SLUG,))
    sim.site.add(deal)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:59")
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    command = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in command] == [
        (f"/grupa/{SLUG}", 200)
    ], f"the command made {[(request.path_qs, request.status) for request in command]}"
    mark = len(sim.site.requests)
    sim.run_until(f"{DAY} 09:05")
    digest = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in digest] == [
        (f"/grupa/{SLUG}", 200)
    ], (
        f"the digest made {[(request.path_qs, request.status) for request in digest]},"
        " expected one request"
    )


def test_two_group_commands_ask_both_pages(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    first = Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:55", groups=(SLUG,))
    second = Deal(1400002, "Monitor Dell", published=f"{DAY} 09:55", groups=("monitory",))
    sim.site.add(first, second)
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    sim.say(3, "p group:monitory")
    paths = [request.path_qs for request in page_requests(sim, mark)]
    assert paths == [f"/grupa/{SLUG}", "/grupa/monitory"], (
        f"two group commands asked {paths}"
    )


def test_fifty_hot_commands_share_one_failed_page_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(500, "/")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    for _ in range(50):
        payload = sim.discord.gateway_message_payload(
            3, "p hot", admin=False, channel_id=CHANNEL
        )
        sim.bot._connection.parse_message_create(payload)
    sim.run_for(minutes=1)
    asked = page_requests(sim, mark_requests)
    assert len(asked) == 1, (
        f"fifty p hot commands made {len(asked)} page requests:"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    replies = [
        message.text
        for message in sim.discord.messages[mark_messages:]
        if message.kind == "reply"
    ]
    assert len(replies) == 50, (
        f"fifty p hot commands got {len(replies)} replies:"
        f" {[text[:80] for text in replies]}"
    )
    unanswerable = [text for text in replies if "no answer" not in text]
    assert not unanswerable, (
        f"{len(unanswerable)} of the 50 replies did not say Pepper does not answer:"
        f" {[text[:80] for text in unanswerable]}"
    )
    assert pages_status(sim).failures == 1, (
        f"fifty p hot commands counted {pages_status(sim).failures} failures"
    )


def test_fifty_hot_commands_share_one_unreadable_page_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.replace(NEW_LAYOUT_HTML, "/")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    for _ in range(50):
        payload = sim.discord.gateway_message_payload(
            3, "p hot", admin=False, channel_id=CHANNEL
        )
        sim.bot._connection.parse_message_create(payload)
    sim.run_for(minutes=1)
    asked = page_requests(sim, mark_requests)
    assert len(asked) == 1, (
        f"fifty p hot commands on an unreadable page made {len(asked)} requests:"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    replies = [
        message.text
        for message in sim.discord.messages[mark_messages:]
        if message.kind == "reply"
    ]
    assert len(replies) == 50, (
        f"fifty p hot commands on an unreadable page got {len(replies)} replies:"
        f" {[text[:80] for text in replies]}"
    )
    unanswerable = [text for text in replies if "cannot read" not in text]
    assert not unanswerable, (
        f"{len(unanswerable)} of the 50 replies did not say the bot cannot read them:"
        f" {[text[:80] for text in unanswerable]}"
    )


def test_two_group_commands_for_an_unknown_group_make_one_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(3, "p group:nie-ma")
    sim.say(3, "p group:nie-ma")
    asked = page_requests(sim, mark_requests)
    assert [(request.path_qs, request.status) for request in asked] == [
        ("/grupa/nie-ma", 404)
    ], (
        f"two commands for an unknown group made"
        f" {[(request.path_qs, request.status) for request in asked]}"
    )
    replies = [
        message.text
        for message in sim.discord.messages[mark_messages:]
        if message.kind == "reply"
    ]
    assert replies == ["❌ Pepper.pl has no group **nie-ma**."] * 2, (
        f"two commands for an unknown group got replies {replies}"
    )


def test_digest_asks_a_page_a_command_failed_a_minute_before(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 08:30")
    sim.site.add(Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 08:20", groups=(SLUG,)))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:59")
    sim.site.fail(503, "/grupa")
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    command = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in command] == [
        (f"/grupa/{SLUG}", 503)
    ], f"the command made {[(request.path_qs, request.status) for request in command]}"
    mark = len(sim.site.requests)
    sim.run_until(f"{DAY} 09:05")
    digest = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in digest] == [
        (f"/grupa/{SLUG}", 503)
    ], (
        f"the digest made {[(request.path_qs, request.status) for request in digest]},"
        " expected one request"
    )


def test_failed_page_command_asks_again_after_six_minutes(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:01")
    sim.site.fail(503, "/grupa")
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    first = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in first] == [
        (f"/grupa/{SLUG}", 503)
    ], f"the first command made {[(request.path_qs, request.status) for request in first]}"
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    within = page_requests(sim, mark)
    assert not within, (
        f"p group:{SLUG} a few seconds later asked again:"
        f" {[(request.path_qs, request.status) for request in within]}"
    )
    sim.run_for(minutes=6)
    mark = len(sim.site.requests)
    sim.say(3, f"p group:{SLUG}")
    later = page_requests(sim, mark)
    assert [(request.path_qs, request.status) for request in later] == [
        (f"/grupa/{SLUG}", 503)
    ], (
        f"p group:{SLUG} after six minutes made"
        f" {[(request.path_qs, request.status) for request in later]}, expected one request"
    )
