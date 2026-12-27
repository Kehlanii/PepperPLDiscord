from __future__ import annotations

import datetime
import html
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import utils.source_parsers as source_parsers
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


def test_feed_skips_comments_declaration_and_instructions() -> None:
    prefix = (
        '\ufeff \n<!-- podglad -->\n'
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<?pepper note?>\n"
    )
    deal = only_deal(parse_feed(prefix + rss(feed_item("1400001"))))
    assert deal.thread_id == 1400001, f"deal parsed as {deal!r}"


@pytest.mark.parametrize(
    ("prefix", "snippet"),
    [
        ('<?xml version="1.0"', "xml declaration"),
        ("<!-- podglad", "comment"),
        ("<?pepper note", "processing instruction"),
    ],
)
def test_feed_unfinished_preamble_is_unreadable(prefix: str, snippet: str) -> None:
    message = unreadable_message(parse_feed, prefix)
    assert snippet in message, f"message {message!r}"


@pytest.mark.parametrize(
    "text",
    [
        "<div>checking</div>",
        "<DIV class=x>",
        "<head>",
        "<body>",
        "<title>Just a moment...</title>",
        "<meta charset=x>",
        "<script></script>",
        "<!-- podglad --><div>checking</div>",
    ],
)
def test_feed_leading_page_tag_is_a_bot_check(text: str) -> None:
    with pytest.raises(BotCheck):
        parse_feed(text)


@pytest.mark.parametrize(
    "text",
    [
        "plain text",
        "<feed><item/></feed>",
        "<!DOCTYPE rss [<!ENTITY a 'b'>]><rss></rss>",
    ],
)
def test_feed_other_start_is_unreadable(text: str) -> None:
    with pytest.raises(Unreadable):
        parse_feed(text)


def test_feed_forbidden_xml_characters_are_removed() -> None:
    title = "Ku\x00\x07\x08\x0b\x0c\x1f\ufffe\uffffbek"
    deal = only_deal(parse_feed(rss(feed_item("1400001", title=title))))
    assert deal.title == "Kubek", f"title parsed as {deal.title!r}"


def test_feed_surrogates_are_removed_before_parsing() -> None:
    deal = only_deal(parse_feed(rss(feed_item("1400001", title="Ku\ud800bek\udfff"))))
    assert deal.title == "Kubek", f"title parsed as {deal.title!r}"


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://www.pepper.pl/promocje/deal-12345", 12345),
        ("https://www.pepper.pl/promocje/deal-123456789012345678", 123456789012345678),
        ("https://www.pepper.pl/promocje/deal-1234", None),
        ("https://www.pepper.pl/kalendarz-2026", None),
        ("https://www.pepper.pl/promocje/deal-1234567890123456789", None),
    ],
)
def test_feed_thread_id_from_link(link: str, expected: int | None) -> None:
    parsed = parse_feed(rss(feed_item("1400001"), feed_item(None, guid=None, link=link)))
    if expected is None:
        assert_skipped(parsed, "no thread id")
        return
    ids = sorted(deal.thread_id for deal in parsed.deals)
    assert ids == sorted([1400001, expected]), f"thread ids {ids} for link {link!r}"


def test_feed_thread_id_from_a_huge_digit_run_is_fast() -> None:
    link = "https://www.pepper.pl/promocje/deal-" + "1" * 200000 + "x"
    started = time.monotonic()
    parsed = parse_feed(rss(feed_item("1400001"), feed_item(None, guid=None, link=link)))
    elapsed = time.monotonic() - started
    assert_skipped(parsed, "no thread id")
    assert elapsed < 1.0, f"parsing a link with 200000 digits took {elapsed:.2f} s"


def test_page_thread_id_has_no_minimum_length() -> None:
    deal = only_deal(parse_page(deals_page(thread("79"))))
    expected = (79, f"{Config.BASE_URL}/promocje/kubek-79")
    assert (deal.thread_id, deal.link) == expected, f"deal parsed as {deal!r}"


def test_feed_duplicate_id_with_a_new_link_is_left_out() -> None:
    second_link = "https://www.pepper.pl/promocje/inna-nazwa-1400001"
    text = rss(
        feed_item("1400001", title="Pierwsza"),
        feed_item("1400001", title="Druga", link=second_link),
    )
    parsed = parse_feed(text)
    expected = (1, ["1400001: duplicate id"])
    assert (len(parsed.deals), parsed.skipped) == expected, f"parsed {parsed!r}"


def test_page_duplicate_id_with_a_new_link_is_left_out() -> None:
    text = deals_page(thread("1400001"), thread("1400001", titleSlug="inna-nazwa"))
    parsed = parse_page(text)
    expected = (1, ["1400001: duplicate id"])
    assert (len(parsed.deals), parsed.skipped) == expected, f"parsed {parsed!r}"


def test_page_duplicate_id_with_the_same_link_is_ignored() -> None:
    text = deals_page(thread("1400001"), thread("1400001", title="Inny tytul"))
    parsed = parse_page(text)
    assert (len(parsed.deals), parsed.skipped) == (1, []), f"parsed {parsed!r}"


@pytest.mark.parametrize(
    "slug",
    ["kubek 2027", "kubek/2027", "kubek?", "kubek.2027", " kubek", ""],
)
def test_page_bad_title_slug_uses_the_shareable_link(slug: str) -> None:
    deal = only_deal(parse_page(deals_page(thread("1400001", titleSlug=slug))))
    expected = "https://www.pepper.pl/share-deal/1400001"
    assert deal.link == expected, f"link parsed as {deal.link!r}"


def test_page_texts_lose_lone_surrogates() -> None:
    data = thread(
        "1400001",
        title="Ku\ud800bek",
        voucherCode="kod\udc00",
        merchant={"merchantName": "x\ud800-kom"},
        mainGroup={"threadGroupName": "Elektronika\udfff"},
        listCardDescription="<p>Opis\ud800</p>",
    )
    deal = only_deal(parse_page(deals_page(data)))
    assert deal.title == "Kubek", f"title {deal.title!r}"
    assert deal.merchant == "x-kom", f"merchant {deal.merchant!r}"
    assert deal.category == "Elektronika", f"category {deal.category!r}"
    assert deal.description == "Opis", f"description {deal.description!r}"
    assert deal.voucher_code == "kod", f"voucher code {deal.voucher_code!r}"


def test_feed_unexpected_item_error_keeps_the_thread_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(value: str) -> float | None:
        raise RuntimeError("boom")

    monkeypatch.setattr(source_parsers, "parse_price", boom)
    parsed = parse_feed(rss(feed_item("1400001"), feed_item("1400002", price="5zł")))
    expected = (1, ["1400002: unreadable item"])
    assert (len(parsed.deals), parsed.skipped) == expected, f"parsed {parsed!r}"


def test_page_unexpected_thread_error_keeps_the_thread_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(thread: dict[str, Any]) -> str | None:
        if thread.get("threadId") == "1400002":
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr(source_parsers, "_page_picture", boom)
    parsed = parse_page(deals_page(thread("1400001"), thread("1400002")))
    expected = (1, ["1400002: unreadable item"])
    assert (len(parsed.deals), parsed.skipped) == expected, f"parsed {parsed!r}"


def test_feed_preamble_of_a_megabyte_of_comments_is_fast() -> None:
    prefix = "<!---->" * 150000
    started = time.monotonic()
    parsed = parse_feed(prefix + rss(feed_item("1400001")))
    elapsed = time.monotonic() - started
    deal = only_deal(parsed)
    assert deal.thread_id == 1400001, f"deal parsed as {deal!r}"
    assert elapsed < 0.5, f"parsing a {len(prefix)} character preamble took {elapsed:.2f} s"


@pytest.mark.parametrize(
    "text",
    [
        "<noscript>checking your browser</noscript>",
        "<style>.cf{}</style>",
        "<h1>Just a moment...</h1>",
        "<center>Checking your browser</center>",
    ],
)
def test_feed_leading_bot_check_tag_is_a_bot_check(text: str) -> None:
    with pytest.raises(BotCheck):
        parse_feed(text)


FURNITURE = (
    "TagsCarousel", "MixedAdSlot", "AdsNativeSlot", "BannerAdInListingEmbed",
    "ThreadListPaginationStickyBar",
)


@pytest.mark.parametrize("name", FURNITURE)
def test_page_with_one_known_component_is_empty(name: str) -> None:
    assert parse_page(page(vue_payload(name))) == Parsed([], [])


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("<article></article>", "new layout: article without deals"),
        ("<div data-vue3='{'></div>", "new layout: broken component"),
        ("<div data-vue3='[]'></div>", "new layout: broken component"),
        (
            "".join(vue_payload(f"New{number}") for number in range(6)),
            "new layout: New0, New1, New2, New3, New4",
        ),
    ],
)
def test_page_without_deals_says_what_is_new(body: str, message: str) -> None:
    assert unreadable_message(parse_page, page(TAGS, body)) == message


BROKEN_JSON = _vue_raw('{"name": "ThreadMainListItemNormalizer", ')
NO_NAME = _vue_raw('{"title": "ThreadMainListItemNormalizer"}')
NO_THREAD = vue_payload(DEAL, {})


@pytest.mark.parametrize("bad", [BROKEN_JSON, NO_NAME, NO_THREAD])
def test_every_unusable_component_counts_once(bad: str) -> None:
    good = [deal_component(thread(str(1400001 + number))) for number in range(2)]
    parsed = parse_page(page(good[0], bad, good[1]))
    assert len(parsed.deals) == 2, f"the deals around the bad component: {parsed!r}"
    assert parsed.skipped == ["no thread data"]
    message = unreadable_message(parse_page, page(good[0], bad, bad))
    assert message == "2 of 3 items unusable: no thread data (2)"


@pytest.mark.parametrize("odd", ["<div data-vue3='{'></div>", "<div data-vue3='[]'></div>"])
def test_page_deals_after_a_broken_component_are_read(odd: str) -> None:
    assert only_deal(parse_page(page(odd, deal_component(thread())))).thread_id == 1400001


def test_deals_after_a_repeated_one_are_read() -> None:
    ids = ["1400001", "1400001", "1400002"]
    feed = parse_feed(rss(*[feed_item(number) for number in ids]))
    page_result = parse_page(deals_page(*[thread(number) for number in ids]))
    for parsed in (feed, page_result):
        assert [deal.thread_id for deal in parsed.deals] == [1400001, 1400002]


def test_unusable_items_are_counted_by_reason() -> None:
    items = [
        feed_item(None),
        *[feed_item(str(1400010 + number), title=None) for number in range(4)],
        *[feed_item(str(1400020 + number), link=None) for number in range(3)],
        *[feed_item(str(1400030 + number), pub_date=None) for number in range(2)],
    ]
    message = unreadable_message(parse_feed, rss(*items))
    assert message == (
        "10 of 10 items unusable: no title (4); no link (3); no posting time (2)"
    )


@pytest.mark.parametrize("field", list(FEED_MISSING))
def test_feed_reason_is_exact(field: str) -> None:
    parsed = parse_feed(rss(feed_item("1400001"), FEED_MISSING[field]()))
    who = "" if field == "thread id" else "1400002: "
    assert parsed.skipped == [f"{who}no {field}"]


@pytest.mark.parametrize("field", list(PAGE_KEYS))
def test_page_reason_is_exact(field: str) -> None:
    parsed = parse_page(deals_page(thread("1400001"), page_missing(field)))
    who = "" if field == "thread id" else "1400002: "
    assert parsed.skipped == [f"{who}no {field}"]


def test_page_blank_title_is_no_title() -> None:
    parsed = parse_page(deals_page(thread("1400001"), thread("1400002", title=" \n")))
    assert parsed.skipped == ["1400002: no title"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (" \n\t", "feed does not start with rss"),
        ("X<rss><channel><item/></channel></rss>", "feed does not start with rss"),
        ("<rss><channel></channel></rss>", "feed has no items"),
        ("<!-- a", "unfinished comment"),
        ('<?xml version="1.0"', "unfinished xml declaration"),
        ("<?pepper", "unfinished processing instruction"),
    ],
)
def test_unreadable_feed_message_is_exact(text: str, message: str) -> None:
    assert unreadable_message(parse_feed, text) == message


def test_invalid_feed_names_the_error_of_the_parser() -> None:
    message = unreadable_message(parse_feed, "<rss><item></rss>")
    assert message.startswith("feed is not valid XML: "), message
    assert message.removeprefix("feed is not valid XML: ")


@pytest.mark.parametrize("prefix", ["<!---->", "<?xml?>", "<??>"])
def test_feed_shortest_preamble_is_skipped(prefix: str) -> None:
    text = rss(feed_item()).removeprefix('<?xml version="1.0" encoding="UTF-8"?>')
    assert only_deal(parse_feed(prefix + text)).thread_id == 1400001


@pytest.mark.parametrize("after", ["\t", "\r", "\n", "/>", " >", ">"])
def test_feed_bot_check_tag_may_end_in_any_way(after: str) -> None:
    with pytest.raises(BotCheck):
        parse_feed(f"<html{after}")


@pytest.mark.parametrize(
    ("raw", "title"),
    [("Xbox Series X", "Xbox Series X"), ("Kubek\tduży", "Kubek duży"), ("Ku\x0ebek", "Kubek")],
)
def test_feed_title_keeps_its_letters(raw: str, title: str) -> None:
    assert only_deal(parse_feed(rss(feed_item(title=raw)))).title == title


def test_feed_title_with_an_element_inside() -> None:
    text = rss(feed_item()).replace("<![CDATA[Kubek]]>", "Kubek <b>duży</b>")
    assert only_deal(parse_feed(text)).title == "Kubek duży"


def test_feed_id_of_the_guid_wins() -> None:
    item = feed_item("1400001", link="https://www.pepper.pl/promocje/deal-1400002")
    assert only_deal(parse_feed(rss(item))).thread_id == 1400001


@pytest.mark.parametrize(
    ("link", "reason"),
    [
        ("https://www.pepper.pl/promocje/deal-1400002X", "no thread id"),
        ("https://www.pepper.pl/promocje/duży kubek-1400002", "1400002: no link"),
        ("ftp://www.pepper.pl/promocje/deal-1400002", "1400002: no link"),
        ("/promocje/deal-1400002", "1400002: no link"),
    ],
)
def test_feed_unusable_link_is_skipped(link: str, reason: str) -> None:
    parsed = parse_feed(rss(feed_item("1400001"), feed_item(None, link=link)))
    assert (len(parsed.deals), parsed.skipped) == (1, [reason])


def test_feed_plain_http_link_is_kept() -> None:
    link = "http://www.pepper.pl/promocje/deal-1400001"
    assert only_deal(parse_feed(rss(feed_item(link=link)))).link == link


def test_feed_item_without_extras() -> None:
    deal = only_deal(parse_feed(rss(feed_item(category=None))))
    extras = (deal.price, deal.merchant, deal.picture, deal.category, deal.description)
    assert extras == (None, None, None, None, "")


def test_feed_price_without_a_merchant_name() -> None:
    deal = only_deal(parse_feed(rss(feed_item(price="5zł"))))
    assert (deal.price, deal.merchant) == (5.0, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://static.pepper.pl/a.jpg?v=2", "https://static.pepper.pl/a.jpg?v=2"),
        ("https://www.pepper.pl/voucher.svg", None),
        ("https://www.pepper.pl/voucher.SVG", None),
    ],
)
def test_feed_picture(raw: str, expected: str | None) -> None:
    assert only_deal(parse_feed(rss(feed_item(picture=raw)))).picture == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('<strong>39zł - x-kom</strong><br /><img src="a"/><br />Opis', "Opis"),
        ('<STRONG>39zł -\nx-kom</STRONG><BR/><IMG src="a"/><BR/>Opis', "Opis"),
        ("<p>Dobra</p><p>cena</p>", "Dobra cena"),
        ("a" * 1500, "a" * 1000),
    ],
)
def test_feed_description(raw: str, expected: str) -> None:
    assert only_deal(parse_feed(rss(feed_item(description=raw)))).description == expected


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, ""), ("<p>Opis</p>", "Opis"), ("a" * 1500, "a" * 1000)]
)
def test_page_description(raw: str | None, expected: str) -> None:
    deal = only_deal(parse_page(deals_page(thread(listCardDescription=raw))))
    assert deal.description == expected


@pytest.mark.parametrize(
    ("change", "expired"),
    [
        ({}, False),
        ({"isExpired": True}, True),
        ({"isArchived": True}, True),
        ({"status": "Expired"}, True),
        ({"status": "archived"}, True),
        ({"status": "deleted"}, True),
        ({"status": None}, False),
    ],
)
def test_page_expired(change: dict[str, Any], expired: bool) -> None:
    assert only_deal(parse_page(deals_page(thread(**change)))).expired is expired


@pytest.mark.parametrize(
    ("value", "kept"),
    [(0, False), (1, True), (2**63 - 1, True), (2**63, False), (-1, False), (True, False)],
)
def test_page_thread_id_fits_the_database(value: Any, kept: bool) -> None:
    parsed = parse_page(deals_page(thread("1400001"), thread(value)))
    assert (len(parsed.deals) == 2) is kept, f"thread id {value} gave {parsed!r}"


@pytest.mark.parametrize("value", [0, -5, "", "0"])
def test_page_time_before_the_epoch_is_no_time(value: Any) -> None:
    parsed = parse_page(deals_page(thread("1400001"), thread("1400002", publishedAt=value)))
    assert parsed.skipped == ["1400002: no posting time"]


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-25T15:40:24+01:00", "2026-12-25T14:40:24", "2026-12-25T14:40:24z",
        " 2026-12-25T14:40:24Z ",
    ],
)
def test_page_time_with_any_offset(text: str) -> None:
    deal = only_deal(parse_page(deals_page(thread(publishedAt=text))))
    assert deal.posted_at == datetime.datetime(2026, 12, 25, 14, 40, 24, tzinfo=UTC)


def test_page_numbers_may_be_text() -> None:
    deal = only_deal(parse_page(deals_page(thread(temperature=" 230.5 ", price="49.99"))))
    assert (deal.temperature, deal.price) == (230.5, 49.99)
    parsed = parse_page(deals_page(thread("1400001"), thread("1400002", temperature=" ")))
    assert parsed.skipped == ["1400002: no temperature"]


def test_page_shareable_link_keeps_its_query() -> None:
    link = "https://www.pepper.pl/share-deal/1400001?a=b"
    data = thread(titleSlug=None, shareableLink=link)
    assert only_deal(parse_page(deals_page(data))).link == link


@pytest.mark.parametrize(
    ("image", "ending"),
    [
        ({"path": "raw", "name": "n", "ext": "png"}, "raw/n/re/600x600/qt/80/n.png"),
        ({"path": "raw", "name": "n", "ext": " "}, "raw/n/re/600x600/qt/80/n.jpg"),
        ({"path": "raw", "name": "n"}, "raw/n/re/600x600/qt/80/n.jpg"),
        ({"path": None, "name": "n"}, None),
        ({"path": " ", "name": "n"}, None),
        ({"path": "raw", "name": None}, None),
        ({"path": "raw", "name": " "}, None),
    ],
)
def test_page_picture(image: dict[str, Any], ending: str | None) -> None:
    deal = only_deal(parse_page(deals_page(thread(mainImage=image))))
    assert deal.picture == (ending and f"https://static.pepper.pl/{ending}")
