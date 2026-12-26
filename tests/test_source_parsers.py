from __future__ import annotations

import datetime
import html
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from utils.config import Config
from utils.deal import Deal
from utils.source_parsers import BotCheck, Parsed, Unreadable, parse_feed, parse_page

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UTC = datetime.timezone.utc
DEAL = "ThreadMainListItemNormalizer"
_AUTO = object()


def rss(*items: str) -> str:
    head = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss xmlns:media="http://search.yahoo.com/mrss/" '
        'xmlns:pepper="http://www.pepper.com/rss"><channel>'
    )
    return head + "".join(items) + "</channel></rss>"


def feed_item(
    thread_id: str | None = "1400001", *, title: str | None = "Kubek",
    link: Any = _AUTO, guid: Any = _AUTO,
    pub_date: str | None = "Fri, 25 Dec 2026 14:40:24 +0100",
    category: str | None = "Elektronika", description: str | None = None,
    merchant_name: str | None = None, price: str | None = None,
    picture: str | None = None,
) -> str:
    if link is _AUTO:
        link = (
            f"https://www.pepper.pl/promocje/deal-{thread_id}?utm_source=rss"
            if thread_id
            else None
        )
    if guid is _AUTO:
        guid = f"https://www.pepper.pl/promocje/deal-{thread_id}" if thread_id else None
    attrs = (f' name="{merchant_name}"' if merchant_name is not None else "") + (
        f' price="{price}"' if price is not None else ""
    )
    parts = [
        "<item>",
        f"<category><![CDATA[{category}]]></category>" if category is not None else "",
        f"<pepper:merchant{attrs}/>" if attrs else "",
        f'<media:content url="{picture}"/>' if picture is not None else "",
        f"<title><![CDATA[{title}]]></title>" if title is not None else "",
        f"<description><![CDATA[{description}]]></description>" if description is not None else "",
        f"<link>{link}</link>" if link is not None else "",
        f"<pubDate>{pub_date}</pubDate>" if pub_date is not None else "",
        f"<guid>{guid}</guid>" if guid is not None else "",
        "</item>",
    ]
    return "".join(parts)


def thread(thread_id: Any = "1400001", **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "threadId": thread_id, "title": "Kubek", "titleSlug": "kubek",
        "shareableLink": f"https://www.pepper.pl/share-deal/{thread_id}",
        "publishedAt": 1796711187, "temperature": 120.5, "price": 99.99,
        "nextBestPrice": 120, "status": "Activated", "isExpired": False,
        "isArchived": False, "voucherCode": "", "listCardDescription": "",
        "merchant": {"merchantName": "x-kom"}, "mainGroup": {"threadGroupName": "Elektronika"},
        "mainImage": {"path": "threads/raw/AAAAA", "name": f"{thread_id}_1", "ext": "jpg"},
    }
    data.update(changes)
    return data


def _vue_raw(raw: str) -> str:
    return f"<div data-vue3='{html.escape(raw, quote=True)}'></div>"


def vue_payload(name: str, props: Any = _AUTO) -> str:
    return _vue_raw(json.dumps({"name": name, "props": {} if props is _AUTO else props}))


def deal_component(data: dict[str, Any]) -> str:
    return vue_payload(DEAL, {"thread": data})


TAGS = vue_payload("TagsCarousel")


def page(*parts: str, title: str = "Pepper.pl") -> str:
    return f"<html><head><title>{title}</title></head><body>{''.join(parts)}</body></html>"


def deals_page(*data: dict[str, Any]) -> str:
    return page(TAGS, *[deal_component(item) for item in data])


def only_deal(parsed: Parsed) -> Deal:
    assert len(parsed.deals) == 1, f"one deal expected, got {parsed!r}"
    return parsed.deals[0]


def assert_skipped(parsed: Parsed, field: str) -> None:
    assert (len(parsed.deals), len(parsed.skipped)) == (1, 1), f"parsed {parsed!r}"
    assert field in parsed.skipped[0], f"reason {parsed.skipped[0]!r} lacks {field!r}"


def unreadable_message(parse: Callable[[str], Parsed], text: str) -> str:
    with pytest.raises(Unreadable) as caught:
        parse(text)
    return str(caught.value)


def test_feed_fixture_fields_by_value() -> None:
    parsed = parse_feed((FIXTURES / "feed.xml").read_text("utf-8"))
    assert (len(parsed.deals), parsed.skipped) == (7, []), f"feed fixture parsed {parsed!r}"
    deal = {item.thread_id: item for item in parsed.deals}.get(1421721)
    expected = Deal(
        thread_id=1421721, title='Telewizor TCL 55A400 55" QLED 4K 144Hz',
        link="https://www.pepper.pl/promocje/tcl-mini-led-a400u-1421721",
        posted_at=datetime.datetime(2026, 12, 25, 13, 3, 59, tzinfo=UTC),
        price=2299.0, previous_price=None, merchant="RTV Euro AGD",
        description="Dobra cena na prawdziwy mini led", category="Elektronika",
        picture=(
            "https://static.pepper.pl/threads/raw/yjA1V/1421721_1"
            "/re/150x150/qt/55/1421721_1.jpg"
        ),
        temperature=None, expired=None, voucher_code=None,
    )
    assert deal == expected, f"fixture deal 1421721 parsed as {deal!r}"


def test_page_fixture_fields_by_value() -> None:
    parsed = parse_page((FIXTURES / "group-page.html").read_text("utf-8"))
    assert (len(parsed.deals), parsed.skipped) == (4, []), f"group fixture parsed {parsed!r}"
    deal = {item.thread_id: item for item in parsed.deals}.get(1410864)
    slug = (
        "icy-box-ib-2913mcl-c31-stacja-klonujaca-i-dokujaca-dla-m2-nvme-ssd-"
        "2535-sata-ssdhdd-usb-c-31-na-amazon-i-w-komputronik"
    )
    title = (
        "ICY BOX IB-2913MCL-C31 - Stacja klonująca i dokująca dla M.2 NVMe SSD, "
        '2.5"/3.5" SATA SSD/HDD, USB-C 3.1 (na Amazon i w Komputronik)'
    )
    expected = Deal(
        thread_id=1410864, title=title, link=f"{Config.BASE_URL}/promocje/{slug}-1410864",
        posted_at=datetime.datetime.fromtimestamp(1796711187, tz=UTC),
        price=119.0, previous_price=158.0, merchant="Amazon.pl", description="",
        picture=(
            "https://static.pepper.pl/threads/raw/QwLtl/1410864_1"
            "/re/600x600/qt/80/1410864_1.jpg"
        ),
        category="Elektronika", temperature=834.22, expired=False,
    )
    assert deal == expected, f"fixture thread 1410864 parsed as {deal!r}"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("113zł", 113.0),
        ("1 299zł", 1299.0),
        ("11 333,98zł", 11333.98),
        ("0zł", 0.0),
        ("-5zł", None),
        ("nie-cena", None),
        ("nan", None),
        ("inf", None),
    ],
)
def test_feed_price_table(raw: str, expected: float | None) -> None:
    deal = only_deal(parse_feed(rss(feed_item("1400001", price=raw))))
    assert deal.price == expected, f"price {raw!r} parsed as {deal.price!r}"


FEED_MISSING: dict[str, Callable[[], str]] = {
    "thread id": lambda: feed_item(None, guid=None, link="https://www.pepper.pl/promocje/deal"),
    "title": lambda: feed_item("1400002", title=None),
    "link": lambda: feed_item("1400002", link=None),
    "posting time": lambda: feed_item("1400002", pub_date=None),
}


@pytest.mark.parametrize("field", list(FEED_MISSING))
def test_feed_missing_required_field_is_skipped_or_unreadable(field: str) -> None:
    bad = FEED_MISSING[field]()
    assert_skipped(parse_feed(rss(feed_item("1400001"), bad)), field)
    message = unreadable_message(parse_feed, rss(feed_item("1400001"), bad, bad))
    assert "2 of 3" in message, f"majority message {message!r}"
    assert field in message, f"majority message {message!r} lacks {field!r}"


def test_exactly_half_unusable_is_readable() -> None:
    feed = parse_feed(rss(feed_item("1400001"), feed_item("1400002", title=None)))
    page_result = parse_page(deals_page(thread("1400001"), thread("1400002", temperature=None)))
    assert (len(feed.deals), len(feed.skipped)) == (1, 1), f"feed parsed {feed!r}"
    assert (len(page_result.deals), len(page_result.skipped)) == (1, 1), f"page {page_result!r}"


PAGE_KEYS = {
    "thread id": "threadId", "title": "title", "link": None,
    "posting time": "publishedAt", "temperature": "temperature",
}


def page_missing(field: str) -> dict[str, Any]:
    data = thread("1400002")
    if field == "link":
        data.update(titleSlug=None, shareableLink=None)
    else:
        data[PAGE_KEYS[field] or ""] = None
    return data


@pytest.mark.parametrize("field", list(PAGE_KEYS))
def test_page_missing_required_field_is_skipped_or_unreadable(field: str) -> None:
    bad = page_missing(field)
    assert_skipped(parse_page(deals_page(thread("1400001"), bad)), field)
    message = unreadable_message(parse_page, deals_page(thread("1400001"), bad, bad))
    assert "2 of 3" in message, f"majority message {message!r}"
    assert field in message, f"majority message {message!r} lacks {field!r}"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"temperature": {"value": 1}}, "temperature"),
        ({"title": None}, "title"),
        ({"publishedAt": "soon"}, "posting time"),
    ],
)
def test_page_wrong_types_are_skipped(change: dict[str, Any], field: str) -> None:
    parsed = parse_page(deals_page(thread("1400001"), thread("1400002", **change)))
    assert_skipped(parsed, field)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1796711187", datetime.datetime.fromtimestamp(1796711187, tz=UTC)),
        ("2026-12-25T14:40:24Z", datetime.datetime(2026, 12, 25, 14, 40, 24, tzinfo=UTC)),
    ],
)
def test_page_published_at_formats(value: Any, expected: datetime.datetime) -> None:
    deal = only_deal(parse_page(deals_page(thread("1400001", publishedAt=value))))
    assert deal.posted_at == expected, f"publishedAt {value!r} parsed as {deal.posted_at!r}"


def test_page_price_zero_is_free_and_null_is_unknown() -> None:
    free_thread = thread("1400001", price=0, nextBestPrice=0)
    unknown_thread = thread("1400002", price=None, nextBestPrice=None)
    parsed = parse_page(deals_page(free_thread, unknown_thread))
    assert len(parsed.deals) == 2, f"parsed {parsed!r}"
    free, unknown = parsed.deals
    assert (free.price, free.previous_price) == (0.0, None), f"free parsed as {free!r}"
    assert (unknown.price, unknown.previous_price) == (None, None), f"null parsed as {unknown!r}"


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(vue_payload(DEAL, None), id="props_null"),
        pytest.param(
            _vue_raw('{"name": "ThreadMainListItemNormalizer", "props": {'),
            id="broken_json",
        ),
    ],
)
def test_page_bad_component_is_skipped_beside_good_deals(bad: str) -> None:
    parsed = parse_page(page(TAGS, deal_component(thread("1400001")), bad))
    assert (len(parsed.deals), parsed.skipped) == (1, ["no thread data"]), f"parsed {parsed!r}"


@pytest.mark.parametrize(
    ("parse", "text"),
    [
        (parse_feed, "<html><head><title>Just a moment...</title></head><body></body></html>"),
        (parse_feed, "<!doctype html><html><body>Checking your browser</body></html>"),
        (parse_feed, "<!DOCTYPE HTML><HTML><BODY>slow down</BODY></HTML>"),
        (parse_page, "<html><head><title>Just a moment...</title></head></html>"),
    ],
)
def test_bot_check_raises(parse: Callable[[str], Parsed], text: str) -> None:
    with pytest.raises(BotCheck):
        parse(text)


def test_page_new_layout_names_unknown_components() -> None:
    html_text = (FIXTURES / "group-page.html").read_text("utf-8").replace(
        "ThreadMainListItemNormalizer", "ThreadCardNext"
    )
    message = unreadable_message(parse_page, html_text)
    assert "ThreadCardNext" in message, f"new layout message {message!r}"


def test_group_page_with_only_tags_carousel_is_empty() -> None:
    parsed = parse_page(page(TAGS))
    assert (parsed.deals, parsed.skipped) == ([], []), f"parsed {parsed!r}"


def test_pepper_page_without_components_is_unreadable() -> None:
    message = unreadable_message(parse_page, page())
    assert message == "page without components", f"message {message!r}"


@pytest.mark.parametrize(
    ("text", "snippet"),
    [
        pytest.param(rss(), "no items", id="no_items"),
        pytest.param(rss(feed_item("1400001"))[:-15], "not valid XML", id="cut_off"),
    ],
)
def test_unreadable_feed_is_unreadable(text: str, snippet: str) -> None:
    message = unreadable_message(parse_feed, text)
    assert snippet in message, f"message {message!r}"


def test_feed_doctype_defining_entities_is_unreadable() -> None:
    body = rss(feed_item("1400001")).split("?>", 1)[1]
    text = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE rss [<!ENTITY a "boom"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
        + body
    )
    message = unreadable_message(parse_feed, text)
    assert "rss" in message, f"DOCTYPE feed raised {message!r}"


def test_feed_cdata_doctype_text_still_parses() -> None:
    title = "<!DOCTYPE html> still a deal"
    deal = only_deal(parse_feed(rss(feed_item("1400001", title=title))))
    assert deal.title == title, f"title parsed as {deal.title!r}"


def test_feed_voucher_link_gives_thread_id() -> None:
    link = "https://www.pepper.pl/kupony/kod-rabatowy-1421831/?utm_source=rss#top"
    deal = only_deal(parse_feed(rss(feed_item(None, guid=None, link=link))))
    expected = (1421831, "https://www.pepper.pl/kupony/kod-rabatowy-1421831/")
    assert (deal.thread_id, deal.link) == expected, f"voucher deal parsed as {deal!r}"


def test_feed_id_too_long_for_the_database_is_skipped() -> None:
    parsed = parse_feed(rss(feed_item("1400001"), feed_item("9" * 30)))
    assert_skipped(parsed, "thread id")


def test_feed_duplicate_thread_id_keeps_first() -> None:
    text = rss(feed_item("1400001", title="Pierwsza"), feed_item("1400001", title="Druga"))
    parsed = parse_feed(text)
    assert (len(parsed.deals), parsed.skipped) == (1, []), f"parsed {parsed!r}"
    assert parsed.deals[0].title == "Pierwsza", f"kept title {parsed.deals[0].title!r}"
