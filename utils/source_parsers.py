import datetime
import email.utils
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from selectolax.parser import HTMLParser

from .config import Config
from .deal import Deal
from .pricing import parse_price

PEPPER_NS = "http://www.pepper.com/rss"
MEDIA_NS = "http://search.yahoo.com/mrss/"
DEAL_COMPONENT = "ThreadMainListItemNormalizer"
EMPTY_PAGE = {
    "TagsCarousel",
    "MixedAdSlot",
    "AdsNativeSlot",
    "BannerAdInListingEmbed",
    "ThreadListPaginationStickyBar",
}
_DESCRIPTION_LIMIT = 1000
_FEED_PREFIX = re.compile(
    r"\A\s*(?:<strong>.*?</strong>\s*<br\s*/?>\s*)?<img\b[^>]*>\s*<br\s*/?>\s*",
    re.IGNORECASE | re.DOTALL,
)
_TERMINAL_STATUSES = {"expired", "archived", "deleted"}
_THREAD_ID = re.compile(r"(?<![0-9])([0-9]{5,18})\Z")
_SLUG = re.compile(r"[A-Za-z0-9_-]+")
_XML_SPACE = "\ufeff \t\r\n"
_XML_STRIP = str.maketrans(
    "",
    "",
    "".join(
        chr(code)
        for code in (
            *range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20),
            0xFFFE, 0xFFFF, *range(0xD800, 0xE000),
        )
    ),
)
_SURROGATES = str.maketrans("", "", "".join(chr(code) for code in range(0xD800, 0xE000)))
_BOT_CHECK_TAGS = (
    "html", "head", "body", "title", "meta", "script", "div",
    "noscript", "style", "h1", "center",
)
_BOT_CHECK_AFTER = (" ", "\t", "\r", "\n", "/", ">")


class BotCheck(Exception):
    """The text is not from Pepper but a page that checks the visitor."""


class Unreadable(Exception):
    """Pepper answered, but the deals cannot be read."""


@dataclass(frozen=True)
class Parsed:
    deals: list[Deal]
    skipped: list[str]


class _Skip(Exception):
    def __init__(self, reason: str, thread_id: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.thread_id = thread_id


class _Skipped:
    def __init__(self) -> None:
        self.items: list[str] = []
        self.counts: Counter[str] = Counter()

    def add(self, reason: str, thread_id: int | None = None) -> None:
        self.counts[reason] += 1
        self.items.append(f"{thread_id}: {reason}" if thread_id is not None else reason)

    def check(self, total: int) -> None:
        if len(self.items) * 2 > total:
            top = "; ".join(
                f"{reason} ({count})" for reason, count in self.counts.most_common(3)
            )
            raise Unreadable(f"{len(self.items)} of {total} items unusable: {top}")


def _collapse(text: str) -> str:
    return " ".join(text.translate(_SURROGATES).split())


def _collapse_or_none(text: str) -> str | None:
    collapsed = _collapse(text)
    return collapsed or None


def _element_text(element: ET.Element, tag: str) -> str:
    child = element.find(tag)
    if child is None:
        return ""
    return "".join(child.itertext())


def thread_id_from_url(raw: str) -> int | None:
    try:
        path = urlsplit(raw.strip()).path
    except ValueError:
        return None
    match = _THREAD_ID.search(path.rstrip("/")[-20:])
    return _coerce_thread_id(match.group(1)) if match else None


def _valid_url(raw: str, *, strip_tail: bool) -> str | None:
    value = raw.translate(_SURROGATES).strip()
    if not value or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host:
        return None
    if strip_tail:
        return urlunsplit((scheme, parts.netloc, parts.path, "", ""))
    return value


def _picture_url(raw: str) -> str | None:
    value = _valid_url(raw, strip_tail=False)
    if value is None:
        return None
    try:
        path = urlsplit(value).path
    except ValueError:
        return None
    if path.lower().endswith(".svg"):
        return None
    return value


def _parse_pub_date(raw: str) -> datetime.datetime | None:
    value = raw.strip()
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _html_text(raw: str) -> str:
    if not raw:
        return ""
    return _collapse(
        HTMLParser(raw.translate(_SURROGATES)).text(separator=" ", strip=True)
    )


def _feed_description(raw: str) -> str:
    if not raw:
        return ""
    return _html_text(_FEED_PREFIX.sub("", raw, 1))[:_DESCRIPTION_LIMIT]


def _read_feed_item(item: ET.Element) -> Deal:
    guid = _element_text(item, "guid")
    link_raw = _element_text(item, "link")
    thread_id = thread_id_from_url(guid) if guid.strip() else None
    if thread_id is None and link_raw.strip():
        thread_id = thread_id_from_url(link_raw)
    if thread_id is None:
        raise _Skip("no thread id")
    try:
        title = _collapse(_element_text(item, "title"))
        if not title:
            raise _Skip("no title", thread_id)
        link = _valid_url(link_raw, strip_tail=True)
        if link is None:
            raise _Skip("no link", thread_id)
        posted_at = _parse_pub_date(_element_text(item, "pubDate"))
        if posted_at is None:
            raise _Skip("no posting time", thread_id)
        price: float | None = None
        merchant: str | None = None
        merchant_el = item.find(f"{{{PEPPER_NS}}}merchant")
        if merchant_el is not None:
            raw_price = merchant_el.get("price")
            if raw_price is not None:
                parsed_price = parse_price(raw_price)
                if (
                    parsed_price is not None
                    and math.isfinite(parsed_price)
                    and parsed_price >= 0
                ):
                    price = parsed_price
            merchant = _collapse_or_none(merchant_el.get("name") or "")
        category = _collapse_or_none(_element_text(item, "category"))
        picture: str | None = None
        media_el = item.find(f"{{{MEDIA_NS}}}content")
        if media_el is not None:
            raw_picture = media_el.get("url")
            if raw_picture is not None:
                picture = _picture_url(raw_picture)
        description = _feed_description(_element_text(item, "description"))
        return Deal(
            thread_id=thread_id,
            title=title,
            link=link,
            posted_at=posted_at,
            price=price,
            merchant=merchant,
            description=description,
            picture=picture,
            category=category,
        )
    except _Skip:
        raise
    except Exception:
        raise _Skip("unreadable item", thread_id) from None


def _skip_preamble(text: str) -> str:
    index = 0
    length = len(text)
    while True:
        while index < length and text[index] in _XML_SPACE:
            index += 1
        if text.startswith("<!--", index):
            close, label, start = "-->", "comment", 4
        elif text.startswith("<?xml", index):
            close, label, start = "?>", "xml declaration", 5
        elif text.startswith("<?", index):
            close, label, start = "?>", "processing instruction", 2
        else:
            return text[index:]
        end = text.find(close, index + start)
        if end == -1:
            raise Unreadable(f"unfinished {label}")
        index = end + len(close)


def _bot_check_tag(head: str) -> bool:
    if not head.startswith("<"):
        return False
    rest = head[1:]
    return any(
        rest.startswith(tag) and rest[len(tag) : len(tag) + 1] in _BOT_CHECK_AFTER
        for tag in _BOT_CHECK_TAGS
    )


def parse_feed(text: str, *, allow_empty: bool = False) -> Parsed:
    body = _skip_preamble(text)
    head = body[:16].lower()
    if head.startswith("<!doctype html") or _bot_check_tag(head):
        raise BotCheck("page checks the visitor")
    if not body.startswith("<rss"):
        raise Unreadable("feed does not start with rss")
    try:
        root = ET.fromstring(body.translate(_XML_STRIP))  # noqa: S314
    except ET.ParseError as exc:
        raise Unreadable(f"feed is not valid XML: {exc}") from None
    items = list(root.iter("item"))
    if not items:
        if allow_empty and root.find("channel") is not None:
            return Parsed([], [])
        raise Unreadable("feed has no items")
    deals: list[Deal] = []
    skipped = _Skipped()
    seen: dict[int, str] = {}
    for item in items:
        try:
            deal = _read_feed_item(item)
        except _Skip as exc:
            skipped.add(exc.reason, exc.thread_id)
            continue
        previous = seen.get(deal.thread_id)
        if previous is not None:
            if previous != deal.link:
                skipped.add("duplicate id", deal.thread_id)
            continue
        seen[deal.thread_id] = deal.link
        deals.append(deal)
    skipped.check(len(items))
    return Parsed(deals, skipped.items)


def _coerce_thread_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        value = int(value)
    # SQLite integers end at 2**63
    return value if isinstance(value, int) and 0 < value < 2**63 else None


def _page_link(thread: dict[str, Any], thread_id: int) -> str | None:
    slug = thread.get("titleSlug")
    if isinstance(slug, str) and _SLUG.fullmatch(slug):
        return f"{Config.BASE_URL}/promocje/{slug}-{thread_id}"
    shareable = thread.get("shareableLink")
    if isinstance(shareable, str):
        return _valid_url(shareable, strip_tail=False)
    return None


def _from_epoch(value: int | float) -> datetime.datetime | None:
    try:
        if not math.isfinite(value) or value <= 0:
            return None
        return datetime.datetime.fromtimestamp(value, tz=datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _page_timestamp(value: Any) -> datetime.datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _from_epoch(value)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        number = float(raw)
    except ValueError:
        pass
    else:
        return _from_epoch(number)
    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            number = float(raw)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def _page_price(value: Any, *, zero_is_none: bool = False) -> float | None:
    number = _number(value)
    if number is None or number < 0:
        return None
    if zero_is_none and number == 0:
        return None
    return number


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.translate(_SURROGATES).strip()
    return text or None


def _page_picture(thread: dict[str, Any]) -> str | None:
    image = thread.get("mainImage")
    if not isinstance(image, dict):
        return None
    path = image.get("path")
    name = image.get("name")
    if not isinstance(path, str) or not path.strip():
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    ext_raw = image.get("ext")
    ext = ext_raw.strip() if isinstance(ext_raw, str) and ext_raw.strip() else "jpg"
    path_text = path.strip()
    name_text = name.strip()
    return (
        f"https://static.pepper.pl/{path_text}/{name_text}"
        f"/re/600x600/qt/80/{name_text}.{ext}"
    ).translate(_SURROGATES)


def _read_page_thread(thread: dict[str, Any]) -> Deal:
    thread_id = _coerce_thread_id(thread.get("threadId"))
    if thread_id is None:
        raise _Skip("no thread id")
    try:
        raw_title = thread.get("title")
        if not isinstance(raw_title, str):
            raise _Skip("no title", thread_id)
        title = _collapse(raw_title)
        if not title:
            raise _Skip("no title", thread_id)
        link = _page_link(thread, thread_id)
        if link is None:
            raise _Skip("no link", thread_id)
        posted_at = _page_timestamp(thread.get("publishedAt"))
        if posted_at is None:
            raise _Skip("no posting time", thread_id)
        temperature = _number(thread.get("temperature"))
        if temperature is None:
            raise _Skip("no temperature", thread_id)
        merchant_data = thread.get("merchant")
        merchant = (
            _optional_text(merchant_data.get("merchantName"))
            if isinstance(merchant_data, dict)
            else None
        )
        group_data = thread.get("mainGroup")
        category = (
            _optional_text(group_data.get("threadGroupName"))
            if isinstance(group_data, dict)
            else None
        )
        raw_description = thread.get("listCardDescription")
        description = (
            _html_text(raw_description)[:_DESCRIPTION_LIMIT]
            if isinstance(raw_description, str)
            else ""
        )
        status = thread.get("status")
        expired = bool(
            thread.get("isExpired")
            or thread.get("isArchived")
            or (isinstance(status, str) and status.lower() in _TERMINAL_STATUSES)
        )
        return Deal(
            thread_id=thread_id,
            title=title,
            link=link,
            posted_at=posted_at,
            price=_page_price(thread.get("price")),
            previous_price=_page_price(thread.get("nextBestPrice"), zero_is_none=True),
            merchant=merchant,
            description=description,
            picture=_page_picture(thread),
            category=category,
            temperature=temperature,
            expired=expired,
            voucher_code=_optional_text(thread.get("voucherCode")),
        )
    except _Skip:
        raise
    except Exception:
        raise _Skip("unreadable item", thread_id) from None


def parse_page(html: str) -> Parsed:
    tree = HTMLParser(html)
    elements = tree.css("[data-vue3]")
    if not elements:
        title_node = tree.css_first("title")
        title = title_node.text() if title_node is not None else ""
        if "pepper" in title.lower():
            raise Unreadable("page without components")
        raise BotCheck("page checks the visitor")
    deals: list[Deal] = []
    skipped = _Skipped()
    seen: dict[int, str] = {}
    total = 0
    broken = False
    unknown: list[str] = []
    for element in elements:
        raw = element.attributes.get("data-vue3") or ""
        payload: Any
        try:
            payload = json.loads(raw)
        except Exception:
            if DEAL_COMPONENT in raw:
                total += 1
                skipped.add("no thread data")
            else:
                broken = True
            continue
        name_value = payload.get("name") if isinstance(payload, dict) else None
        if not isinstance(name_value, str):
            if DEAL_COMPONENT in raw:
                total += 1
                skipped.add("no thread data")
            else:
                broken = True
            continue
        name = name_value
        if name == DEAL_COMPONENT:
            total += 1
            props = payload.get("props")
            thread = props.get("thread") if isinstance(props, dict) else None
            if not isinstance(thread, dict):
                skipped.add("no thread data")
                continue
            try:
                deal = _read_page_thread(thread)
            except _Skip as exc:
                skipped.add(exc.reason, exc.thread_id)
                continue
            previous = seen.get(deal.thread_id)
            if previous is not None:
                if previous != deal.link:
                    skipped.add("duplicate id", deal.thread_id)
                continue
            seen[deal.thread_id] = deal.link
            deals.append(deal)
            continue
        if name not in EMPTY_PAGE and name not in unknown:
            unknown.append(name)
    if total:
        skipped.check(total)
        return Parsed(deals, skipped.items)
    if not broken and not unknown and tree.css_first("article") is None:
        return Parsed([], [])
    if unknown:
        detail = ", ".join(unknown[:5])
    elif broken:
        detail = "broken component"
    else:
        detail = "article without deals"
    raise Unreadable(f"new layout: {detail}")
