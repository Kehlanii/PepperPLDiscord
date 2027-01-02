from __future__ import annotations

import asyncio
import datetime
import io
import json
import time
from pathlib import Path
from typing import Any, cast
from xml.etree import ElementTree

import aiohttp
import discord
import pytest
from selectolax.parser import HTMLParser
from support.clock import local
from support.discord_api import OWNER_USER_ID
from support.pepper import Deal, group_page
from support.sim import Sim, require

FEED_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "feed.xml"
PEPPER_NS = "{http://www.pepper.com/rss}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"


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
        await bot.db.conn.execute("CREATE TABLE harness_rows (name TEXT)")
        await bot.db.conn.commit()
        await bot.db.conn.execute("INSERT INTO harness_rows (name) VALUES (?)", ("first",))
        await bot.db.conn.commit()
        await bot.db.conn.execute("INSERT INTO harness_rows (name) VALUES (?)", ("second",))

    sim.call(open_transaction)
    sim.kill()
    assert not sim.alive
    sim.boot()
    rows = sim.sql("SELECT name FROM harness_rows")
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


def page_deals(text: str) -> list[dict[str, Any]]:
    deals: list[dict[str, Any]] = []
    for element in HTMLParser(text).css("[data-vue3]"):
        raw = element.attributes.get("data-vue3") or ""
        if "ThreadMainListItemNormalizer" not in raw:
            continue
        vue = json.loads(raw)
        if vue.get("name") != "ThreadMainListItemNormalizer":
            continue
        deals.append(vue["props"]["thread"])
    return deals


def test_fixture_page_and_deal_page(sim: Sim) -> None:
    sim.boot()
    fixture_deals = page_deals(group_page())
    assert len(fixture_deals) == 4
    assert [deal["price"] for deal in fixture_deals] == [119, 465.99, None, 0]

    deal = Deal(id=1410864, title="Karta graficzna RTX 4070", temperature=321.5, price=99.99)
    built = page_deals(sim.site._page_html([deal], 1))
    assert len(built) == 1
    assert built[0]["title"] == deal.title
    assert built[0]["titleSlug"] == deal.slug_value
    assert built[0]["price"] == deal.price
    assert built[0]["temperature"] == deal.temperature


def fetch_with_headers(
    sim: Sim,
    path: str,
    params: dict[str, str] | None = None,
    **kwargs: Any,
) -> tuple[int, str, dict[str, str]]:
    async def request(bot: Any) -> tuple[int, str, dict[str, str]]:
        url = f"https://www.pepper.pl{path}"
        async with bot.session.get(url, params=params, **kwargs) as response:
            status: int = response.status
            text: str = await response.text()
            headers = {key.lower(): value for key, value in response.headers.items()}
            return status, text, headers

    result: tuple[int, str, dict[str, str]] = sim.call(request)
    return result


def fetch(sim: Sim, path: str, params: dict[str, str] | None = None) -> tuple[int, str]:
    status, text, _ = fetch_with_headers(sim, path, params)
    return status, text


def parse_feed(text: str) -> ElementTree.Element:
    return ElementTree.fromstring(text)  # noqa: S314


def feed_namespaces(text: str) -> list[tuple[str, str]]:
    namespaces: list[tuple[str, str]] = []
    for event, value in ElementTree.iterparse(  # noqa: S314
        io.StringIO(text), events=("start-ns",)
    ):
        if event == "start-ns":
            prefix, uri = cast(tuple[str, str], value)
            namespaces.append((prefix, uri))
    return namespaces


def feed_channel_children(
    root: ElementTree.Element,
) -> list[tuple[str, str | None, tuple[tuple[str, str], ...]]]:
    channel = root.find("channel")
    assert channel is not None
    return [
        (child.tag, child.text, tuple(child.attrib.items()))
        for child in channel
        if child.tag != "item"
    ]


def item_by_guid(root: ElementTree.Element, guid: str) -> ElementTree.Element:
    for item in root.findall("./channel/item"):
        if item.findtext("guid") == guid:
            return item
    pytest.fail(f"missing feed item for {guid}")


def media_without_url(element: ElementTree.Element) -> dict[str, str]:
    return {key: value for key, value in element.attrib.items() if key != "url"}


def description_head(description: str, image_url: str) -> str:
    replaced = description.replace(image_url, "IMAGE")
    end = replaced.index("<br />", replaced.index("<img")) + len("<br />")
    return replaced[:end]


def own_feed_titles(text: str) -> list[str]:
    titles = [item.findtext("title") or "" for item in parse_feed(text).findall("./channel/item")]
    return [title for title in titles if not title.startswith("Kubek numer")]


def feed_guids(text: str) -> list[str]:
    return [item.findtext("guid") or "" for item in parse_feed(text).findall("./channel/item")]


def test_site_order_and_visibility(sim: Sim) -> None:
    sim.boot()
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
    hottest_first = [str(deal.id) for deal in reversed(group)]

    status, text = fetch(sim, "/")
    assert status == 200
    first_page = page_deals(text)
    assert [deal["threadId"] for deal in first_page] == hottest_first[:30]
    assert str(future.id) not in hottest_first[:30]

    status, text = fetch(sim, "/", {"page": "2"})
    assert status == 200
    second_page = page_deals(text)
    assert [deal["threadId"] for deal in second_page] == hottest_first[30:]
    assert len(second_page) == 5

    status, text = fetch(sim, "/rss/grupa/podzespoly-komputerowe")
    assert status == 200
    newest_first = [deal.url for deal in reversed(group)]
    assert feed_guids(text) == newest_first[:30]

    status, _ = fetch(sim, "/rss/grupa/nie-istnieje")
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
    found = page_deals(text)
    assert [deal["threadId"] for deal in found] == [str(newest.id), str(oldest.id)]

    before_rss = len(sim.site.requests)
    status, text = fetch(sim, "/rss/nowe")
    assert status == 200
    recent = sim.site.requests[before_rss:]
    assert [(request.path_qs, request.status) for request in recent] == [
        ("/rss/nowe", 301),
        ("/rss/wszystkie", 200),
    ]
    root = ElementTree.fromstring(text)  # noqa: S314
    items = root.findall("./channel/item")
    assert items[0].findtext("title") == newest.title
    assert items[0].findtext("guid") == newest.url

    sim.run_until("2027-01-05 09:31")
    status, text = fetch(sim, "/rss/grupa/podzespoly-komputerowe")
    assert status == 200
    later = feed_guids(text)
    assert len(later) == 30
    assert later[0] == future.url


def test_group_feed_visibility_during_repeated_hour(sim: Sim) -> None:
    sim.boot("2027-10-31 01:30")
    sim.run_until("2027-10-31 02:29", fold=1)

    deal = Deal(id=3000, title="Okazja w powtorzonej godzinie", published="2027-10-31 02:45")
    sim.site.add(deal)
    status, text = fetch(sim, "/rss/grupa/podzespoly-komputerowe")
    assert status == 200
    assert feed_guids(text) == [deal.url]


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

    with pytest.raises(asyncio.TimeoutError) as error:
        sim.call(request)
    assert not isinstance(error.value, aiohttp.ServerTimeoutError)
    elapsed = (sim.now - started).total_seconds()
    assert 2 <= elapsed < 3

    async def start_no_limit(bot: Any) -> asyncio.Task[int]:
        async def no_limit() -> int:
            async with bot.session.get("https://www.pepper.pl/", timeout=None) as response:
                status: int = response.status
                return status

        return asyncio.create_task(no_limit())

    hanging = sim.call(start_no_limit)
    sim.run_for(hours=2)
    assert not hanging.done()
    sim.site.heal()
    sim.run_for(minutes=2)
    assert hanging.done()
    with pytest.raises(aiohttp.ServerDisconnectedError):
        hanging.result()

    sim.site.timeout("/")

    async def start_zero_total(bot: Any) -> asyncio.Task[int]:
        async def zero_total() -> int:
            timeout = aiohttp.ClientTimeout(total=0)
            async with bot.session.get("https://www.pepper.pl/", timeout=timeout) as response:
                status: int = response.status
                return status

        return asyncio.create_task(zero_total())

    hanging = sim.call(start_zero_total)
    sim.run_for(minutes=30)
    assert not hanging.done()
    sim.site.heal()
    sim.run_for(minutes=2)
    assert hanging.done()
    with pytest.raises(aiohttp.ServerDisconnectedError):
        hanging.result()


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


def test_feed_matches_saved_fixture(sim: Sim) -> None:
    sim.boot("2026-12-25 21:00")
    priced = Deal(
        id=1421735,
        title="Baseus Adaman Metal 20000mAh (PD 65W, QC 3.0)",
        slug="baseus-adaman-metal-20000mah-pd-65w-qc-30",
        category="Elektronika",
        published="2026-12-25 14:40:24",
        price=113,
        merchant="x-kom",
    )
    unpriced = Deal(
        id=1421734,
        title="Apka T-mobile: Kod zniżkowy 20 zł na Wolt za 150 serc (MWZ 80 zł)",
        slug="apka-t-mobile-kod-znizkowy-20-zl-na-wolt-za-150-serc-mwz-80-zl",
        category="Internet i usługi telekomunikacyjne",
        published="2026-12-25 14:39:54",
        price=None,
        merchant="T-Mobile",
    )
    television = Deal(
        id=1421721,
        title='Telewizor TCL 55A400 55" QLED 4K 144Hz',
        slug="tcl-mini-led-a400u",
        category="Elektronika",
        published="2026-12-25 14:03:59",
        price=2299,
        merchant="RTV Euro AGD",
    )
    voucher = Deal(
        id=1421831,
        title="-40% Wszystkie akcesoria komputerowe hp i Hyperx",
        slug="40-wszystkie-akcesoria-komputerowe-hp-i-hyperx",
        category="Elektronika",
        published="2026-12-25 20:20:54",
        price=None,
        merchant=None,
        voucher=True,
        discount="40%",
    )
    sim.site.add(priced, unpriced, television, voucher)
    status, text, headers = fetch_with_headers(sim, "/rss/wszystkie")
    assert status == 200
    assert headers.get("content-type") == "text/xml; charset=utf-8"

    fixture_text = FEED_FIXTURE.read_text("utf-8")
    fixture_root = parse_feed(fixture_text)
    fake_root = parse_feed(text)

    assert fake_root.tag == fixture_root.tag
    assert fake_root.attrib == fixture_root.attrib
    assert feed_namespaces(text) == feed_namespaces(fixture_text)
    assert feed_channel_children(fake_root) == feed_channel_children(fixture_root)
    assert text.split("<item", 1)[0] == fixture_text.split("<item", 1)[0]

    fixture_items = fixture_root.findall("./channel/item")
    require(len(fixture_items) == 7, "fixture feed should have seven items")
    pairs = [
        (priced, fixture_items[0]),
        (unpriced, fixture_items[1]),
        (television, fixture_items[4]),
        (voucher, fixture_items[6]),
    ]
    for deal, fixture_item in pairs:
        actual = item_by_guid(fake_root, deal.url)
        assert [child.tag for child in actual] == [child.tag for child in fixture_item]
        assert actual.findtext("category") == fixture_item.findtext("category")
        assert actual.findtext("title") == fixture_item.findtext("title")
        assert actual.findtext("link") == fixture_item.findtext("link")
        assert actual.findtext("guid") == fixture_item.findtext("guid")
        assert actual.findtext("pubDate") == fixture_item.findtext("pubDate")
        actual_merchant = actual.find(f"{PEPPER_NS}merchant")
        fixture_merchant = fixture_item.find(f"{PEPPER_NS}merchant")
        assert actual_merchant is not None
        assert fixture_merchant is not None
        assert dict(actual_merchant.attrib) == dict(fixture_merchant.attrib)
        for tag in ("content", "thumbnail"):
            actual_media = actual.find(f"{MEDIA_NS}{tag}")
            fixture_media = fixture_item.find(f"{MEDIA_NS}{tag}")
            assert actual_media is not None
            assert fixture_media is not None
            if deal.voucher:
                assert dict(actual_media.attrib) == dict(fixture_media.attrib)
            else:
                assert media_without_url(actual_media) == media_without_url(fixture_media)
        actual_content = actual.find(f"{MEDIA_NS}content")
        fixture_content = fixture_item.find(f"{MEDIA_NS}content")
        assert actual_content is not None
        assert fixture_content is not None
        actual_description = actual.findtext("description") or ""
        fixture_description = fixture_item.findtext("description") or ""
        assert description_head(actual_description, str(actual_content.attrib["url"])) == (
            description_head(fixture_description, str(fixture_content.attrib["url"]))
        )

    sim.site.replace(
        '<rss version="2.0"></rss>', "/rss/wszystkie", content_type="text/xml; charset=utf-8"
    )
    status, replaced, headers = fetch_with_headers(sim, "/rss/wszystkie")
    assert status == 200
    assert headers.get("content-type") == "text/xml; charset=utf-8"
    assert replaced == '<rss version="2.0"></rss>'
    sim.site.heal()

    bare = Deal(id=7901, title="Bez sklepu i ceny", merchant=None, price=None)
    priced_only = Deal(id=7902, title="Bez sklepu z cena", merchant=None, price=50)
    sim.site.add(bare, priced_only)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    root = parse_feed(text)
    assert item_by_guid(root, bare.url).find(f"{PEPPER_NS}merchant") is None
    only_price = item_by_guid(root, priced_only.url).find(f"{PEPPER_NS}merchant")
    assert only_price is not None
    assert dict(only_price.attrib) == {"price": "50zł"}


def test_voucher_toggle_keeps_id_and_moves_to_kupony(sim: Sim) -> None:
    sim.boot()
    deal = Deal(id=7903, title="Kupon testowy", slug="kupon-testowy")
    sim.site.add(deal)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    before = item_by_guid(parse_feed(text), deal.url).findtext("guid")
    assert before == "https://www.pepper.pl/promocje/kupon-testowy-7903"

    deal.voucher = True
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    after = item_by_guid(parse_feed(text), deal.url).findtext("guid")
    assert after == "https://www.pepper.pl/kupony/kupon-testowy-7903"


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        (113, "113zł"),
        (19.98, "19,98zł"),
        (2299, "2 299zł"),
        (1137.88, "1 137,88zł"),
        (0, None),
        (None, None),
    ],
)
def test_feed_price_format(sim: Sim, price: float | int | None, expected: str | None) -> None:
    sim.boot()
    deal = Deal(id=7201, title="Cena testowa", price=price)
    sim.site.add(deal)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    item = item_by_guid(parse_feed(text), deal.url)
    merchant = item.find(f"{PEPPER_NS}merchant")
    assert merchant is not None
    assert merchant.get("price") == expected
    description = item.findtext("description") or ""
    if expected is None:
        assert description.startswith("<strong>x-kom</strong>")
    else:
        assert f"<strong>{expected} - x-kom</strong>" in description


def test_feed_from_delays_only_the_feed(sim: Sim) -> None:
    sim.boot()

    older = Deal(
        id=7301,
        title="Okazja z opoznionym feedem",
        published="2027-01-05 08:00",
        feed_from="2027-01-05 09:00",
    )
    newer = Deal(id=7302, title="Nowsza okazja", published="2027-01-05 08:30")
    sim.site.add(older, newer)

    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    assert own_feed_titles(text) == [newer.title]
    status, group_text = fetch(sim, "/rss/grupa/podzespoly-komputerowe")
    assert status == 200
    assert set(feed_guids(group_text)) == {older.url, newer.url}

    sim.run_until("2027-01-05 09:01")
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    assert own_feed_titles(text) == [newer.title, older.title]
    status, group_text = fetch(sim, "/rss/grupa/podzespoly-komputerowe")
    assert status == 200
    assert set(feed_guids(group_text)) == {older.url, newer.url}


def test_feed_lists_newest_thirty_by_posting_time(sim: Sim) -> None:
    sim.boot()
    deals = [
        Deal(id=7400 + index, title=f"Okazja {index}", published=f"2027-01-05 08:{index:02d}")
        for index in range(35)
    ]
    sim.site.add(*deals)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    titles = [item.findtext("title") for item in parse_feed(text).findall("./channel/item")]
    assert titles == [f"Okazja {index}" for index in range(34, 4, -1)]


def test_feed_filters_and_patch_remove_fields(sim: Sim) -> None:
    sim.boot()
    first = Deal(id=7501, title="Pierwsza okazja")
    second = Deal(id=7502, title="Druga okazja")
    sim.site.add(first, second)

    def drop_category_for_first(item: dict[str, Any]) -> dict[str, Any]:
        if item["guid"] == first.url:
            return {key: value for key, value in item.items() if key != "category"}
        return item

    def drop_title_for_all(item: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in item.items() if key != "title"}

    first.feed_patch["description"] = None
    sim.site.feed_filters.extend([drop_category_for_first, drop_title_for_all])

    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    root = parse_feed(text)
    first_item = item_by_guid(root, first.url)
    second_item = item_by_guid(root, second.url)
    assert first_item.find("title") is None
    assert second_item.find("title") is None
    assert first_item.find("category") is None
    assert second_item.find("category") is not None
    assert first_item.find("description") is None
    assert second_item.find("description") is not None


def test_thread_filters_and_patch_do_not_change_feed(sim: Sim) -> None:
    sim.boot()
    deal = Deal(id=7551, title="Oryginalna okazja", price=99.99)
    deal.patch = {"title": "Patchowana okazja", "price": 1}
    sim.site.add(deal)

    def rename(thread: dict[str, Any]) -> dict[str, Any]:
        updated = dict(thread)
        updated["title"] = "Filtrowana okazja"
        updated["merchant"] = {"merchantName": "Inny sklep"}
        return updated

    sim.site.thread_filters.append(rename)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    item = item_by_guid(parse_feed(text), deal.url)
    assert item.findtext("title") == deal.title
    merchant = item.find(f"{PEPPER_NS}merchant")
    assert merchant is not None
    assert merchant.get("name") == deal.merchant
    assert merchant.get("price") == "99,99zł"


def test_sources_fail_independently(sim: Sim) -> None:
    sim.boot()
    sim.site.add(Deal(id=7601, title="Okazja testowa"))

    sim.site.fail(403, exclude="/rss")
    assert fetch(sim, "/")[0] == 403
    assert fetch(sim, "/search", {"q": "okazja"})[0] == 403
    assert fetch(sim, "/rss/wszystkie")[0] == 200
    assert fetch(sim, "/rss/grupa/podzespoly-komputerowe")[0] == 200

    sim.site.heal()
    sim.site.fail(403, "/rss")
    assert fetch(sim, "/rss/nowe")[0] == 403
    assert fetch(sim, "/rss/wszystkie")[0] == 403
    assert fetch(sim, "/rss/grupa/podzespoly-komputerowe")[0] == 403
    assert fetch(sim, "/")[0] == 200

    sim.site.heal()
    sim.site.fail(403, "/rss/wszystkie")
    assert fetch(sim, "/rss/wszystkie")[0] == 403
    assert fetch(sim, "/rss/grupa/podzespoly-komputerowe")[0] == 200

    sim.site.heal()
    sim.site.fail(403, "/rss/grupa")
    assert fetch(sim, "/rss/grupa/podzespoly-komputerowe")[0] == 403
    assert fetch(sim, "/rss/wszystkie")[0] == 200


def test_retry_after_header(sim: Sim) -> None:
    sim.boot()
    sim.site.fail(429, retry_after=30)
    status, _, headers = fetch_with_headers(sim, "/")
    assert status == 429
    assert headers.get("retry-after") == "30"

    sim.site.heal()
    sim.site.fail(429)
    status, _, headers = fetch_with_headers(sim, "/")
    assert status == 429
    assert "retry-after" not in headers


def test_rss_redirect(sim: Sim) -> None:
    sim.boot()
    deal = Deal(id=7701, title="Okazja")
    sim.site.add(deal)
    before = len(sim.site.requests)

    status, text, headers = fetch_with_headers(sim, "/rss/nowe", allow_redirects=False)
    assert status == 301
    assert headers.get("location") == "https://www.pepper.pl/rss/wszystkie"
    assert headers.get("content-type") == "text/html; charset=utf-8"
    assert "https://www.pepper.pl/rss/wszystkie" in text

    async def fetch_history(bot: Any) -> tuple[int, list[int], str]:
        async with bot.session.get("https://www.pepper.pl/rss/nowe") as response:
            status: int = response.status
            history = [entry.status for entry in response.history]
            body: str = await response.text()
            return status, history, body

    status, history, body = sim.call(fetch_history)
    assert status == 200
    assert history == [301]
    assert deal.title in body
    assert [(request.path_qs, request.status) for request in sim.site.requests[before:]] == [
        ("/rss/nowe", 301),
        ("/rss/nowe", 301),
        ("/rss/wszystkie", 200),
    ]


def test_feed_main_categories(sim: Sim) -> None:
    sim.boot()
    deals = [
        Deal(id=7801, title="Karta graficzna", groups=("podzespoly-komputerowe",)),
        Deal(id=7802, title="Sluchawki", groups=("elektronika",)),
        Deal(id=7803, title="Lot do Rzymu", groups=("bilety-lotnicze",)),
        Deal(id=7804, title="Gra planszowa", groups=("gry",)),
        Deal(id=7805, title="Meble", groups=("dom-i-ogrod",)),
        Deal(
            id=7806,
            title="Okazja z wlasna kategoria",
            groups=("podzespoly-komputerowe",),
            category="Kategoria reczna",
        ),
    ]
    sim.site.add(*deals)
    status, text = fetch(sim, "/rss/wszystkie")
    assert status == 200
    root = parse_feed(text)
    expected = {
        deals[0].url: "Elektronika",
        deals[1].url: "Elektronika",
        deals[2].url: "Podróże",
        deals[3].url: "Gaming",
        deals[4].url: "Dom i mieszkanie",
        deals[5].url: "Kategoria reczna",
    }
    for guid, category in expected.items():
        assert item_by_guid(root, guid).findtext("category") == category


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


def test_nonce_length_is_limited_to_25(sim: Sim) -> None:
    sim.boot()

    async def send(bot: Any, nonce: str) -> None:
        await bot.get_channel(1001).send("x", nonce=nonce)

    sim.call(lambda bot: send(bot, "a" * 25))
    assert len(sim.discord.sent(channel=1001)) == 1
    with pytest.raises(discord.HTTPException) as refused:
        sim.call(lambda bot: send(bot, "a" * 26))
    assert refused.value.status == 400
    assert refused.value.code == 50035
    assert "nonce" in refused.value.text
    assert len(sim.discord.sent(channel=1001)) == 1


def test_nonce_window_expires(sim: Sim) -> None:
    sim.boot()

    def send_same() -> discord.Message:
        async def send(bot: Any) -> discord.Message:
            message: discord.Message = await bot.get_channel(1001).send("x", nonce="same")
            return message

        result: discord.Message = sim.call(send)
        return result

    first = send_same()
    assert send_same().id == first.id
    assert len(sim.discord.sent(channel=1001)) == 1
    sim.run_for(minutes=6)
    assert send_same().id != first.id
    assert len(sim.discord.sent(channel=1001)) == 2


def test_nonce_is_scoped_to_author_not_channel(sim: Sim) -> None:
    sim.boot()

    def send(channel_id: int) -> discord.Message:
        async def send_message(bot: Any) -> discord.Message:
            message: discord.Message = await bot.get_channel(channel_id).send("x", nonce="shared")
            return message

        result: discord.Message = sim.call(send_message)
        return result

    first = send(1001)
    second = send(1002)
    assert second.id == first.id
    assert len(sim.discord.sent(channel=1001)) == 1
    assert sim.discord.sent(channel=1002) == []


def test_history_after_returns_oldest_messages(sim: Sim) -> None:
    sim.boot()
    before = sim.now - datetime.timedelta(seconds=1)

    async def exercise(bot: Any) -> tuple[list[str], list[str], list[str], list[str]]:
        channel = bot.get_channel(1001)
        dm = await (await bot.fetch_user(3)).create_dm()
        for index in range(5):
            await channel.send(f"g{index}")
            await dm.send(f"d{index}")
        guild_oldest = [message.content async for message in channel.history(after=before, limit=2)]
        guild_newest = [message.content async for message in channel.history(limit=2)]
        dm_oldest = [message.content async for message in dm.history(after=before, limit=2)]
        dm_newest = [message.content async for message in dm.history(limit=2)]
        return guild_oldest, guild_newest, dm_oldest, dm_newest

    guild_oldest, guild_newest, dm_oldest, dm_newest = sim.call(exercise)
    assert guild_oldest == ["g0", "g1"]
    assert guild_newest == ["g4", "g3"]
    assert dm_oldest == ["d0", "d1"]
    assert dm_newest == ["d4", "d3"]


def test_history_skips_ephemeral_messages(sim: Sim) -> None:
    sim.boot()
    assert sim.slash(2, "pepperwatch list")

    async def send(bot: Any) -> discord.Message:
        message: discord.Message = await bot.get_channel(1001).send("zwykla wiadomosc")
        return message

    ordinary: discord.Message = sim.call(send)

    async def history(bot: Any) -> list[str]:
        return [message.content async for message in bot.get_channel(1001).history(limit=10)]

    assert len(sim.discord.messages) == 2
    assert sim.call(history) == [ordinary.content]


def test_history_without_permission_is_empty(sim: Sim) -> None:
    sim.boot()

    async def send(bot: Any) -> None:
        await bot.get_channel(1001).send("przed bledem")

    sim.call(send)
    sim.discord.fail("history", 200)

    async def history(bot: Any) -> list[str]:
        return [message.content async for message in bot.get_channel(1001).history(limit=5)]

    assert sim.call(history) == []
    assert sim.discord.fault_hits.count("history") == 1


def test_history_fault_refuses_only_its_channel(sim: Sim) -> None:
    sim.boot()
    sim.discord.fail("history", 403, 50001, "Missing Access", channel=1001)

    async def read_channel(bot: Any) -> list[int]:
        return [message.id async for message in bot.get_channel(1001).history(limit=5)]

    with pytest.raises(discord.Forbidden) as forbidden:
        sim.call(read_channel)
    assert forbidden.value.status == 403
    assert forbidden.value.code == 50001
    assert sim.discord.fault_hits.count("history") == 1

    async def send(bot: Any) -> None:
        await bot.get_channel(1001).send("still works")

    sim.call(send)
    assert len(sim.discord.sent(channel=1001)) == 1

    sim.discord.heal()
    sim.discord.fail("history", 403, 50001, "Missing Access", user=3)

    async def read_dm(bot: Any, user_id: int) -> int:
        dm = await (await bot.fetch_user(user_id)).create_dm()
        return len([message.id async for message in dm.history(limit=5)])

    with pytest.raises(discord.Forbidden):
        sim.call(lambda bot: read_dm(bot, 3))
    assert sim.discord.fault_hits.count("history") == 2
    assert sim.call(lambda bot: read_dm(bot, 2)) == 0
    assert sim.discord.fault_hits.count("history") == 2


def test_crash_on_second_send(sim: Sim) -> None:
    sim.boot()
    sim.discord.crash_on_send(accepted=True, after=1)
    completed: list[str] = []

    async def send_two(bot: Any) -> None:
        channel = bot.get_channel(1001)
        await channel.send("first")
        completed.append("first")
        await channel.send("second")
        completed.append("second")

    sim.call(send_two)
    assert completed == ["first"]
    assert len(sim.discord.sent(channel=1001)) == 2
    assert not sim.alive


def test_application_owner_is_owner_user_id(sim: Sim) -> None:
    sim.boot()

    async def owner_id(bot: Any) -> int:
        info = await bot.application_info()
        return int(info.owner.id)

    assert sim.call(owner_id) == OWNER_USER_ID
