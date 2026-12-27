from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import sys
from typing import Any, cast

import discord
import pytest
from support.sim import Sim, require

DAY = "2027-01-12"
USER = 2
OTHER = 3
CHANNEL = 1001
UNKNOWN_CHANNEL = 1999
BAD_DEAL = 1400002
CLOSED_DM_REASON = "HTTP 403 (50007): Cannot send messages to this user"


def module(sim: Sim, name: str) -> Any:
    return cast(Any, sys.modules[f"utils.{name}"])


def make_deal(
    sim: Sim,
    thread_id: int,
    *,
    title: str | None = None,
    link: str | None = None,
    posted_at: datetime.datetime | None = None,
) -> Any:
    deal_class = module(sim, "deal").Deal
    return deal_class(
        thread_id,
        title if title is not None else f"Okazja {thread_id}",
        link if link is not None else f"https://www.pepper.pl/promocje/okazja-{thread_id}",
        posted_at
        if posted_at is not None
        else datetime.datetime(2027, 1, 12, 9, 0, tzinfo=datetime.timezone.utc),
    )


def person(sim: Sim, user_id: int) -> Any:
    return module(sim, "outbox").person(user_id)


def digest(sim: Sim, name: str, channel_id: int) -> Any:
    return module(sim, "outbox").digest(name, channel_id)


def render_links(deals: list[Any]) -> discord.Embed:
    embed = discord.Embed(title="Okazje")
    for deal in deals:
        embed.add_field(name=deal.title, value=deal.link, inline=False)
    return embed


def offer(sim: Sim, recipient: Any, deals: list[Any], listed: tuple[int, ...] = ()) -> int:
    """Returns how many deliveries the offer added."""

    def rows() -> int:
        query = "SELECT COUNT(*) FROM deliveries WHERE recipient = ?"
        return int(sim.sql(query, recipient.key)[0][0])

    async def run(bot: Any) -> None:
        await bot.outbox.offer(recipient, deals, listed=listed)

    before = rows()
    sim.call(run)
    return rows() - before


def flush(
    sim: Sim,
    recipient: Any,
    render: Any = render_links,
    wanted: Any = None,
    limit: Any = None,
) -> Any:
    async def run(bot: Any) -> Any:
        return await bot.outbox.flush(recipient, render, wanted, limit)

    return sim.call(run)


def stop_alert_checks(sim: Sim) -> None:
    """The bot's own check would flush these people first."""

    async def stop(bot: Any) -> None:
        bot.get_cog("AlertsCog").alerts_task.cancel()

    sim.call(stop)


def rows(sim: Sim, recipient_key: str) -> list[tuple[Any, ...]]:
    return sim.sql(
        "SELECT thread_id, state, nonce, attempt_at, message_id, reason"
        " FROM deliveries WHERE recipient = ? ORDER BY thread_id",
        recipient_key,
    )


def break_send(sim: Sim, error: Exception) -> None:
    def send_message(*args: Any, **kwargs: Any) -> Any:
        raise error

    sim.monkeypatch.setattr(sim.bot.http, "send_message", send_message)


def mark_sending(sim: Sim) -> None:
    async def run(bot: Any) -> None:
        async with bot.db.transaction() as conn:
            await conn.execute(
                "UPDATE deliveries SET state = 'sending', nonce = thread_id, attempt_at = ?",
                (sim.now.timestamp(),),
            )

    sim.call(run)


def record_bodies(sim: Sim, calls: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []
    original = sim.discord.dispatch

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if calls is not None:
            calls.append((method, url.path))
        if method == "POST" and url.path.endswith("/messages"):
            bodies.append(body)
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    return bodies


def delivered_messages(sim: Sim, thread_id: int, **filters: Any) -> list[Any]:
    return sim.discord.delivered(thread_id, **filters)


def test_offer_and_flush_send_one_message_once(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    deal = make_deal(sim, 1400001)
    offer(sim, recipient, [deal])
    result = flush(sim, recipient)
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"flush sent {len(sent)} messages, expected 1"
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    assert result.waiting == 0, f"Flushed.waiting was {result.waiting}, expected 0"
    assert result.reason is None, f"Flushed.reason was {result.reason!r}, expected None"
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    assert sent[0].id in {message.id for message in sim.discord.messages}, (
        f"message {sent[0].id} is not among {[m.id for m in sim.discord.messages]}"
    )
    assert stored[0][4] == sent[0].id, (
        f"message_id was {stored[0][4]}, expected the sent message {sent[0].id}"
    )

    changed = make_deal(
        sim,
        1400001,
        title="Inny tytul",
        link="https://www.pepper.pl/promocje/inna-1400001",
    )
    offer(sim, recipient, [changed])
    second = flush(sim, recipient)
    assert len(sim.discord.sent(user=USER)) == 1, (
        f"second flush sent more than one message: {len(sim.discord.sent(user=USER))}"
    )
    assert (second.sent, second.waiting, second.reason) == (0, 0, None), (
        f"second Flushed was {second}, expected nothing sent or waiting"
    )


def test_states_reports_every_known_row_across_query_chunks(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    flush(sim, recipient)
    offer(sim, recipient, [make_deal(sim, 1401200)])

    async def run(bot: Any) -> Any:
        return await bot.outbox.states(recipient, range(1400000, 1401300))

    got = sim.call(run)
    expected = {1400001: "sent", 1401200: "waiting"}
    assert got == expected, f"states gave {got}, expected {expected}"


def test_twenty_three_deals_go_out_in_three_messages(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400000 + index) for index in range(23)]
    offer(sim, recipient, deals)
    result = flush(sim, recipient)
    sent = sim.discord.sent(user=USER)
    sizes = [len(message.embeds[0]["fields"]) for message in sent]
    assert sizes == [10, 10, 3], f"message field counts were {sizes}, expected [10, 10, 3]"
    assert result.sent == 23, f"Flushed.sent was {result.sent}, expected 23"
    assert result.waiting == 0, f"Flushed.waiting was {result.waiting}, expected 0"
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 23, f"stored {len(stored)} rows, expected 23"
    for thread_id, state, _nonce, _attempt_at, message_id, _reason in stored:
        matching = delivered_messages(sim, thread_id, user=USER)
        assert state == "sent", f"deal {thread_id} state was {state!r}, expected 'sent'"
        assert len(matching) == 1, (
            f"deal {thread_id} appears in {len(matching)} messages, expected 1"
        )
        assert message_id == matching[0].id, (
            f"deal {thread_id} stored message {message_id}, sent in {matching[0].id}"
        )


def test_embed_over_six_thousand_characters_is_split(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    def render_long(deals: list[Any]) -> discord.Embed:
        embed = render_links(deals)
        embed.description = "x" * (700 * len(deals))
        return embed

    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400000 + index) for index in range(10)]
    offer(sim, recipient, deals)
    result = flush(sim, recipient, render_long)
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 2, f"sent {len(sent)} messages, expected 2"
    assert result.sent == 10, f"Flushed.sent was {result.sent}, expected 10"
    assert result.waiting == 0, f"Flushed.waiting was {result.waiting}, expected 0"
    for deal in deals:
        matching = delivered_messages(sim, deal.thread_id, user=USER)
        assert len(matching) == 1, (
            f"deal {deal.thread_id} appears in {len(matching)} messages, expected 1"
        )
    stored = rows(sim, f"user:{USER}")
    assert all(row[1] == "sent" for row in stored), (
        f"states after the split were {[row[1] for row in stored]}, expected all sent"
    )


def test_overlong_field_value_leaves_only_that_deal_waiting(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    def render_one_long(deals: list[Any]) -> discord.Embed:
        embed = discord.Embed(title="Okazje")
        for deal in deals:
            value = deal.link
            if deal.thread_id == BAD_DEAL:
                value = f"{deal.link} {'y' * 1100}"
            embed.add_field(name=deal.title, value=value, inline=False)
        return embed

    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001 + index) for index in range(4)]
    offer(sim, recipient, deals)
    result = flush(sim, recipient, render_one_long)
    assert result.sent == 3, f"Flushed.sent was {result.sent}, expected 3"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    for deal in deals:
        if deal.thread_id == BAD_DEAL:
            continue
        matching = delivered_messages(sim, deal.thread_id, user=USER)
        assert len(matching) == 1, (
            f"deal {deal.thread_id} appears in {len(matching)} messages, expected 1"
        )
    assert not delivered_messages(sim, BAD_DEAL, user=USER), (
        f"the overlong deal reached Discord in {delivered_messages(sim, BAD_DEAL, user=USER)}"
    )
    bad = [row for row in rows(sim, f"user:{USER}") if row[0] == BAD_DEAL]
    assert len(bad) == 1, f"bad deal has {len(bad)} rows, expected 1"
    state, message_id, reason = bad[0][1], bad[0][4], bad[0][5]
    assert state == "waiting", f"bad deal state was {state!r}, expected 'waiting'"
    assert message_id is None, f"bad deal has message_id {message_id}, expected None"
    assert reason is not None, "bad deal has no reason stored"


def check_single_bad_deal(sim: Sim, render: Any) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001 + index) for index in range(4)]
    offer(sim, recipient, deals)
    result = flush(sim, recipient, render)
    assert result.sent == 3, f"Flushed.sent was {result.sent}, expected 3"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    for deal in deals:
        if deal.thread_id == BAD_DEAL:
            continue
        matching = delivered_messages(sim, deal.thread_id, user=USER)
        assert len(matching) == 1, (
            f"deal {deal.thread_id} appears in {len(matching)} messages, expected 1"
        )
    bad = [row for row in rows(sim, f"user:{USER}") if row[0] == BAD_DEAL]
    assert len(bad) == 1, f"bad deal has {len(bad)} rows, expected 1"
    assert bad[0][1] == "waiting", f"bad deal state was {bad[0][1]!r}, expected 'waiting'"
    assert bad[0][4] is None, f"bad deal message_id was {bad[0][4]}, expected None"
    assert bad[0][5] is not None, "bad deal has no reason stored"


def test_render_that_raises_leaves_that_deal_waiting(sim: Sim) -> None:
    def render_raises(deals: list[Any]) -> discord.Embed:
        if any(deal.thread_id == BAD_DEAL for deal in deals):
            raise ValueError("render gave up")
        return render_links(deals)

    check_single_bad_deal(sim, render_raises)


def test_render_that_leaves_out_a_deal_leaves_it_waiting(sim: Sim) -> None:
    def render_omits(deals: list[Any]) -> discord.Embed:
        return render_links([deal for deal in deals if deal.thread_id != BAD_DEAL])

    check_single_bad_deal(sim, render_omits)


def test_closed_dm_waits_and_logs_one_warning(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=USER)
    recipient = person(sim, USER)
    other = person(sim, OTHER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    offer(sim, other, [make_deal(sim, 1400002)])
    mark = len(sim.logs)
    first = flush(sim, recipient)
    assert first.sent == 0, f"Flushed.sent was {first.sent}, expected 0"
    assert first.waiting == 1, f"Flushed.waiting was {first.waiting}, expected 1"
    assert first.reason == CLOSED_DM_REASON, (
        f"Flushed.reason was {first.reason!r}, expected {CLOSED_DM_REASON!r}"
    )
    other_result = flush(sim, other)
    assert other_result.sent == 1, (
        f"the other recipient got Flushed.sent {other_result.sent}, expected 1"
    )
    assert len(sim.discord.sent(user=OTHER)) == 1, (
        f"the other recipient received {len(sim.discord.sent(user=OTHER))} messages, expected 1"
    )
    for _ in range(4):
        result = flush(sim, recipient)
        assert result.sent == 0, f"refused flush sent {result.sent}, expected 0"
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    state, nonce, _attempt_at, message_id, reason = (
        stored[0][1],
        stored[0][2],
        stored[0][3],
        stored[0][4],
        stored[0][5],
    )
    assert state == "waiting", f"row state was {state!r}, expected 'waiting'"
    assert nonce is None, f"nonce was {nonce!r}, expected None"
    assert message_id is None, f"message_id was {message_id}, expected None"
    assert reason == CLOSED_DM_REASON, f"stored reason was {reason!r}"
    warnings = sim.logged("WARNING", since=mark)
    assert len(warnings) == 1, (
        f"five refused flushes logged {len(warnings)} WARNING records, expected 1: "
        f"{[record.getMessage() for record in warnings]}"
    )
    message = warnings[0].getMessage()
    assert f"user:{USER}" in message, f"WARNING {message!r} does not name user:{USER}"
    assert "1" in message, f"WARNING {message!r} does not name the waiting count"

    sim.discord.heal()
    healed = flush(sim, recipient)
    assert healed.sent == 1, f"after heal Flushed.sent was {healed.sent}, expected 1"
    assert len(delivered_messages(sim, 1400001, user=USER)) == 1, (
        f"after heal the deal arrived {len(delivered_messages(sim, 1400001, user=USER))} times"
    )


def test_invalid_recipient_keeps_the_deal_waiting(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.discord.fail("open_dm", 400, 50033, "Invalid Recipient(s)", user=USER)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    result = flush(sim, recipient)
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    assert result.reason == "HTTP 400 (50033): Invalid Recipient(s)", (
        f"Flushed.reason was {result.reason!r}"
    )
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "waiting", f"row state was {stored[0][1]!r}, expected 'waiting'"
    assert stored[0][5] == "HTTP 400 (50033): Invalid Recipient(s)", (
        f"stored reason was {stored[0][5]!r}"
    )


def test_server_error_leaves_the_row_sending_until_healed(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    sim.discord.fail("send", 503, user=USER)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "sending", f"row state was {stored[0][1]!r}, expected 'sending'"
    assert stored[0][2] is not None, f"nonce was {stored[0][2]!r}, expected kept"
    warnings = sim.logged("WARNING", since=mark)
    assert any(
        "unknown" in record.getMessage() and "1400001" in record.getMessage()
        for record in warnings
    ), f"no WARNING names the unknown outcome and 1400001: {[r.getMessage() for r in warnings]}"

    sim.discord.heal()
    healed = flush(sim, recipient)
    assert healed.sent == 1, f"after heal Flushed.sent was {healed.sent}, expected 1"
    assert healed.waiting == 0, f"after heal Flushed.waiting was {healed.waiting}, expected 0"
    assert len(delivered_messages(sim, 1400001, user=USER)) == 1, (
        f"after heal the deal arrived {len(delivered_messages(sim, 1400001, user=USER))} times"
    )
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "sent", f"after heal row state was {stored[0][1]!r}, expected 'sent'"


def test_digest_to_a_known_channel_sends(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    result = flush(sim, recipient)
    sent = sim.discord.sent(channel=CHANNEL)
    assert len(sent) == 1, f"digest sent {len(sent)} messages, expected 1"
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    stored = rows(sim, "flights")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    assert stored[0][4] == sent[0].id, (
        f"message_id was {stored[0][4]}, expected {sent[0].id}"
    )


def test_digest_to_an_unknown_channel_keeps_the_deal(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", UNKNOWN_CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    result = flush(sim, recipient)
    assert result.unknown_channel is True, (
        f"Flushed.unknown_channel was {result.unknown_channel}, expected True"
    )
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    stored = rows(sim, "flights")
    assert stored[0][1] == "waiting", f"row state was {stored[0][1]!r}, expected 'waiting'"
    assert stored[0][5] is not None, "no reason was stored for the unknown channel"


def test_channel_fetch_server_error_is_not_an_unknown_channel(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    sim.discord.fail("fetch_channel", 503, channel=UNKNOWN_CHANNEL)
    recipient = digest(sim, "flights", UNKNOWN_CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    result = flush(sim, recipient)
    assert result.unknown_channel is False, (
        f"Flushed.unknown_channel was {result.unknown_channel}, expected False"
    )
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    stored = rows(sim, "flights")
    assert stored[0][1] == "waiting", f"row state was {stored[0][1]!r}, expected 'waiting'"
    assert stored[0][5] is not None, "no reason was stored for the failed channel lookup"


def test_two_concurrent_flushes_send_two_messages(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400000 + index) for index in range(12)]
    offer(sim, recipient, deals)

    async def both(bot: Any) -> Any:
        return await asyncio.gather(
            bot.outbox.flush(recipient, render_links),
            bot.outbox.flush(recipient, render_links),
        )

    results = sim.call(both)
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 2, f"two concurrent flushes sent {len(sent)} messages, expected 2"
    counts = sorted(result.sent for result in results)
    assert counts == [0, 12], f"Flushed.sent values were {counts}, expected [0, 12]"
    stored = rows(sim, f"user:{USER}")
    assert all(row[1] == "sent" for row in stored), (
        f"states after concurrent flushes were {[row[1] for row in stored]}, expected all sent"
    )


def test_nonce_is_short_enforced_unique_and_reused(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    bodies = record_bodies(sim)
    first = make_deal(sim, 1400001)
    second = make_deal(sim, 1400002)
    third = make_deal(sim, 1400003)
    two = person(sim, USER)
    three = person(sim, OTHER)
    offer(sim, two, [first, second])
    flush(sim, two)
    offer(sim, three, [first, second])
    flush(sim, three)
    assert len(bodies) == 2, f"expected 2 message bodies, saw {len(bodies)}"
    nonce_two = bodies[0]["nonce"]
    nonce_three = bodies[1]["nonce"]
    for body in bodies:
        nonce = body.get("nonce")
        assert isinstance(nonce, str), f"nonce {nonce!r} is not a string"
        assert len(nonce) <= 25, (
            f"nonce {nonce!r} is longer than 25 characters"
        )
        assert body.get("enforce_nonce") is True, (
            f"enforce_nonce was {body.get('enforce_nonce')!r}, expected True"
        )
    assert nonce_two != nonce_three, (
        f"both users got the same nonce {nonce_two!r} for the same deals"
    )

    four = person(sim, 5)
    sim.discord.fail("send", 503, user=5)
    offer(sim, four, [first, second])
    mark = len(bodies)
    failed_result = flush(sim, four)
    assert failed_result.waiting == 2, (
        f"Flushed.waiting after 503 was {failed_result.waiting}, expected 2"
    )
    failed = bodies[mark:]
    assert failed, "the 503 flush made no request"
    failed_nonces = {body["nonce"] for body in failed}
    assert len(failed_nonces) == 1, f"retried bodies used nonces {failed_nonces}"
    failed_nonce = failed_nonces.pop()

    sim.discord.heal()
    offer(sim, four, [third])
    after_mark = len(bodies)
    healed = flush(sim, four)
    assert healed.sent == 3, f"after heal Flushed.sent was {healed.sent}, expected 3"
    after = bodies[after_mark:]
    assert len(after) == 2, f"after heal {len(after)} message bodies arrived, expected 2"
    assert after[0]["nonce"] == failed_nonce, (
        f"resent batch used nonce {after[0]['nonce']!r}, expected {failed_nonce!r}"
    )
    assert after[1]["nonce"] != failed_nonce, (
        f"the new deal reused the old nonce {failed_nonce!r}"
    )
    for thread_id in (1400001, 1400002, 1400003):
        matching = delivered_messages(sim, thread_id, user=5)
        assert len(matching) == 1, (
            f"deal {thread_id} appears in {len(matching)} messages, expected 1"
        )


def test_sending_is_committed_before_the_post(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    seen: list[tuple[Any, ...]] = []
    original = sim.discord.dispatch

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if method == "POST" and url.path.endswith("/messages"):
            found = sim.sql(
                "SELECT state, nonce, attempt_at FROM deliveries WHERE recipient = ?",
                f"user:{USER}",
            )
            seen.append(found[0] if found else ())
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    flush(sim, recipient)
    assert len(seen) == 1, f"saw {len(seen)} message posts, expected 1"
    state, nonce, attempt_at = seen[0]
    assert state == "sending", f"row state during the POST was {state!r}, expected 'sending'"
    assert nonce is not None, f"nonce during the POST was {nonce!r}, expected set"
    assert attempt_at is not None, f"attempt_at during the POST was {attempt_at!r}, expected set"


def test_flush_with_nothing_waiting_makes_no_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    result = flush(sim, person(sim, USER))
    assert (result.sent, result.waiting, result.reason) == (0, 0, None), (
        f"Flushed was {result}, expected nothing sent, waiting or refused"
    )
    assert calls == [], f"Discord received requests {calls}, expected none"


def test_deal_json_round_trip(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    deal_class = module(sim, "deal").Deal
    stamp = datetime.datetime(2027, 1, 12, 9, 30, tzinfo=datetime.timezone.utc)
    full = deal_class(
        1400001,
        "Pelny deal",
        "https://www.pepper.pl/promocje/pelny-1400001",
        stamp,
        price=199.5,
        previous_price=249.0,
        merchant="sklep",
        description="Opis, ktory nie jest zapisywany",
        picture="https://www.pepper.pl/obraz-1400001.jpg",
        category="Elektronika",
        temperature=300.0,
        expired=False,
        voucher_code="KOD10",
    )
    minimal = deal_class(
        1400002,
        "Minimalny deal",
        "https://www.pepper.pl/promocje/minimalny-1400002",
        stamp,
    )
    recipient = person(sim, USER)
    received: list[Any] = []

    def capture(deals: list[Any]) -> discord.Embed:
        received.extend(deals)
        return render_links(deals)

    offer(sim, recipient, [full, minimal])
    flush(sim, recipient, capture)
    by_id = {deal.thread_id: deal for deal in received}
    assert len(by_id) == 2, f"render received {sorted(by_id)}, expected two deals"
    assert by_id[1400001] == dataclasses.replace(full, description=""), (
        f"full deal came back as {by_id[1400001]!r}"
    )
    assert by_id[1400002] == minimal, (
        f"minimal deal came back as {by_id[1400002]!r}"
    )
    raw = sim.sql(
        "SELECT deal FROM deliveries WHERE recipient = ? AND thread_id = ?",
        f"user:{USER}",
        1400001,
    )
    assert len(raw) == 1, f"full deal has {len(raw)} rows, expected 1"
    stored = json.loads(raw[0][0])
    assert "description" not in stored, (
        f"description was stored among {sorted(stored)}"
    )
    assert isinstance(stored["posted_at"], (int, float)), (
        f"posted_at was stored as {stored['posted_at']!r}, expected unix seconds"
    )


def answer_503(sim: Sim) -> list[bool]:
    broken = [True]
    original = sim.discord._send_request

    async def send_request(
        channel_id: int, body: Any, kind: str, user_id: int | None
    ) -> tuple[int, Any]:
        status, payload = await original(channel_id, body, kind, user_id)
        if broken[0] and status == 200:
            return 503, {"code": 0, "message": "Service Unavailable"}
        return status, payload

    sim.monkeypatch.setattr(sim.discord, "_send_request", send_request)
    return broken


def render_one_long(deals: list[Any]) -> discord.Embed:
    embed = discord.Embed(title="Okazje")
    for deal in deals:
        value = deal.link
        if deal.thread_id == BAD_DEAL:
            value = f"{deal.link} {'y' * 1100}"
        embed.add_field(name=deal.title, value=value, inline=False)
    return embed


def test_a_render_failure_is_reported_once(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    def render_raises(deals: list[Any]) -> discord.Embed:
        if any(deal.thread_id == BAD_DEAL for deal in deals):
            raise ValueError("render gave up")
        return render_links(deals)

    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001 + index) for index in range(4)]
    offer(sim, recipient, deals)
    mark = len(sim.logs)
    for _ in range(3):
        result = flush(sim, recipient, render_raises)
        assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    warnings = [
        record.getMessage()
        for record in sim.logged("WARNING", since=mark)
        if str(BAD_DEAL) in record.getMessage() and "not sent" in record.getMessage()
    ]
    assert len(warnings) == 1, (
        f"three flushes with a failing render logged {len(warnings)} WARNING records for "
        f"{BAD_DEAL}, expected 1: {warnings}"
    )


def test_a_refused_deal_is_reported_once(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001 + index) for index in range(4)]
    offer(sim, recipient, deals)
    mark = len(sim.logs)
    for _ in range(3):
        result = flush(sim, recipient, render_one_long)
        assert result.waiting == 1, f"Flushed.waiting was {result.waiting}, expected 1"
    warnings = [
        record.getMessage()
        for record in sim.logged("WARNING", since=mark)
        if str(BAD_DEAL) in record.getMessage() and "refused" in record.getMessage()
    ]
    assert len(warnings) == 1, (
        f"three flushes of a refused deal logged {len(warnings)} WARNING records for "
        f"{BAD_DEAL}, expected 1: {warnings}"
    )


def test_accepted_send_with_unknown_result_is_found_next_time(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001), make_deal(sim, 1400002)]
    offer(sim, recipient, deals)
    broken = answer_503(sim)
    first = flush(sim, recipient)
    assert first.sent == 0, f"Flushed.sent was {first.sent}, expected 0"
    created = sim.discord.sent(user=USER)
    assert len(created) == 1, f"the accepted send created {len(created)} messages, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert [row[1] for row in stored] == ["sending", "sending"], (
        f"states after the unknown result were {[row[1] for row in stored]}"
    )

    broken[0] = False
    sim.run_for(hours=1)
    second = flush(sim, recipient)
    assert second.sent == 2, f"Flushed.sent was {second.sent}, expected 2"
    assert second.waiting == 0, f"Flushed.waiting was {second.waiting}, expected 0"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the deal arrived in {len(sent)} messages in total, expected 1"
    stored = rows(sim, f"user:{USER}")
    for thread_id, state, _nonce, _attempt_at, message_id, _reason in stored:
        assert state == "sent", f"deal {thread_id} state was {state!r}, expected 'sent'"
        assert message_id == created[0].id, (
            f"deal {thread_id} stored message {message_id}, expected {created[0].id}"
        )


def test_refused_send_with_unknown_result_is_sent_once_later(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001), make_deal(sim, 1400002)]
    offer(sim, recipient, deals)
    sim.discord.fail("send", 503, user=USER)
    first = flush(sim, recipient)
    assert first.sent == 0, f"Flushed.sent was {first.sent}, expected 0"
    assert not sim.discord.sent(user=USER), "a message was created by the refused send"

    sim.discord.heal()
    sim.run_for(hours=1)
    second = flush(sim, recipient)
    assert second.sent == 2, f"Flushed.sent was {second.sent}, expected 2"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the deal arrived in {len(sent)} messages in total, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert all(row[1] == "sent" for row in stored), (
        f"states after the resend were {[row[1] for row in stored]}, expected all sent"
    )
    assert all(row[4] == sent[0].id for row in stored), (
        f"message ids were {[row[4] for row in stored]}, expected {sent[0].id}"
    )


def check_resent_under_same_nonce(sim: Sim) -> None:
    recipient = digest(sim, "category:1", CHANNEL)
    deal = make_deal(sim, 1400001)
    offer(sim, recipient, [deal])
    broken = answer_503(sim)
    flush(sim, recipient)
    broken[0] = False
    created = sim.discord.sent(channel=CHANNEL)
    assert len(created) == 1, f"the accepted send created {len(created)} messages, expected 1"
    sim.run_for(minutes=1)

    mark = len(sim.logs)
    result = flush(sim, recipient)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    sent = sim.discord.sent(channel=CHANNEL)
    assert len(sent) == 1, (
        f"the repeated nonce left {len(sent)} messages, expected the first one only"
    )
    stored = rows(sim, "category:1")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    assert stored[0][4] == created[0].id, (
        f"row message_id was {stored[0][4]}, expected {created[0].id}"
    )
    warnings = [
        record.getMessage()
        for record in sim.logged("WARNING", since=mark)
        if str(deal.thread_id) in record.getMessage()
        and "cannot be read" in record.getMessage()
    ]
    assert len(warnings) == 1, (
        f"the unreadable history logged {len(warnings)} WARNING records naming "
        f"{deal.thread_id}, expected 1"
    )


def test_history_403_sends_the_deal_again(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    sim.discord.fail("history", 403, 50001, "Missing Access")
    check_resent_under_same_nonce(sim)
    gets = [
        call
        for call in calls
        if call[0] == "GET" and call[1].endswith(f"/channels/{CHANNEL}/messages")
    ]
    assert gets, f"the history of channel {CHANNEL} was never requested: {calls}"


def test_missing_history_permission_sends_the_deal_again(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    permissions = discord.Permissions(
        view_channel=True, send_messages=True, embed_links=True
    )

    def permissions_for(self: Any, obj: Any = None, /) -> discord.Permissions:
        return permissions

    sim.monkeypatch.setattr(discord.TextChannel, "permissions_for", permissions_for)
    check_resent_under_same_nonce(sim)
    gets = [
        call
        for call in calls
        if call[0] == "GET" and call[1].endswith(f"/channels/{CHANNEL}/messages")
    ]
    assert not gets, f"the history was requested without permission: {gets}"


def test_history_server_error_keeps_the_row_sending(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "category:1", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    broken = answer_503(sim)
    flush(sim, recipient)
    broken[0] = False
    created = sim.discord.sent(channel=CHANNEL)
    assert len(created) == 1, f"the accepted send created {len(created)} messages, expected 1"
    sim.discord.fail("history", 503)
    sim.run_for(minutes=1)
    result = flush(sim, recipient)
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.reason is not None, f"Flushed.reason was {result.reason!r}, expected the 503"
    assert "503" in result.reason, f"Flushed.reason was {result.reason!r}, expected the 503"
    stored = rows(sim, "category:1")
    assert stored[0][1] == "sending", f"row state was {stored[0][1]!r}, expected 'sending'"
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, (
        f"the failed lookup sent {len(sim.discord.sent(channel=CHANNEL)) - 1} extra messages"
    )

    sim.discord.heal()
    healed = flush(sim, recipient)
    assert healed.sent == 1, f"after heal Flushed.sent was {healed.sent}, expected 1"
    stored = rows(sim, "category:1")
    assert stored[0][1] == "sent", f"after heal row state was {stored[0][1]!r}, expected 'sent'"
    assert stored[0][4] == created[0].id, (
        f"after heal row message_id was {stored[0][4]}, expected {created[0].id}"
    )
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, (
        f"after heal the deal arrived in {len(sim.discord.sent(channel=CHANNEL))} messages"
    )


def test_a_reply_or_a_partial_message_does_not_count_as_the_delivery(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    first = make_deal(sim, 1400001)
    second = make_deal(sim, 1400002)
    offer(sim, recipient, [first, second])
    seen: list[int] = []

    async def post(bot: Any) -> None:
        channel = bot.get_channel(CHANNEL)
        partial = await channel.send(embed=render_links([first]))
        seen.append(partial.id)
        await channel.send(embed=render_links([first, second]), reference=partial)

    sim.call(post)
    sim.discord.fail("send", 503, channel=CHANNEL)
    refused = flush(sim, recipient)
    assert refused.sent == 0, f"Flushed.sent while refused was {refused.sent}, expected 0"
    sim.discord.heal()
    result = flush(sim, recipient)
    assert result.sent == 2, f"Flushed.sent was {result.sent}, expected 2"
    both = [
        message
        for message in sim.discord.sent(channel=CHANNEL)
        if message.shows(first.thread_id) and message.shows(second.thread_id)
    ]
    assert len(both) == 1, (
        f"{len(both)} plain messages show both deals, expected 1: "
        f"{[(message.id, message.kind) for message in sim.discord.sent(channel=CHANNEL)]}"
    )
    assert seen[0] != both[0].id, (
        f"the row took the reply or the partial message {seen[0]}, expected {both[0].id}"
    )
    stored = rows(sim, "flights")
    assert all(row[1] == "sent" for row in stored), (
        f"states were {[row[1] for row in stored]}, expected all sent"
    )
    assert all(row[4] == both[0].id for row in stored), (
        f"message ids were {[row[4] for row in stored]}, expected {both[0].id}"
    )


def test_a_waiting_deal_for_a_person_expires_after_one_day(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    posted = datetime.datetime(2027, 1, 11, 9, 10, tzinfo=datetime.timezone.utc)
    mine = make_deal(sim, 1400001, posted_at=posted)
    others = make_deal(sim, 1400002, posted_at=posted)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=USER)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    recipient = person(sim, USER)
    channel_recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [mine])
    offer(sim, channel_recipient, [others])
    flush(sim, recipient)
    flush(sim, channel_recipient)
    assert rows(sim, f"user:{USER}")[0][1] == "waiting", "the closed DM row is not waiting"
    assert rows(sim, "flights")[0][1] == "waiting", "the refused digest row is not waiting"

    sim.run_for(minutes=15)
    mark = len(sim.logs)
    expired = flush(sim, recipient)
    kept = flush(sim, channel_recipient)
    assert expired.waiting == 0, f"Flushed.waiting was {expired.waiting}, expected 0"
    assert kept.waiting == 1, f"the digest recipient got Flushed.waiting {kept.waiting}, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "expired", f"row state was {stored[0][1]!r}, expected 'expired'"
    finished = sim.sql(
        "SELECT finished_at FROM deliveries WHERE recipient = ? AND thread_id = ?",
        f"user:{USER}",
        mine.thread_id,
    )
    assert finished[0][0] is not None, "the expired row has no finished_at"
    assert rows(sim, "flights")[0][1] == "waiting", (
        f"a digest delivery changed to {rows(sim, 'flights')[0][1]!r}, expected 'waiting'"
    )
    infos = [
        record.getMessage()
        for record in sim.logged("INFO", since=mark)
        if str(mine.thread_id) in record.getMessage()
        and "expired" in record.getMessage()
    ]
    assert len(infos) == 1, (
        f"{len(infos)} INFO records name deal {mine.thread_id} and say expired, expected 1"
    )
    assert "50007" in infos[0], f"the expiry record {infos[0]!r} does not name the 50007 refusal"

    sim.discord.heal()
    flush(sim, recipient)
    flush(sim, channel_recipient)
    assert not sim.discord.sent(user=USER), (
        f"an expired deal was sent: {[m.id for m in sim.discord.sent(user=USER)]}"
    )
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, (
        f"the digest recipient received {len(sim.discord.sent(channel=CHANNEL))} messages"
    )


def test_an_old_uncertain_delivery_found_in_history_is_sent(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    posted = datetime.datetime(2027, 1, 11, 9, 30, tzinfo=datetime.timezone.utc)
    deal = make_deal(sim, 1400001, posted_at=posted)
    recipient = person(sim, USER)
    offer(sim, recipient, [deal])
    broken = answer_503(sim)
    flush(sim, recipient)
    created = sim.discord.sent(user=USER)
    assert len(created) == 1, f"the accepted send created {len(created)} messages, expected 1"

    broken[0] = False
    sim.run_for(hours=1)
    result = flush(sim, recipient)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the deal arrived in {len(sent)} messages, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    assert stored[0][4] == created[0].id, (
        f"row message_id was {stored[0][4]}, expected {created[0].id}"
    )


def test_an_old_uncertain_delivery_not_found_expires_without_sending(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    posted = datetime.datetime(2027, 1, 11, 9, 30, tzinfo=datetime.timezone.utc)
    deal = make_deal(sim, 1400001, posted_at=posted)
    recipient = person(sim, USER)
    offer(sim, recipient, [deal])
    sim.discord.fail("send", 503, user=USER)
    flush(sim, recipient)
    assert not sim.discord.sent(user=USER), "the refused send created a message"

    sim.discord.heal()
    sim.run_for(hours=1)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    assert result.waiting == 0, f"Flushed.waiting was {result.waiting}, expected 0"
    assert not sim.discord.sent(user=USER), (
        f"an expired deal was sent: {[m.id for m in sim.discord.sent(user=USER)]}"
    )
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "expired", f"row state was {stored[0][1]!r}, expected 'expired'"
    infos = [
        record.getMessage()
        for record in sim.logged("INFO", since=mark)
        if str(deal.thread_id) in record.getMessage()
        and "expired" in record.getMessage()
    ]
    assert len(infos) == 1, (
        f"{len(infos)} INFO records name deal {deal.thread_id} and say expired, expected 1"
    )


def test_a_waiting_deal_nobody_wants_is_dropped(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    kept = make_deal(sim, 1400001)
    dropped = make_deal(sim, 1400002)
    offer(sim, recipient, [kept, dropped])
    mark = len(sim.logs)
    result = flush(sim, recipient, wanted=lambda deal: deal.thread_id == kept.thread_id)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"flush sent {len(sent)} messages, expected 1"
    assert sent[0].shows(kept.thread_id), "the message does not show the kept deal"
    assert not sent[0].shows(dropped.thread_id), "the message shows the dropped deal"
    stored = rows(sim, f"user:{USER}")
    assert [row[0] for row in stored] == [kept.thread_id], (
        f"rows left after the drop belong to {[row[0] for row in stored]}, "
        f"expected only {kept.thread_id}"
    )
    lines = [
        record.getMessage()
        for record in sim.logged("INFO", since=mark)
        if record.getMessage()
        == f"deal {dropped.thread_id} dropped for user:{USER}: nobody asks for it any more"
    ]
    assert len(lines) == 1, (
        f"{len(lines)} INFO records said the deal was dropped, expected 1: "
        f"{[r.getMessage() for r in sim.logged('INFO', since=mark)]}"
    )

    offer(sim, recipient, [dropped])
    again = flush(sim, recipient)
    assert again.sent == 1, f"after offering it again Flushed.sent was {again.sent}, expected 1"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 2, f"flush sent {len(sent)} messages in total, expected 2"
    stored = rows(sim, f"user:{USER}")
    assert [row[0] for row in stored] == [kept.thread_id, dropped.thread_id], (
        f"rows belong to {[row[0] for row in stored]}, expected both deals"
    )


def test_waiting_people_lists_only_persons_with_open_rows(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    digest_recipient = digest(sim, "flights", CHANNEL)
    sim.discord.fail("send", 503, user=OTHER)
    offer(sim, person(sim, USER), [make_deal(sim, 1400001)])
    offer(sim, person(sim, OTHER), [make_deal(sim, 1400002)])
    offer(sim, person(sim, 5), [make_deal(sim, 1400003)])
    offer(sim, digest_recipient, [make_deal(sim, 1400004)])
    flush(sim, person(sim, USER))
    flush(sim, person(sim, OTHER))
    flush(sim, person(sim, 5))
    flush(sim, digest_recipient)

    async def run(bot: Any) -> list[int]:
        return cast(list[int], await bot.outbox.waiting_people())

    people = sim.call(run)
    assert people == [OTHER], f"waiting_people returned {people}, expected [{OTHER}]"


def fail_posts_showing(sim: Sim, thread_id: int, status: int, code: int) -> list[bool]:
    hits: list[bool] = []
    original = sim.discord.dispatch

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if method == "POST" and url.path.endswith("/messages"):
            if str(thread_id) in json.dumps(body.get("embeds")):
                hits.append(True)
                return status, {"code": code, "message": "refused"}
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    return hits


def check_once(sim: Sim, thread_ids: list[int], **filters: Any) -> None:
    for thread_id in thread_ids:
        shown = delivered_messages(sim, thread_id, **filters)
        assert len(shown) == 1, (
            f"deal {thread_id} appears in {len(shown)} messages, expected 1"
        )


@pytest.mark.parametrize(("status", "code"), [(400, 240000), (403, 200000), (400, 0)])
@pytest.mark.parametrize("kind", ["digest", "person"])
def test_a_refused_content_does_not_hold_up_the_others(
    sim: Sim, kind: str, status: int, code: int
) -> None:
    sim.boot(f"{DAY} 10:00")
    is_digest = kind == "digest"
    recipient = digest(sim, "flights", CHANNEL) if is_digest else person(sim, USER)
    target: dict[str, Any] = {"channel": CHANNEL} if is_digest else {"user": USER}
    deals = [make_deal(sim, 1400001 + index) for index in range(12)]
    offer(sim, recipient, deals)
    fail_posts_showing(sim, BAD_DEAL, status, code)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    assert (result.sent, result.waiting) == (11, 1), (
        f"first Flushed was {result}, expected 11 sent and 1 waiting"
    )
    again = flush(sim, recipient)
    assert (again.sent, again.waiting) == (0, 1), (
        f"second Flushed was {again}, expected nothing sent and 1 waiting"
    )
    check_once(sim, [d.thread_id for d in deals if d.thread_id != BAD_DEAL], **target)
    warnings = [record.getMessage() for record in sim.logged("WARNING", since=mark)]
    assert len(warnings) == 1, f"logged {warnings}, expected one WARNING"


def test_missing_permissions_stop_after_one_post(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001 + index) for index in range(12)])
    hits = fail_posts_showing(sim, BAD_DEAL, 403, 50013)
    for number in (1, 2):
        flush(sim, recipient)
        assert len(hits) == number, f"{len(hits)} POSTs after {number} flushes, expected {number}"
    assert not sim.discord.sent(channel=CHANNEL), "a message was sent past the refusal"


@pytest.mark.parametrize("restart", [False, True])
def test_a_batch_that_always_fails_does_not_block_the_rest(sim: Sim, restart: bool) -> None:
    sim.boot(f"{DAY} 10:00")
    batch = list(range(1400002, 1400012))
    later = list(range(1400101, 1400111))
    nine = [thread_id for thread_id in batch if thread_id != BAD_DEAL]
    fail_posts_showing(sim, BAD_DEAL, 500, 0)

    def run() -> None:
        flush(sim, digest(sim, "category:1", CHANNEL))

    offer(sim, digest(sim, "category:1", CHANNEL), [make_deal(sim, i) for i in batch])
    run()
    offer(sim, digest(sim, "category:1", CHANNEL), [make_deal(sim, i) for i in later])
    run()
    run()
    check_once(sim, later, channel=CHANNEL)
    for number in range(4, 16):
        if restart and number == 6:
            sim.boot()
        run()
    check_once(sim, later + nine, channel=CHANNEL)
    assert not delivered_messages(sim, BAD_DEAL, channel=CHANNEL), "the bad deal arrived"


def test_a_second_uncertain_send_is_looked_up_from_its_own_time(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "category:1", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)
    sim.discord.heal()
    sim.run_for(minutes=1)
    for _ in range(600):
        sim.discord.gateway_message_payload(USER, "hej", admin=False, channel_id=CHANNEL)
    sim.run_for(minutes=10)
    broken = answer_503(sim)
    flush(sim, recipient)
    broken[0] = False
    sim.run_for(minutes=10)
    result = flush(sim, recipient)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    check_once(sim, [1400001], channel=CHANNEL)


def test_the_delivery_of_another_recipient_is_not_taken(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    first = digest(sim, "category:1", CHANNEL)
    second = digest(sim, "category:2", CHANNEL)
    offer(sim, first, [make_deal(sim, 1400001)])
    offer(sim, second, [make_deal(sim, 1400001)])
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, first)
    sim.discord.heal()
    flush(sim, second)
    result = flush(sim, first)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    ids = [message.id for message in sim.discord.sent(channel=CHANNEL)]
    assert len(ids) == 2, f"{len(ids)} messages were sent, expected 2"
    stored = [rows(sim, key)[0][4] for key in ("category:2", "category:1")]
    assert stored == ids, f"stored message ids were {stored}, expected {ids}"


def test_unknown_own_member_and_empty_history_is_unreadable(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)
    sim.discord.heal()
    sim.monkeypatch.setattr(discord.Guild, "me", property(lambda guild: None))
    mark = len(sim.logs)
    result = flush(sim, recipient)
    assert result.sent == 1, f"Flushed.sent was {result.sent}, expected 1"
    warnings = [record.getMessage() for record in sim.logged("WARNING", since=mark)]
    assert len(warnings) == 1, f"logged {warnings}, expected one WARNING"
    assert "may not read message history" in warnings[0], f"WARNING was {warnings[0]!r}, expected the unreadable history"


@pytest.mark.parametrize("kind", ["digest", "person"])
def test_an_unreadable_stored_deal_does_not_block_the_others(sim: Sim, kind: str) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL) if kind == "digest" else person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001), make_deal(sim, BAD_DEAL)])

    async def corrupt(bot: Any) -> None:
        async with bot.db.transaction() as conn:
            await conn.execute(
                "UPDATE deliveries SET deal = '{' WHERE thread_id = ?", (BAD_DEAL,)
            )

    sim.call(corrupt)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    flush(sim, recipient)
    assert (result.sent, result.waiting) == (1, 0), (
        f"Flushed was {result}, expected 1 sent and 0 waiting"
    )
    stored = {row[0]: (row[1], row[5]) for row in rows(sim, recipient.key)}
    assert stored[BAD_DEAL] == ("expired", "unreadable stored deal"), f"rows were {stored}, expected the bad deal expired"
    errors = [record.getMessage() for record in sim.logged("ERROR", since=mark)]
    assert len(errors) == 1, f"logged {errors}, expected one ERROR"
    assert str(BAD_DEAL) in errors[0], f"ERROR {errors[0]!r} does not name the deal"
    assert recipient.key in errors[0], f"ERROR {errors[0]!r} does not name the recipient"


def test_a_failing_deal_is_split_off_and_fresh_deals_go_first(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "category:1", CHANNEL)
    fail_posts_showing(sim, BAD_DEAL, 503, 0)
    offer(sim, recipient, [make_deal(sim, BAD_DEAL)])
    offered: list[int] = []
    for number in range(1, 13):
        new = [1410000 + number * 100 + index for index in range(10)]
        offered.extend(new)
        offer(sim, recipient, [make_deal(sim, thread_id) for thread_id in new])
        flush(sim, recipient)
        if number >= 3:
            check_once(sim, new, channel=CHANNEL)
    check_once(sim, offered, channel=CHANNEL)
    assert not delivered_messages(sim, BAD_DEAL, channel=CHANNEL), "the bad deal arrived"


@pytest.mark.parametrize("code", [50008, 50024, 50033])
def test_a_refused_recipient_stops_after_one_post(sim: Sim, code: int) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001 + index) for index in range(12)])
    sim.discord.fail("send", 400, code, "Cannot send here", channel=CHANNEL)
    bodies = record_bodies(sim)
    for number in (1, 2):
        result = flush(sim, recipient)
        assert len(bodies) == number, f"{len(bodies)} POSTs after {number} flushes, expected {number}"
        assert (result.sent, result.waiting) == (0, 12), (
            f"Flushed was {result}, expected nothing sent and 12 waiting"
        )


@pytest.mark.parametrize(
    ("limited", "left"),
    [
        pytest.param(["start_private_message"], "waiting", id="open"),
        pytest.param(["send_message"], "sending", id="send"),
        pytest.param(["send_message", "logs_from"], "sending", id="history"),
    ],
)
def test_long_rate_limit_is_tried_again(sim: Sim, limited: list[str], left: str) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    hits: list[str] = []

    def limit_once(name: str) -> None:
        original = getattr(sim.bot.http, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            if name not in hits:
                hits.append(name)
                raise discord.RateLimited(1800)
            return original(*args, **kwargs)

        sim.monkeypatch.setattr(sim.bot.http, name, call)

    for name in limited:
        limit_once(name)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    for count in range(1, len(limited) + 1):
        result = flush(sim, recipient)
        assert hits == limited[:count], f"the rate limits hit were {hits}"
        assert (result.sent, result.waiting) == (0, 1), f"flush {count} gave {result}"
        assert "RateLimited" in result.reason, f"the reason was {result.reason!r}"
        assert [row[1] for row in rows(sim, f"user:{USER}")] == [left]
    assert flush(sim, recipient).sent == 1
    got = delivered_messages(sim, 1400001, user=USER)
    assert len(got) == 1, f"the deal arrived {len(got)} times, expected 1"


@pytest.mark.parametrize("kind", ["digest", "person"])
def test_repeated_rate_limits_leave_one_message(sim: Sim, kind: str) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    is_digest = kind == "digest"
    recipient = digest(sim, "category:1", CHANNEL) if is_digest else person(sim, USER)
    target: dict[str, Any] = {"channel": CHANNEL} if is_digest else {"user": USER}
    ids = [1400001 + index for index in range(10)]
    offer(sim, recipient, [make_deal(sim, thread_id) for thread_id in ids])
    original = sim.bot.http.send_message
    hits: list[datetime.datetime] = []

    def send_message(*args: Any, **kwargs: Any) -> Any:
        if len(hits) < 5:
            hits.append(sim.now)
            raise discord.RateLimited(1800)
        return original(*args, **kwargs)

    sim.monkeypatch.setattr(sim.bot.http, "send_message", send_message)
    for number in range(1, 6):
        mark = len(sim.logs)
        result = flush(sim, recipient)
        assert len(hits) == number, f"{len(hits)} sends after {number} flushes"
        assert (result.sent, result.waiting) == (0, 10), f"flush {number} gave {result}"
        stored = {(row[1], row[5]) for row in rows(sim, recipient.key)}
        assert stored == {("sending", result.reason)}, f"rows were {stored}"
        assert "RateLimited" in result.reason, f"the reason was {result.reason!r}"
        logged = [record.getMessage() for record in sim.logged("WARNING", since=mark)]
        assert len(logged) == 1, f"flush {number} logged {logged}, expected one WARNING"
        sim.run_for(minutes=15)
    result = flush(sim, recipient)
    assert (result.sent, result.waiting) == (10, 0), f"the last flush gave {result}"
    check_once(sim, ids, **target)
    messages = {message.id for i in ids for message in delivered_messages(sim, i, **target)}
    assert len(messages) == 1, f"the deals came in {len(messages)} messages, expected 1"


OLD_POST = datetime.datetime(2027, 1, 2, 9, 0, tzinfo=datetime.timezone.utc)
HELD_REASON = "older deals wait for the group page"
STALE_LINE = "expired for category:1: posted before 2027-01-05 10:30 and no longer offered, "


def age_limit(sim: Sim, *, hold: bool = False) -> Any:
    """Posted over a week before 10:30 and not offered since 10:30."""
    now = datetime.datetime(2027, 1, 12, 9, 30, tzinfo=datetime.timezone.utc)
    return module(sim, "outbox").AgeLimit(now - datetime.timedelta(days=7), now, hold)


def old_deal(sim: Sim, thread_id: int) -> Any:
    return make_deal(sim, thread_id, posted_at=OLD_POST)


def states(sim: Sim, key: str = "category:1") -> dict[int, str]:
    return {row[0]: row[1] for row in rows(sim, key)}


def expiry_lines(sim: Sim, mark: int) -> list[str]:
    return [
        record.getMessage()
        for record in sim.logged("INFO", since=mark)
        if "expired" in record.getMessage()
    ]


def set_offered_at(sim: Sim, thread_id: int, value: float | None) -> None:
    async def write(bot: Any) -> None:
        async with bot.db.transaction() as conn:
            await conn.execute(
                "UPDATE deliveries SET offered_at = ? WHERE thread_id = ?", (value, thread_id)
            )

    sim.call(write)


def boot_with(sim: Sim, deals: list[int], fresh: tuple[int, ...] = ()) -> Any:
    """Offers the deals at 10:00, those in fresh as posted today, and waits until 11:00."""
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "category:1", CHANNEL)
    offer(sim, recipient, [make_deal(sim, i) if i in fresh else old_deal(sim, i) for i in deals])
    return recipient


@pytest.mark.parametrize("refused", [False, True])
def test_a_stale_deal_expires_with_the_reason(sim: Sim, refused: bool) -> None:
    recipient = boot_with(sim, [1400001])
    why = "never tried"
    if refused:
        sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
        flush(sim, recipient)
        sim.discord.heal()
        why = "HTTP 403 (50013): Missing Permissions"
    sim.run_for(hours=1)
    mark = len(sim.logs)
    result = flush(sim, recipient, limit=age_limit(sim))
    assert (result.sent, result.waiting, result.reason) == (0, 0, None), f"Flushed was {result}"
    assert not sim.discord.sent(channel=CHANNEL), "a stale deal was sent"
    assert expiry_lines(sim, mark) == [f"deal 1400001 {STALE_LINE}{why}"]
    [(state, finished, reason)] = sim.sql(
        "SELECT state, finished_at, reason FROM deliveries WHERE thread_id = 1400001"
    )
    assert state == "expired", f"row state was {state!r}, expected 'expired'"
    assert finished is not None, "the expired row has no finished_at"
    assert reason == (why if refused else None), f"stored reason was {reason!r}"


def test_a_stale_deal_with_unknown_offer_time_expires(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])
    set_offered_at(sim, 1400001, None)
    flush(sim, recipient, limit=age_limit(sim))
    assert states(sim) == {1400001: "expired"}, f"states were {states(sim)}"


@pytest.mark.parametrize("hold", [False, True])
def test_an_old_deal_offered_again_is_sent(sim: Sim, hold: bool) -> None:
    recipient = boot_with(sim, [1400001])
    sim.run_for(hours=1)
    offer(sim, recipient, [old_deal(sim, 1400001)])
    result = flush(sim, recipient, limit=age_limit(sim, hold=hold))
    assert (result.sent, result.waiting, result.reason) == (1, 0, None), f"Flushed was {result}"
    check_once(sim, [1400001], channel=CHANNEL)


@pytest.mark.parametrize("hold", [False, True])
def test_a_new_deal_offered_long_ago_is_sent(sim: Sim, hold: bool) -> None:
    recipient = boot_with(sim, [1400001], fresh=(1400001,))
    sim.run_for(hours=1)
    result = flush(sim, recipient, limit=age_limit(sim, hold=hold))
    assert (result.sent, result.waiting, result.reason) == (1, 0, None), f"Flushed was {result}"
    check_once(sim, [1400001], channel=CHANNEL)


@pytest.mark.parametrize("at_limit", ["posted", "offered"])
def test_a_deal_exactly_at_a_limit_is_sent(sim: Sim, at_limit: str) -> None:
    sim.boot(f"{DAY} 10:00")
    limit = age_limit(sim)
    recipient = digest(sim, "category:1", CHANNEL)
    posted = limit.posted_before if at_limit == "posted" else OLD_POST
    offer(sim, recipient, [make_deal(sim, 1400001, posted_at=posted)])
    if at_limit == "offered":
        set_offered_at(sim, 1400001, limit.offered_before.timestamp())
    assert flush(sim, recipient, limit=limit).sent == 1


def test_an_offer_during_the_expiry_keeps_the_deal(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])
    sim.run_for(hours=1)
    outbox = sim.bot.outbox
    original = outbox._open_rows
    calls: list[int] = []

    async def open_rows(key: str) -> Any:
        found = await original(key)
        calls.append(1)
        # the second read is the one that judges the age
        if len(calls) == 2:
            await outbox.offer(recipient, [old_deal(sim, 1400001)])
        return found

    sim.monkeypatch.setattr(outbox, "_open_rows", open_rows)
    result = flush(sim, recipient, limit=age_limit(sim))
    assert len(calls) >= 2, "the deals were not read again"
    assert result.sent == 1, f"Flushed was {result}, expected the deal sent"


def test_hold_keeps_a_stale_deal_until_a_flush_without_it(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])
    sim.run_for(hours=1)
    before = sim.sql("SELECT * FROM deliveries")
    mark = len(sim.logs)
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    result = flush(sim, recipient, limit=age_limit(sim, hold=True))
    assert (result.sent, result.waiting, result.reason) == (0, 1, HELD_REASON), (
        f"Flushed was {result}"
    )
    assert calls == [], f"requests were made for a held deal: {calls}"
    assert sim.sql("SELECT * FROM deliveries") == before, "the held row changed"
    assert expiry_lines(sim, mark) == []

    result = flush(sim, recipient, limit=age_limit(sim))
    assert (result.sent, result.waiting, result.reason) == (0, 0, None), f"Flushed was {result}"
    assert expiry_lines(sim, mark) == [f"deal 1400001 {STALE_LINE}never tried"]
    assert not sim.discord.sent(channel=CHANNEL), "a stale deal was sent"


def test_hold_sends_the_other_deals(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001, 1400002], fresh=(1400002,))
    sim.run_for(hours=1)
    result = flush(sim, recipient, limit=age_limit(sim, hold=True))
    assert (result.sent, result.waiting, result.reason) == (1, 1, HELD_REASON), (
        f"Flushed was {result}"
    )
    assert states(sim) == {1400001: "waiting", 1400002: "sent"}, f"states were {states(sim)}"
    check_once(sim, [1400002], channel=CHANNEL)
    assert not delivered_messages(sim, 1400001, channel=CHANNEL), "the held deal was sent"


@pytest.mark.parametrize("status", [403, 503])
def test_hold_does_not_hide_why_the_flush_stopped(sim: Sim, status: int) -> None:
    recipient = boot_with(sim, [1400001, 1400002], fresh=(1400002,))
    sim.run_for(hours=1)
    sim.discord.fail("send", status, 50013, "no", channel=CHANNEL)
    result = flush(sim, recipient, limit=age_limit(sim, hold=True))
    assert (result.sent, result.waiting) == (0, 2), f"Flushed was {result}"
    assert str(status) in result.reason, f"the reason was {result.reason!r}"


def test_hold_does_not_hide_a_refused_deal(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001, 1400002], fresh=(1400002,))
    sim.run_for(hours=1)
    fail_posts_showing(sim, 1400002, 400, 240000)
    result = flush(sim, recipient, limit=age_limit(sim, hold=True))
    assert (result.sent, result.waiting) == (0, 2), f"Flushed was {result}"
    assert "240000" in result.reason, f"the reason was {result.reason!r}"


def test_a_stale_uncertain_deal_found_in_the_history_is_sent(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])
    broken = answer_503(sim)
    flush(sim, recipient)
    broken[0] = False
    sim.run_for(hours=1)
    mark = len(sim.logs)
    result = flush(sim, recipient, limit=age_limit(sim))
    assert (result.sent, result.waiting, result.reason) == (1, 0, None), f"Flushed was {result}"
    assert states(sim) == {1400001: "sent"}, f"states were {states(sim)}"
    assert expiry_lines(sim, mark) == []
    check_once(sim, [1400001], channel=CHANNEL)


@pytest.mark.parametrize("hold", [False, True])
def test_a_stale_uncertain_deal_not_found_is_judged_like_the_others(sim: Sim, hold: bool) -> None:
    recipient = boot_with(sim, [1400001])
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)
    sim.discord.heal()
    sim.run_for(hours=1)
    mark = len(sim.logs)
    result = flush(sim, recipient, limit=age_limit(sim, hold=hold))
    assert (result.sent, result.waiting) == (0, int(hold)), f"Flushed was {result}"
    assert states(sim) == {1400001: "waiting" if hold else "expired"}, f"states: {states(sim)}"
    lines = expiry_lines(sim, mark)
    assert len(lines) == (0 if hold else 1), f"logged {lines}"
    assert all("503" in line for line in lines), f"logged {lines}, expected the 503 named"
    assert not sim.discord.sent(channel=CHANNEL), "a stale deal was sent"


@pytest.mark.parametrize("broken", ["history", "channel"])
def test_nothing_expires_while_the_lookup_fails(sim: Sim, broken: str) -> None:
    recipient = boot_with(sim, [1400001])
    answering = answer_503(sim)
    flush(sim, recipient)
    answering[0] = False
    offer(sim, recipient, [old_deal(sim, 1400002)])
    sim.run_for(hours=1)
    mark = len(sim.logs)
    if broken == "history":
        sim.discord.fail("history", 503)
        result = flush(sim, recipient, limit=age_limit(sim))
    else:
        missing = digest(sim, "category:1", UNKNOWN_CHANNEL)
        result = flush(sim, missing, limit=age_limit(sim))
    assert (result.sent, result.waiting) == (0, 2), f"Flushed was {result}"
    assert states(sim) == {1400001: "sending", 1400002: "waiting"}, f"states: {states(sim)}"
    assert expiry_lines(sim, mark) == []


def test_an_uncertain_deal_is_sent_again_when_the_history_is_closed(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001, 1400002], fresh=(1400002,))
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)
    sim.discord.heal()
    sim.discord.fail("history", 403, 50001, "Missing Access")
    sim.run_for(hours=1)
    result = flush(sim, recipient, limit=age_limit(sim))
    assert (result.sent, result.waiting) == (2, 0), f"Flushed was {result}"
    messages = sim.discord.sent(channel=CHANNEL)
    assert len(messages) == 1, f"the batch came in {len(messages)} messages, expected 1"


@pytest.mark.parametrize("hold", [False, True])
def test_the_rest_of_a_partly_stale_batch_is_sent(sim: Sim, hold: bool) -> None:
    recipient = boot_with(sim, [1400001, 1400002, 1400003], fresh=(1400002, 1400003))
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)
    nonces = {row[2] for row in rows(sim, "category:1")}
    assert len(nonces) == 1, f"the deals have nonces {nonces}, expected one batch"
    sim.discord.heal()
    sim.run_for(hours=1)
    result = flush(sim, recipient, limit=age_limit(sim, hold=hold))
    assert (result.sent, result.waiting) == (2, int(hold)), f"Flushed was {result}"
    left = "waiting" if hold else "expired"
    assert states(sim) == {1400001: left, 1400002: "sent", 1400003: "sent"}
    check_once(sim, [1400002, 1400003], channel=CHANNEL)
    assert not delivered_messages(sim, 1400001, channel=CHANNEL), "the stale deal was sent"


def test_offer_adds_only_unknown_deals(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "category:1", CHANNEL)
    deals = [make_deal(sim, 1400001 + index) for index in range(3)]
    assert offer(sim, recipient, []) == 0
    assert offer(sim, recipient, deals[:2]) == 2
    assert offer(sim, recipient, deals) == 1
    assert offer(sim, recipient, deals) == 0
    twice = make_deal(sim, 1400009)
    assert offer(sim, recipient, [twice, twice]) == 1
    assert offer(sim, digest(sim, "category:2", CHANNEL), deals) == 3


@pytest.mark.parametrize("state", ["waiting", "sending", "sent", "expired"])
def test_offering_again_refreshes_only_the_time_of_an_open_deal(sim: Sim, state: str) -> None:
    recipient = boot_with(sim, [1400001])
    if state == "sending":
        sim.discord.fail("send", 503, channel=CHANNEL)
    if state in ("sending", "sent"):
        flush(sim, recipient)
    sim.run_for(hours=1)
    if state == "expired":
        flush(sim, recipient, limit=age_limit(sim))
    assert states(sim) == {1400001: state}, f"states were {states(sim)}"
    columns = (
        "SELECT state, deal, nonce, attempt_at, message_id, finished_at, reason FROM deliveries"
    )
    before = sim.sql(columns)
    [(first,)] = sim.sql("SELECT offered_at FROM deliveries")
    changed = make_deal(sim, 1400001, title="Inny tytul")
    now = sim.now.timestamp()
    assert offer(sim, recipient, [changed]) == 0
    assert sim.sql(columns) == before, f"the row changed to {sim.sql(columns)}"
    [(second,)] = sim.sql("SELECT offered_at FROM deliveries")
    if state in ("waiting", "sending"):
        assert second >= now, f"offered_at was {second}, expected at least {now}"
    else:
        assert second == first, f"offered_at changed from {first} to {second}"


def bring_to(sim: Sim, recipient: Any, state: str) -> None:
    """Brings the deal offered by boot_with() to the state and lets an hour pass."""
    if state == "sending":
        sim.discord.fail("send", 503, channel=CHANNEL)
    if state in ("sending", "sent"):
        flush(sim, recipient)
    sim.run_for(hours=1)
    if state == "expired":
        flush(sim, recipient, limit=age_limit(sim))
    require(states(sim) == {1400001: state}, f"states were {states(sim)}")


def dismiss(sim: Sim, recipient: Any, deals: list[Any]) -> None:
    async def run(bot: Any) -> None:
        await bot.outbox.dismiss(recipient, deals, "expired on Pepper")

    sim.call(run)


def test_a_listed_deal_comes_back_after_it_expired(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001, 1400002])
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    flush(sim, recipient)
    sim.discord.heal()
    sim.run_for(hours=1)
    flush(sim, recipient, limit=age_limit(sim))
    require(states(sim) == {1400001: "expired", 1400002: "expired"}, f"{states(sim)}")
    now = sim.now.timestamp()
    again = [make_deal(sim, i, title="Inny tytul", posted_at=OLD_POST) for i in (1400001, 1400002)]
    assert offer(sim, recipient, again, listed=(1400001, 1400003)) == 0
    [(deal, offered, *rest)] = sim.sql(
        "SELECT deal, offered_at, nonce, attempt_at, finished_at, reason FROM deliveries "
        "WHERE state = 'waiting'"
    )
    assert json.loads(deal)["title"] == "Inny tytul"
    assert offered >= now, f"offered_at was {offered}, expected at least {now}"
    assert rest == [None] * 4, f"the row kept {rest}"
    assert flush(sim, recipient, limit=age_limit(sim)).sent == 1
    assert states(sim) == {1400001: "sent", 1400002: "expired"}
    check_once(sim, [1400001], channel=CHANNEL)


@pytest.mark.parametrize("state", ["waiting", "sending", "sent"])
def test_listed_changes_no_deal_that_has_not_expired(sim: Sim, state: str) -> None:
    recipient = boot_with(sim, [1400001])
    bring_to(sim, recipient, state)
    columns = (
        "SELECT state, deal, nonce, attempt_at, message_id, finished_at, reason FROM deliveries"
    )
    before = sim.sql(columns)
    changed = make_deal(sim, 1400001, title="Inny tytul")
    assert offer(sim, recipient, [changed], listed=(1400001,)) == 0
    assert sim.sql(columns) == before, f"the row changed to {sim.sql(columns)}"


def test_a_dismissed_deal_is_not_sent_until_it_is_listed(sim: Sim) -> None:
    recipient = boot_with(sim, [])
    deal = make_deal(sim, 1400001)
    mark = len(sim.logs)
    dismiss(sim, recipient, [])
    dismiss(sim, recipient, [deal])
    [row] = sim.sql("SELECT state, finished_at IS NOT NULL, reason FROM deliveries")
    assert row == ("expired", 1, "expired on Pepper"), f"the row was {row}"
    assert not [r for r in sim.logged("INFO", since=mark) if "dropped" in r.getMessage()]
    assert offer(sim, recipient, [deal]) == 0
    assert flush(sim, recipient).sent == 0
    offer(sim, recipient, [deal], listed=(1400001,))
    assert flush(sim, recipient).sent == 1
    check_once(sim, [1400001], channel=CHANNEL)


def test_dismissing_drops_a_waiting_deal(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001, 1400002])
    mark = len(sim.logs)
    dismiss(sim, recipient, [old_deal(sim, 1400001)])
    lines = [r.getMessage() for r in sim.logged("INFO", since=mark)]
    assert lines.count("deal 1400001 dropped for category:1: expired on Pepper") == 1, lines
    [row] = sim.sql(
        "SELECT state, finished_at IS NOT NULL, reason FROM deliveries WHERE thread_id = 1400001"
    )
    assert row == ("expired", 1, "expired on Pepper"), f"the row was {row}"
    assert flush(sim, recipient).sent == 1
    assert states(sim) == {1400001: "expired", 1400002: "sent"}


@pytest.mark.parametrize("state", ["sending", "sent", "expired"])
def test_dismissing_leaves_the_other_states(sim: Sim, state: str) -> None:
    recipient = boot_with(sim, [1400001])
    bring_to(sim, recipient, state)
    before = sim.sql("SELECT * FROM deliveries")
    mark = len(sim.logs)
    dismiss(sim, recipient, [old_deal(sim, 1400001)])
    assert sim.sql("SELECT * FROM deliveries") == before
    assert not [r for r in sim.logged("INFO", since=mark) if "dropped" in r.getMessage()]


NOTICE = discord.Embed(title="Podzespoly", description="Group pages blocked")


def announce(sim: Sim, recipient: Any) -> Any:
    async def run(bot: Any) -> Any:
        return await bot.outbox.announce(recipient, NOTICE)

    return sim.call(run)


def test_an_announcement_is_sent_and_touches_no_delivery(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])
    before = sim.sql("SELECT * FROM deliveries")
    mark = len(sim.logs)
    result = announce(sim, recipient)
    assert result == module(sim, "outbox").Flushed(), f"Flushed was {result}"
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.embeds[0]["description"] == NOTICE.description, f"sent {message.embeds}"
    assert sim.sql("SELECT * FROM deliveries") == before, "a delivery changed"
    assert not sim.logged("WARNING", since=mark)


@pytest.mark.parametrize("kind", ["403", "unknown channel", "network", "rate limit"])
def test_a_failed_announcement_is_a_result(sim: Sim, kind: str) -> None:
    recipient = boot_with(sim, [1400001])
    expected = "HTTP 403 (50013): Missing Permissions"
    if kind == "403":
        sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    elif kind == "unknown channel":
        recipient = digest(sim, "category:1", UNKNOWN_CHANNEL)
        expected = "HTTP 404 (10003): Unknown Channel"
    else:
        limited = kind == "rate limit"
        error = discord.RateLimited(1800) if limited else OSError("network is unreachable")
        expected = f"{type(error).__name__}: {error}"
        break_send(sim, error)
    before = sim.sql("SELECT * FROM deliveries")
    mark = len(sim.logs)
    result = announce(sim, recipient)
    assert (result.sent, result.waiting, result.reason) == (0, 0, expected), f"got {result}"
    assert result.unknown_channel is (kind == "unknown channel"), f"got {result}"
    warnings = [record.getMessage() for record in sim.logged("WARNING", since=mark)]
    assert warnings == [f"category:1: announcement failed: {expected}"], f"logged {warnings}"
    assert sim.sql("SELECT * FROM deliveries") == before, "a delivery changed"


def test_an_announcement_waits_for_a_running_flush(sim: Sim) -> None:
    recipient = boot_with(sim, [1400001])

    async def run(bot: Any) -> bool:
        async with bot.outbox._locks[recipient.key]:
            task = asyncio.create_task(bot.outbox.announce(recipient, NOTICE))
            for _ in range(20):
                await asyncio.sleep(0)
            early = bool(sim.discord.sent(channel=CHANNEL))
        await task
        return early

    assert sim.call(run) is False, "the announcement did not wait for the lock"
    assert len(sim.discord.sent(channel=CHANNEL)) == 1


def answer_after_sending(
    sim: Sim, answers: list[tuple[int, int, str]]
) -> list[int]:
    """Lets Discord accept each POST, then answers the first attempts from the list."""
    original = sim.discord._send_request
    calls: list[int] = []

    async def send_request(
        channel_id: int, body: Any, kind: str, user_id: int | None
    ) -> tuple[int, Any]:
        calls.append(1)
        status, payload = await original(channel_id, body, kind, user_id)
        index = len(calls) - 1
        if index < len(answers):
            status, code, message = answers[index]
            return status, {"code": code, "message": message}
        return status, payload

    sim.monkeypatch.setattr(sim.discord, "_send_request", send_request)
    return calls


def test_a_repeat_refused_after_a_server_error_is_found_in_the_history(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    calls = answer_after_sending(
        sim,
        [(500, 0, "Internal Server Error"), (403, 50013, "Missing Permissions")],
    )
    first = flush(sim, recipient)
    assert len(calls) == 2, f"discord.py made {len(calls)} attempts, expected 2"
    assert first.sent == 0, f"Flushed.sent was {first.sent}, expected 0"
    assert first.waiting == 1, f"Flushed.waiting was {first.waiting}, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "sending", f"row state was {stored[0][1]!r}, expected 'sending'"
    assert len(sim.discord.sent(user=USER)) == 1, (
        f"the accepted send created {len(sim.discord.sent(user=USER))} messages, expected 1"
    )

    sim.run_for(minutes=1)
    second = flush(sim, recipient)
    assert second.sent == 1, f"Flushed.sent was {second.sent}, expected 1"
    assert second.waiting == 0, f"Flushed.waiting was {second.waiting}, expected 0"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the deal arrived in {len(sent)} messages, expected 1"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    assert stored[0][4] == sent[0].id, (
        f"row message_id was {stored[0][4]}, expected {sent[0].id}"
    )


def test_a_repeat_refused_with_bad_request_keeps_the_whole_batch(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    deals = [make_deal(sim, 1400001 + index) for index in range(3)]
    offer(sim, recipient, deals)
    calls = answer_after_sending(
        sim,
        [(500, 0, "Internal Server Error"), (400, 0, "Bad Request")],
    )
    first = flush(sim, recipient)
    assert len(calls) == 2, f"discord.py made {len(calls)} attempts, expected 2"
    assert first.sent == 0, f"Flushed.sent was {first.sent}, expected 0"
    stored = rows(sim, f"user:{USER}")
    assert [row[1] for row in stored] == ["sending", "sending", "sending"], (
        f"states after the refused repeat were {[row[1] for row in stored]}"
    )
    assert len(sim.discord.sent(user=USER)) == 1, (
        f"the accepted send created {len(sim.discord.sent(user=USER))} messages, expected 1"
    )

    sim.run_for(minutes=1)
    second = flush(sim, recipient)
    assert second.sent == 3, f"Flushed.sent was {second.sent}, expected 3"
    assert second.waiting == 0, f"Flushed.waiting was {second.waiting}, expected 0"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the deals arrived in {len(sent)} messages, expected 1"
    for deal in deals:
        matching = delivered_messages(sim, deal.thread_id, user=USER)
        assert len(matching) == 1, (
            f"deal {deal.thread_id} appears in {len(matching)} messages, expected 1"
        )
    stored = rows(sim, f"user:{USER}")
    assert all(row[4] == sent[0].id for row in stored), (
        f"message ids were {[row[4] for row in stored]}, expected {sent[0].id}"
    )


def test_a_quick_refusal_is_released_without_a_history_request(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", user=USER)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    result = flush(sim, recipient)
    assert result.sent == 0, f"Flushed.sent was {result.sent}, expected 0"
    stored = rows(sim, f"user:{USER}")
    assert stored[0][1] == "waiting", f"row state was {stored[0][1]!r}, expected 'waiting'"
    assert stored[0][2] is None, f"nonce was {stored[0][2]!r}, expected released"
    history = [
        call for call in calls if call[0] == "GET" and call[1].endswith("/messages")
    ]
    assert history == [], f"history was requested after a quick refusal: {history}"

    sim.discord.heal()
    healed = flush(sim, recipient)
    assert healed.sent == 1, f"after heal Flushed.sent was {healed.sent}, expected 1"
    assert len(delivered_messages(sim, 1400001, user=USER)) == 1, (
        "after heal the deal was not delivered exactly once"
    )
    history = [
        call for call in calls if call[0] == "GET" and call[1].endswith("/messages")
    ]
    assert history == [], f"history was requested after the refusal: {history}"


def test_an_announcement_refused_after_a_server_error_is_uncertain(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    calls = answer_after_sending(
        sim,
        [(500, 0, "Internal Server Error"), (403, 50013, "Missing Permissions")],
    )
    result = announce(sim, recipient)
    assert len(calls) == 2, f"discord.py made {len(calls)} attempts, expected 2"
    assert result.uncertain is True, f"Flushed.uncertain was {result.uncertain}"
    assert result.reason == "HTTP 403 (50013): Missing Permissions", (
        f"Flushed.reason was {result.reason!r}"
    )
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, (
        f"the accepted announcement created {len(sim.discord.sent(channel=CHANNEL))} messages"
    )


@pytest.mark.parametrize(
    ("code", "effect"),
    [
        (20016, "stop"),
        (20028, "stop"),
        (20029, "stop"),
        (40004, "stop"),
        (40058, "stop"),
        (50083, "stop"),
        (160005, "stop"),
        (20009, "split"),
    ],
)
def test_each_new_code_stops_the_recipient_or_splits_the_batch(
    sim: Sim, code: int, effect: str
) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    deals = [make_deal(sim, 1400001 + index) for index in range(12)]
    offer(sim, recipient, deals)
    if effect == "stop":
        sim.discord.fail("send", 400, code, "Cannot send here", channel=CHANNEL)
        bodies = record_bodies(sim)
        for number in (1, 2):
            result = flush(sim, recipient)
            assert len(bodies) == number, (
                f"code {code}: {len(bodies)} POSTs after {number} flush(es), expected {number}"
            )
            assert (result.sent, result.waiting) == (0, 12), (
                f"code {code} was expected to stop the recipient, Flushed was {result}"
            )
        stored = rows(sim, "flights")
        assert all(row[1] == "waiting" for row in stored), (
            f"code {code} left states {[row[1] for row in stored]}, expected all waiting"
        )
    else:
        fail_posts_showing(sim, BAD_DEAL, 400, code)
        result = flush(sim, recipient)
        assert (result.sent, result.waiting) == (11, 1), (
            f"code {code} was expected to split the batch, Flushed was {result}"
        )
        check_once(sim, [deal.thread_id for deal in deals if deal.thread_id != BAD_DEAL],
                   channel=CHANNEL)
        assert not delivered_messages(sim, BAD_DEAL, channel=CHANNEL), (
            f"code {code} sent the refused deal"
        )


def test_a_bad_deal_leaves_its_batch_when_every_answer_is_slow(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    deals = [make_deal(sim, 1400001 + index) for index in range(4)]
    offer(sim, recipient, deals)
    fail_posts_showing(sim, BAD_DEAL, 400, 240000)
    quick = sim.discord.dispatch

    async def slow(method: str, url: Any, body: Any) -> tuple[int, Any]:
        await asyncio.sleep(1.5)
        return await quick(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", slow)
    for _ in range(10):
        flush(sim, recipient)
    check_once(
        sim, [deal.thread_id for deal in deals if deal.thread_id != BAD_DEAL], channel=CHANNEL
    )
    assert not delivered_messages(sim, BAD_DEAL, channel=CHANNEL), "the refused deal was sent"


def log_lines(sim: Sim, mark: int) -> list[str]:
    return [
        record.getMessage()
        for record in sim.logs[mark:]
        if record.name == "PepperBot.Outbox"
    ]


def test_embed_text_has_every_part_and_no_empty_ones(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    embed_text = module(sim, "outbox").embed_text
    embed = discord.Embed(title="Tytuł", description="Opis", url="https://a.pl")
    embed.set_footer(text="Stopka").add_field(name="Nazwa", value="Wartość")
    text = embed_text(embed)
    for part in ("Tytuł", "Opis", "https://a.pl", "Stopka", "Nazwa", "Wartość"):
        assert part in text
    empty = discord.Embed(title="Tytuł", description="").set_footer(text="")
    assert embed_text(empty.add_field(name="", value="")).split() == ["Tytuł"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1400001", True), ("nr 1400001.", True), ("14000012", False), ("91400001", False)],
)
def test_a_deal_is_shown_by_its_whole_number(sim: Sim, text: str, expected: bool) -> None:
    sim.boot(f"{DAY} 10:00")
    assert module(sim, "outbox").shows(text, make_deal(sim, 1400001)) is expected


def test_states_reports_the_first_deal(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001)])

    async def run(bot: Any) -> Any:
        return await bot.outbox.states(recipient, [1400001])

    assert sim.call(run) == {1400001: "waiting"}


def render_of_length(length: int) -> Any:
    def render(deals: list[Any]) -> discord.Embed:
        embed = render_links(deals)
        while missing := length - len(embed):
            embed.add_field(name="x", value="y" * min(1000, missing - 1), inline=False)
        return embed

    return render


def raise_error(deals: list[Any]) -> discord.Embed:
    raise ValueError("render gave up")


@pytest.mark.parametrize(
    ("render", "problem"),
    [
        (render_of_length(6000), None),
        (render_of_length(6001), "embed too long: 6001 characters"),
        (raise_error, "render failed: ValueError: render gave up"),
        (lambda deals: 5, "unreadable embed: "),
        (lambda deals: discord.Embed(title="x"), "embed does not show deal(s) 1400001"),
    ],
    ids=["6000", "6001", "raises", "no embed", "deal missing"],
)
def test_the_reason_of_an_unusable_embed(sim: Sim, render: Any, problem: str | None) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    mark = len(sim.logs)
    result = flush(sim, recipient, render)
    if problem is None:
        assert (result.sent, result.reason) == (1, None)
        return
    assert result.sent == 0
    stored = rows(sim, "flights")[0][5]
    assert result.reason == stored
    if problem == "unreadable embed: ":
        assert stored.startswith(problem)
        assert stored.removeprefix(problem)
    else:
        assert stored == problem
    assert log_lines(sim, mark) == [f"flights: deal 1400001 not sent: {stored}"]


@pytest.mark.parametrize(
    ("status", "code"), [(403, 20009), (403, 200001), (403, 240000), (413, 0)]
)
def test_refused_content_is_split_off_and_named(sim: Sim, status: int, code: int) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001 + index) for index in range(3)])
    fail_posts_showing(sim, BAD_DEAL, status, code)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    reason = f"HTTP {status} ({code}): refused"
    assert (result.sent, result.waiting, result.reason) == (2, 1, reason)
    assert f"flights: deal {BAD_DEAL} refused: {reason}" in log_lines(sim, mark)


@pytest.mark.parametrize(
    ("kind", "uncertain"),
    [("ok", False), ("403", False), ("unknown channel", False), ("no channel", False),
     ("rate limit", False), ("network", True), ("500", True)],
)
def test_only_an_announcement_that_may_have_arrived_is_uncertain(
    sim: Sim, kind: str, uncertain: bool
) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", UNKNOWN_CHANNEL if kind == "unknown channel" else CHANNEL)
    if kind == "no channel":
        recipient = module(sim, "outbox").Recipient("flights")
    elif kind == "403":
        sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    elif kind == "500":
        sim.discord.fail("send", 500, channel=CHANNEL)
    elif kind in ("rate limit", "network"):
        break_send(sim, discord.RateLimited(1800) if kind == "rate limit" else OSError("down"))
    result = announce(sim, recipient)
    assert (result.uncertain, result.unknown_channel) == (uncertain, kind == "unknown channel")
    assert (result.reason is None) is (kind == "ok")
    if kind == "no channel":
        assert result.reason == "not a text channel"


@pytest.mark.parametrize("kind", ["ok", "nothing", "held", "no channel", "rate limit", "network"])
def test_only_an_unknown_channel_is_reported_as_one(sim: Sim, kind: str) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    expected: tuple[int, int, str | None] = (1, 0, None)
    if kind == "no channel":
        recipient, expected = module(sim, "outbox").Recipient("flights"), (0, 1, "not a text channel")
    if kind == "nothing":
        expected = (0, 0, None)
    else:
        offer(sim, recipient, [old_deal(sim, 1400001) if kind == "held" else make_deal(sim, 1400001)])
    limit = None
    if kind == "held":
        sim.run_for(hours=1)
        limit, expected = age_limit(sim, hold=True), (0, 1, "older deals wait for the group page")
    elif kind == "rate limit":
        limited = discord.RateLimited(1800)
        break_send(sim, limited)
        expected = (0, 1, f"RateLimited: {limited}")
    elif kind == "network":
        break_send(sim, OSError("down"))
        expected = (0, 1, "OSError: down")
    result = flush(sim, recipient, limit=limit)
    assert (result.sent, result.waiting, result.reason) == expected
    assert result.unknown_channel is False


@pytest.mark.parametrize("error", [discord.RateLimited(1800), OSError("down")])
def test_a_failed_lookup_is_not_an_unknown_channel(sim: Sim, error: Exception) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    sim.discord.fail("send", 503, channel=CHANNEL)
    flush(sim, recipient)

    def logs_from(*args: Any, **kwargs: Any) -> Any:
        raise error

    sim.monkeypatch.setattr(sim.bot.http, "logs_from", logs_from)
    result = flush(sim, recipient)
    assert (result.reason, result.unknown_channel) == (f"{type(error).__name__}: {error}", False)


def test_an_empty_history_of_a_person_is_a_readable_one(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001), make_deal(sim, 1400002)])
    sim.discord.fail("send", 503, user=USER)
    mark = len(sim.logs)
    reason = flush(sim, recipient).reason
    sim.discord.heal()
    flush(sim, recipient)
    [message] = sim.discord.sent(user=USER)
    assert log_lines(sim, mark) == [
        f"user:{USER}: outcome is unknown for deal(s) 1400001, 1400002: {reason}",
        f"user:{USER}: deal(s) 1400001, 1400002 not found in the history, sending again",
        f"Sent 2 deal(s) to user:{USER} in message {message.id}: [1400001, 1400002]",
    ]


def test_two_uncertain_batches_are_found_in_their_own_messages(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    deals = [make_deal(sim, 1400001), make_deal(sim, 1400002)]
    offer(sim, recipient, deals)

    async def post_each(bot: Any) -> None:
        for deal in deals:
            await bot.get_channel(CHANNEL).send(embed=render_links([deal]))

    sim.call(post_each)
    mark_sending(sim)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    ids = [message.id for message in sim.discord.sent(channel=CHANNEL)]
    assert (result.sent, len(ids)) == (2, 2), f"{result}, messages {ids}"
    assert [row[4] for row in rows(sim, "flights")] == ids
    assert log_lines(sim, mark) == [
        f"Deal(s) {deal.thread_id} of flights arrived in message {message_id}"
        for deal, message_id in zip(deals, ids, strict=True)
    ]


@pytest.mark.parametrize("broken", ["open", "history", "no channel"])
def test_old_deals_expire_while_the_person_cannot_be_reached(sim: Sim, broken: str) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    posted = datetime.datetime(2027, 1, 11, 9, 30, tzinfo=datetime.timezone.utc)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001, posted_at=posted)])
    sim.discord.fail("send", 503, user=USER)
    reason = flush(sim, recipient).reason
    offer(sim, recipient, [make_deal(sim, 1400002, posted_at=posted)])
    sim.discord.heal()
    sim.run_for(hours=1)

    async def create_dm(user: Any) -> Any:
        if broken == "open":
            raise OSError("down")
        return None

    if broken == "history":
        sim.discord.fail("history", 503)
    else:
        sim.monkeypatch.setattr(sim.bot, "create_dm", create_dm)
    mark = len(sim.logs)
    result = flush(sim, recipient)
    why = {"open": "OSError: down", "history": reason, "no channel": "not a text channel"}[broken]
    assert (result.sent, result.reason, result.unknown_channel) == (0, why, False)
    start = f"expired for user:{USER}: not delivered within 24 hours of posting,"
    assert log_lines(sim, mark) == [
        f"deal 1400002 {start} never tried",
        f"deal 1400001 {start} {reason}, it is unknown whether the message arrived",
    ]
    assert [row[1] for row in rows(sim, f"user:{USER}")] == ["expired", "expired"]


def test_the_log_names_what_waits_and_what_is_dropped(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001), make_deal(sim, 1400002)])
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=USER)
    mark = len(sim.logs)
    flush(sim, recipient)
    flush(sim, recipient, wanted=lambda deal: deal.thread_id != 1400001)
    dismiss(sim, recipient, [make_deal(sim, 1400002)])
    reason = rows(sim, f"user:{USER}")[0][5]
    assert log_lines(sim, mark) == [
        f"user:{USER}: 2 deal(s) waiting: {CLOSED_DM_REASON}",
        f"deal 1400001 dropped for user:{USER}: nobody asks for it any more",
        f"deal 1400002 dropped for user:{USER}: {reason}",
    ]


def uncertain_send(sim: Sim, recipient: Any, deals: list[Any]) -> Any:
    """Discord takes the message, the bot does not learn it."""
    offer(sim, recipient, deals)
    broken = answer_503(sim)
    flush(sim, recipient)
    broken[0] = False
    [message] = sim.discord.sent(channel=CHANNEL)
    return message


@pytest.mark.parametrize("other", ["somebody", "reply", "webhook", "pin notice"])
def test_the_own_message_is_found_behind_another(sim: Sim, other: str) -> None:
    sim.boot(f"{DAY} 10:00")
    before = sim.discord.gateway_message_payload(USER, "hej", admin=False, channel_id=CHANNEL)
    if other != "somebody":
        assert sim.bot.user is not None
        before["author"] = {**before["author"], "id": str(sim.bot.user.id), "bot": True}
        source = {"message_id": before["id"], "channel_id": str(CHANNEL)}
        extra: dict[str, dict[str, Any]] = {
            "reply": {"message_reference": source},
            "webhook": {"webhook_id": "77"},
            "pin notice": {"type": 6},
        }
        before |= extra[other]
    recipient = digest(sim, "flights", CHANNEL)
    message = uncertain_send(sim, recipient, [make_deal(sim, 1400001)])
    # past the time in which Discord itself drops a repeated nonce
    sim.run_for(minutes=10)
    result = flush(sim, recipient)
    assert (result.sent, rows(sim, "flights")[0][4]) == (1, message.id)
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, "the deal was sent twice"


def test_the_own_message_is_found_before_many_others(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    message = uncertain_send(sim, recipient, [make_deal(sim, 1400001)])
    sim.run_for(minutes=1)
    for _ in range(600):
        sim.discord.gateway_message_payload(USER, "hej", admin=False, channel_id=CHANNEL)
    sim.run_for(minutes=10)
    result = flush(sim, recipient)
    assert (result.sent, rows(sim, "flights")[0][4]) == (1, message.id)
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, "the deal was sent twice"


@pytest.mark.parametrize("status", [403, 404])
def test_a_closed_history_keeps_the_time_of_the_first_attempt(sim: Sim, status: int) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    uncertain_send(sim, recipient, [make_deal(sim, 1400001)])
    first = rows(sim, "flights")[0][3]
    sim.discord.fail("history", status, 0, "refused")
    sim.run_for(minutes=1)
    mark = len(sim.logs)
    assert flush(sim, recipient).sent == 1
    assert rows(sim, "flights")[0][3] == first, "the first attempt was forgotten"
    assert log_lines(sim, mark)[0] == (
        f"History of flights cannot be read: HTTP {status} (0): refused; "
        "deal(s) 1400001 are sent again and may be shown twice"
    )


def test_a_batch_missing_from_the_history_does_not_hide_the_next(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    deals = [make_deal(sim, 1400001), make_deal(sim, 1400002)]
    offer(sim, recipient, deals)

    async def post_first(bot: Any) -> None:
        await bot.get_channel(CHANNEL).send(embed=render_links(deals[1:]))

    sim.call(post_first)
    mark_sending(sim)
    assert flush(sim, recipient).sent == 2
    check_once(sim, [1400001, 1400002], channel=CHANNEL)


def test_an_interrupted_send_that_expires_says_so(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    stop_alert_checks(sim)
    posted = datetime.datetime(2027, 1, 11, 8, 30, tzinfo=datetime.timezone.utc)
    recipient = person(sim, USER)
    offer(sim, recipient, [make_deal(sim, 1400001, posted_at=posted)])

    mark_sending(sim)
    sim.discord.fail("history", 503)
    mark = len(sim.logs)
    flush(sim, recipient)
    assert log_lines(sim, mark) == [
        f"deal 1400001 expired for user:{USER}: not delivered within 24 hours of posting, "
        "interrupted, it is unknown whether the message arrived"
    ]


def test_a_sent_deal_has_its_time_and_a_known_channel_is_not_fetched(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    calls: list[tuple[str, str]] = []
    record_bodies(sim, calls)
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])
    flush(sim, recipient)
    assert [method for method, _ in calls] == ["POST"], f"requests were {calls}"
    [(finished,)] = sim.sql("SELECT finished_at FROM deliveries")
    assert finished == pytest.approx(sim.now.timestamp(), abs=5)


def test_the_error_about_an_unreadable_deal_is_exact(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    offer(sim, recipient, [make_deal(sim, 1400001)])

    async def corrupt(bot: Any) -> None:
        async with bot.db.transaction() as conn:
            await conn.execute("UPDATE deliveries SET deal = '{'")

    sim.call(corrupt)
    mark = len(sim.logs)
    flush(sim, recipient)
    assert log_lines(sim, mark) == ["flights: deal 1400001 expired: unreadable stored deal"]


def test_a_readable_history_counts_when_the_own_member_is_unknown(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    recipient = digest(sim, "flights", CHANNEL)
    message = uncertain_send(sim, recipient, [make_deal(sim, 1400001)])
    sim.monkeypatch.setattr(discord.Guild, "me", property(lambda guild: None))
    sim.run_for(minutes=10)
    result = flush(sim, recipient)
    assert (result.sent, rows(sim, "flights")[0][4]) == (1, message.id)
    assert len(sim.discord.sent(channel=CHANNEL)) == 1, "the deal was sent twice"
