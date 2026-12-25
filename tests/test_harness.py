from __future__ import annotations

import asyncio
import datetime
import time
from typing import Any, cast
from xml.etree import ElementTree

import aiohttp
import discord
import pytest
from support.clock import local
from support.pepper import Deal, group_page
from support.sim import Sim, require


def test_real_library_errors(sim: Sim) -> None:
    sim.boot()

    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=3)

    async def closed_dm(bot: discord.Client) -> object:
        user = bot.get_user(3) or await bot.fetch_user(3)
        return await user.send("hello")

    with pytest.raises(discord.Forbidden) as forbidden:
        sim.call(closed_dm)
    assert forbidden.value.status == 403
    assert forbidden.value.code == 50007

    sim.discord.heal()
    with pytest.raises(discord.NotFound):
        sim.call(lambda bot: bot.fetch_channel(999))

    sim.discord.fail("send", 503)

    async def webhook_send(bot: discord.Client) -> None:
        hook = discord.Webhook.from_state(
            {"id": 900, "type": 3, "token": "fault-token", "channel_id": 1001},
            bot._connection,
        )
        await hook.send("hello")

    virtual_before = sim.now
    real_before = time.perf_counter()
    with pytest.raises(discord.DiscordServerError):
        sim.call(webhook_send)
    real_elapsed = time.perf_counter() - real_before
    virtual_elapsed = (sim.now - virtual_before).total_seconds()
    assert virtual_elapsed >= 16
    assert real_elapsed < 1.0
    sim.discord.heal()


def test_embed_limits(sim: Sim) -> None:
    sim.boot()

    def send(embed: discord.Embed) -> None:
        sim.call(lambda bot: bot.get_channel(1001).send(embed=embed))

    send(discord.Embed(title="x" * 256))
    with pytest.raises(discord.HTTPException) as title_error:
        send(discord.Embed(title="x" * 257))
    assert title_error.value.status == 400
    assert title_error.value.code == 50035

    send(discord.Embed(title="ok").add_field(name="n", value="v" * 1024))
    with pytest.raises(discord.HTTPException) as value_error:
        send(discord.Embed(title="ok").add_field(name="n", value="v" * 1025))
    assert value_error.value.status == 400
    assert value_error.value.code == 50035

    def total_embed(last_value: int) -> discord.Embed:
        embed = discord.Embed()
        for _ in range(5):
            embed.add_field(name="f", value="v" * 1024, inline=False)
        embed.add_field(name="f", value="v" * last_value, inline=False)
        return embed

    sim.call(lambda bot: bot.get_channel(1001).send(embed=total_embed(874)))
    with pytest.raises(discord.HTTPException) as total_error:
        sim.call(lambda bot: bot.get_channel(1001).send(embed=total_embed(875)))
    assert total_error.value.status == 400
    assert total_error.value.code == 50035
    assert sim.discord.refused[-1]["status"] == 400
    assert sim.discord.refused[-1]["code"] == 50035


def test_category_digest_and_sql_clock(sim: Sim) -> None:
    sim.boot()
    deal = Deal(id=1410864, title="Karta graficzna RTX 4070")
    sim.site.add(deal)
    sim.say(
        2,
        "p cat add:podzespoly-komputerowe daily 09:00 <#1001>",
        admin=True,
    )
    sim.run_until(local("2027-01-05 09:00:30"))

    digest = sim.discord.delivered(deal, channel=1001)
    assert len(digest) == 1

    async def sql_clock(bot: Any) -> tuple[str, str]:
        async with bot.db.conn.execute("SELECT DATE('now'), datetime('now', '-30 days')") as cursor:
            row = await cursor.fetchone()
        return row[0], row[1]

    date_text, minus_30 = sim.call(sql_clock)
    now_utc = sim.now.astimezone(datetime.timezone.utc)
    assert date_text == now_utc.strftime("%Y-%m-%d")
    assert minus_30 == (now_utc - datetime.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")


def test_naive_datetime_follows_dst(sim: Sim) -> None:
    sim.boot(when=local("2027-03-28 01:30"))
    assert sim.now.utcoffset() == datetime.timedelta(hours=1)
    sim.run_for(minutes=45)
    spring_naive = datetime.datetime.now()
    spring_aware = sim.now
    assert spring_naive.hour == 3
    assert spring_naive.minute == 15
    assert spring_aware.utcoffset() == datetime.timedelta(hours=2)
    assert spring_aware.fold == 0

    sim.boot(when=local("2027-10-31 02:45", fold=0))
    assert sim.now.utcoffset() == datetime.timedelta(hours=2)
    sim.run_for(minutes=30)
    autumn_naive = datetime.datetime.now()
    autumn_aware = sim.now
    assert autumn_naive.hour == 2
    assert autumn_naive.minute == 15
    assert autumn_aware.utcoffset() == datetime.timedelta(hours=1)
    assert autumn_aware.fold == 1


def test_send_retries_server_errors(sim: Sim) -> None:
    sim.boot()
    assert sim.bot.get_user(2) is None
    sim.discord.fail("send", 500)

    before = sim.now
    with pytest.raises(discord.DiscordServerError):
        sim.call(lambda bot: bot.get_channel(1001).send("hello"))
    assert (sim.now - before).total_seconds() > 20


def test_crash_after_accepted_send(sim: Sim) -> None:
    sim.boot()
    sim.discord.crash_on_send(accepted=True)
    after_send: list[bool] = []

    async def send_then_mark(bot: Any) -> None:
        await bot.get_channel(1001).send("crash")
        after_send.append(True)

    sim.call(send_then_mark)
    assert len(sim.discord.sent(channel=1001)) == 1
    assert after_send == []
    assert not sim.alive
    died_at = sim.now
    sim.run_for(hours=1)
    assert sim.now == died_at
    sim.boot()
    assert sim.alive


def test_crash_before_send_recorded(sim: Sim) -> None:
    sim.boot()
    sim.discord.crash_on_send(accepted=False)

    async def send(bot: Any) -> None:
        await bot.get_channel(1001).send("crash")

    sim.call(send)
    assert sim.discord.sent(channel=1001) == []
    assert not sim.alive


def test_death_does_not_run_bot_tasks(sim: Sim) -> None:
    sim.boot()
    ticks: list[int] = []

    async def tick() -> None:
        for _ in range(50):
            await asyncio.sleep(0)
            ticks.append(1)

    async def schedule(bot: discord.Client) -> None:
        asyncio.create_task(tick())

    sim.call(schedule)
    sim.discord.crash_on_send(accepted=True)

    async def send(bot: Any) -> None:
        await bot.get_channel(1001).send("crash")

    sim.call(send)
    assert not sim.alive
    after_crash = len(ticks)
    require(after_crash < 50, "the bot task finished before the crash")
    sim.boot()
    assert len(ticks) == after_crash


def test_kill_discards_open_transaction(sim: Sim) -> None:
    sim.boot()

    async def open_transaction(bot: Any) -> None:
        await bot.db.conn.execute("INSERT INTO sent_deals (deal_id) VALUES (?)", ("first",))
        await bot.db.conn.commit()
        await bot.db.conn.execute("INSERT INTO sent_deals (deal_id) VALUES (?)", ("second",))

    sim.call(open_transaction)
    sim.kill()
    assert not sim.alive
    sim.boot()
    rows = sim.sql("SELECT deal_id FROM sent_deals")
    assert [row[0] for row in rows] == ["first"]


def test_category_trigger_permissions(sim: Sim) -> None:
    sim.boot()
    sim.site.add(Deal(id=1410864, title="Karta graficzna RTX 4070"))
    sim.say(2, "p cat add:podzespoly-komputerowe daily 23:00 <#1001>", admin=True)

    assert sim.slash(3, "category trigger", slug="podzespoly-komputerowe")
    assert sim.discord.sent(channel=1001) == []
    assert sim.slash(2, "category trigger", slug="podzespoly-komputerowe", admin=True)
    assert len(sim.discord.sent(channel=1001)) == 1

    entry = next(command for command in sim.discord.commands if command["name"] == "category")
    entry["default_member_permissions"] = "8"
    assert not sim.slash(3, "category trigger", slug="podzespoly-komputerowe")
    assert sim.slash(2, "category trigger", slug="podzespoly-komputerowe", admin=True)


def test_fixture_page_and_deal_page(sim: Sim) -> None:
    sim.boot()
    from utils.scraper import PepperScraper

    scraper = PepperScraper(cast(aiohttp.ClientSession, None))
    fixture_deals = scraper._extract_deals(group_page())
    assert len(fixture_deals) == 4
    assert [deal["price"] for deal in fixture_deals[:2]] == [
        "119 zł",
        "465.99 zł",
    ]

    deal = Deal(id=1410864, title="Karta graficzna RTX 4070", temperature=321.5, price=99.99)
    built = scraper._extract_deals(sim.site._page_html([deal], 1))
    assert len(built) == 1
    assert built[0]["title"] == deal.title
    assert built[0]["link"] == deal.url
    assert built[0]["price"] == f"{deal.price} zł"
    assert built[0]["temperature"] == int(deal.temperature)


def fetch(sim: Sim, path: str, params: dict[str, str] | None = None) -> tuple[int, str]:
    async def request(bot: Any) -> tuple[int, str]:
        url = f"https://www.pepper.pl{path}"
        async with bot.session.get(url, params=params) as response:
            status: int = response.status
            text: str = await response.text()
            return status, text

    result: tuple[int, str] = sim.call(request)
    return result


def test_site_order_and_visibility(sim: Sim) -> None:
    sim.boot()
    from utils.scraper import PepperScraper

    scraper = PepperScraper(cast(aiohttp.ClientSession, None))
    group = [
        Deal(id=2000 + index, title=f"Okazja {index}", temperature=index) for index in range(1, 36)
    ]
    future = Deal(
        id=2500,
        title="Przyszla okazja",
        temperature=999,
        published="2027-01-05 09:30",
    )
    sim.site.add(*group, future)
    hottest_first = [deal.url for deal in reversed(group)]

    status, text = fetch(sim, "/grupa/podzespoly-komputerowe")
    assert status == 200
    first_page = scraper._extract_deals(text)
    assert [deal["link"] for deal in first_page] == hottest_first[:30]
    assert future.url not in hottest_first[:30]

    status, text = fetch(sim, "/grupa/podzespoly-komputerowe", {"page": "2"})
    assert status == 200
    second_page = scraper._extract_deals(text)
    assert [deal["link"] for deal in second_page] == hottest_first[30:]
    assert len(second_page) == 5

    status, _ = fetch(sim, "/grupa/nie-istnieje")
    assert status == 404

    oldest = Deal(
        id=3001,
        title="Procesor Ryzen 7",
        published="2027-01-05 08:00",
        groups=("gry",),
    )
    middle = Deal(
        id=3002,
        title="Procesor Intel i5",
        published="2027-01-05 08:15",
        groups=("gry",),
    )
    newest = Deal(
        id=3003,
        title="Procesor Ryzen 9",
        published="2027-01-05 08:30",
        groups=("gry",),
    )
    sim.site.add(oldest, middle, newest)

    status, text = fetch(sim, "/search", {"q": "procesor ryzen"})
    assert status == 200
    found = scraper._extract_deals(text)
    assert [deal["link"] for deal in found] == [newest.url, oldest.url]

    status, text = fetch(sim, "/rss/nowe")
    assert status == 200
    root = ElementTree.fromstring(text)  # noqa: S314
    items = root.findall("./channel/item")
    assert items[0].findtext("title") == newest.title
    assert items[0].findtext("guid") == newest.url

    sim.run_until("2027-01-05 09:31")
    status, text = fetch(sim, "/grupa/podzespoly-komputerowe")
    assert status == 200
    later = scraper._extract_deals(text)
    assert len(later) == 30
    assert later[0]["link"] == future.url


def test_group_page_visibility_during_repeated_hour(sim: Sim) -> None:
    sim.boot("2027-10-31 01:30")
    sim.run_until("2027-10-31 02:29", fold=1)
    from utils.scraper import PepperScraper

    deal = Deal(id=3000, title="Okazja w powtorzonej godzinie", published="2027-10-31 02:45")
    sim.site.add(deal)
    status, text = fetch(sim, "/grupa/podzespoly-komputerowe")
    assert status == 200
    found = PepperScraper(cast(aiohttp.ClientSession, None))._extract_deals(text)
    assert [entry["link"] for entry in found] == [deal.url]


def test_watch_delivers_once(sim: Sim) -> None:
    sim.boot()
    sim.say(3, "p watch:ryzen")
    deal = Deal(id=1410864, title="Procesor Ryzen 7", temperature=600)
    sim.site.add(deal)
    sim.run_for(hours=2)
    assert len(sim.discord.delivered(deal, user=3)) == 1


def test_unknown_host_is_recorded(sim: Sim) -> None:
    sim.boot()

    async def fetch_unknown(bot: Any) -> int:
        async with bot.session.get("https://example.com/") as response:
            status: int = response.status
            return status

    assert sim.call(fetch_unknown) == 404
    assert any("unknown host" in fault for fault in sim.faults)
    sim.faults.clear()


def test_site_fault_is_recorded(sim: Sim) -> None:
    sim.boot()
    sim.site.add(Deal(id=1410864, title="Karta graficzna RTX 4070"))

    def broken(thread: dict[str, Any]) -> dict[str, Any]:
        raise KeyError("broken")

    sim.site.thread_filters.append(broken)

    async def fetch_hot(bot: Any) -> int:
        async with bot.session.get("https://www.pepper.pl/") as response:
            status: int = response.status
            return status

    assert sim.call(fetch_hot) == 500
    assert any("KeyError" in fault for fault in sim.faults)
    sim.faults.clear()


def test_site_timeout_uses_smallest_limit(sim: Sim) -> None:
    sim.boot()
    sim.site.timeout("/")
    started = sim.now
    with pytest.raises(aiohttp.ServerTimeoutError):
        fetch(sim, "/")
    elapsed = (sim.now - started).total_seconds()
    assert 10 <= elapsed < 11

    started = sim.now

    async def request(bot: Any) -> int:
        timeout = aiohttp.ClientTimeout(total=2)
        async with bot.session.get("https://www.pepper.pl/", timeout=timeout) as response:
            status: int = response.status
            return status

    with pytest.raises(aiohttp.ServerTimeoutError):
        sim.call(request)
    elapsed = (sim.now - started).total_seconds()
    assert 2 <= elapsed < 3


def test_site_fault_exclude(sim: Sim) -> None:
    sim.boot()
    sim.site.fail(403, exclude="/search")
    assert fetch(sim, "/")[0] == 403
    assert fetch(sim, "/search", {"q": "ryzen"})[0] == 200

    sim.site.heal()
    sim.site.replace("<html><body>replaced</body></html>", exclude="/search")
    assert "replaced" in fetch(sim, "/")[1]
    assert "replaced" not in fetch(sim, "/search", {"q": "ryzen"})[1]

    sim.site.heal()
    sim.site.timeout("/", exclude="/search")
    assert fetch(sim, "/search", {"q": "ryzen"})[0] == 200
    started = sim.now
    with pytest.raises(aiohttp.ServerTimeoutError):
        fetch(sim, "/")
    assert (sim.now - started).total_seconds() >= 10


def test_database_call_in_flight_at_death(sim: Sim) -> None:
    from support import clock as clock_module

    sim.boot()
    original = clock_module._ORIG_EXECUTE

    async def crash_inside(conn: Any, *args: Any, **kwargs: Any) -> Any:
        sim.crash()
        return await original(conn, *args, **kwargs)

    sim.monkeypatch.setattr(clock_module, "_ORIG_EXECUTE", crash_inside)

    async def query(bot: Any) -> None:
        await bot.db.conn.execute("SELECT 1")

    sim.call(query)
    assert not sim.alive
    sim.monkeypatch.setattr(clock_module, "_ORIG_EXECUTE", original)
    sim.boot()
    sim.run_for(minutes=1)
    assert sim.alive


def test_message_ids_are_snowflakes_from_virtual_time(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    sim.run_for(seconds=1.5)

    async def send_two(bot: Any) -> None:
        channel = bot.get_channel(1001)
        await channel.send("one")
        await channel.send("two")

    sim.call(send_two)
    sent = sim.discord.sent(channel=1001)
    assert len(sent) == 2
    first, second = sent
    assert second.id > first.id
    for message in (first, second):
        at = message.at.astimezone(datetime.timezone.utc)
        expected = at.replace(microsecond=at.microsecond // 1000 * 1000)
        assert discord.utils.snowflake_time(message.id) == expected

    async def history_ids(bot: Any, after: datetime.datetime) -> list[int]:
        channel = bot.get_channel(1001)
        return [message.id async for message in channel.history(after=after, limit=10)]

    before = first.at - datetime.timedelta(seconds=1)
    later = second.at + datetime.timedelta(seconds=1)
    found = sim.call(lambda bot: history_ids(bot, before))
    assert first.id in found
    assert second.id in found
    missed = sim.call(lambda bot: history_ids(bot, later))
    assert first.id not in missed
    assert second.id not in missed

    sim.kill()
    sim.boot()
    third: discord.Message = sim.call(lambda bot: bot.get_channel(1001).send("three"))
    assert third.id > second.id


def test_send_nonce_deduplicates_across_restart(sim: Sim) -> None:
    sim.boot()

    def send(nonce: str) -> discord.Message:
        result: discord.Message = sim.call(lambda bot: bot.get_channel(1001).send("x", nonce=nonce))
        return result

    first = send("abc")
    sim.kill()
    sim.boot()
    second = send("abc")
    third = send("def")
    sent = sim.discord.sent(channel=1001)
    assert len(sent) == 2
    assert first.id == second.id
    assert third.id != first.id
