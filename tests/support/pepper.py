from __future__ import annotations

import asyncio
import copy
import datetime
import email.utils
import html
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn
from xml.sax.saxutils import escape as xml_escape

import aiohttp
from aiohttp.helpers import sentinel
from selectolax.parser import HTMLParser
from yarl import URL

from .clock import local

if TYPE_CHECKING:
    from .sim import Sim

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "group-page.html"
PAGE_SIZE = 30
FILLER_IDS = range(1300001, 1300031)
_FEED_CATEGORY = {
    "podzespoly-komputerowe": "Elektronika",
    "elektronika": "Elektronika",
    "bilety-lotnicze": "Podróże",
    "gry": "Gaming",
}
_VOUCHER_IMAGE = "https://www.pepper.pl/assets/img/default-voucher_ee5e5.svg"
_TIMEOUT_STEP = 60.0
_TIMEOUT_STEPS = 2000
_RSS_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" '
    'xmlns:wfw="http://wellformedweb.org/CommentAPI/" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:atom="http://www.w3.org/2005/Atom" '
    'xmlns:sy="http://purl.org/rss/1.0/modules/syndication/" '
    'xmlns:slash="http://purl.org/rss/1.0/modules/slash/" '
    'xmlns:media="http://search.yahoo.com/mrss/" '
    'xmlns:pepper="http://www.pepper.com/rss" version="2.0">'
    "<channel><title>Pepper.pl</title><description/>"
    "<link>https://www.pepper.pl</link>"
    '<atom:link href="https://www.pepper.pl/rss/wszystkie" rel="self" '
    'type="application/rss+xml"/>'
)
_POLISH = str.maketrans(
    {
        "ą": "a",
        "ć": "c",
        "ę": "e",
        "ł": "l",
        "ń": "n",
        "ó": "o",
        "ś": "s",
        "ź": "z",
        "ż": "z",
    }
)


def group_page() -> str:
    return FIXTURE.read_text("utf-8")


def _slugify(text: str) -> str:
    lowered = text.lower().translate(_POLISH)
    ascii_text = unicodedata.normalize("NFKD", lowered).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")


def _group_name(slug: str) -> str:
    return slug.replace("-", " ").capitalize()


def _load_template() -> dict[str, Any]:
    tree = HTMLParser(group_page())
    for element in tree.css("[data-vue3]"):
        raw = element.attributes.get("data-vue3") or ""
        if "ThreadMainListItemNormalizer" not in raw:
            continue
        vue = json.loads(raw)
        thread: dict[str, Any] = vue["props"]["thread"]
        return thread
    raise RuntimeError("fixture has no thread template")


TEMPLATE = _load_template()


@dataclass
class Deal:
    id: int
    title: str
    temperature: float = 120
    price: float | int | None = 99.99
    published: str | None = None
    groups: tuple[str, ...] = ("podzespoly-komputerowe",)
    slug: str | None = None
    patch: dict[str, Any] = field(default_factory=dict)
    expired: bool = False
    category: str | None = None
    description: str = "Opis okazji"
    merchant: str | None = "x-kom"
    feed_from: str | None = None
    feed_patch: dict[str, Any] = field(default_factory=dict)
    voucher: bool = False
    discount: str | None = None

    @property
    def slug_value(self) -> str:
        return self.slug if self.slug is not None else _slugify(self.title)

    @property
    def url(self) -> str:
        section = "kupony" if self.voucher else "promocje"
        return f"https://www.pepper.pl/{section}/{self.slug_value}-{self.id}"

    @property
    def feed_category(self) -> str:
        if self.category is not None:
            return self.category
        group = self.groups[0] if self.groups else ""
        return _FEED_CATEGORY.get(group, "Dom i mieszkanie")


@dataclass
class Request:
    at: datetime.datetime
    path_qs: str
    status: int


@dataclass
class _Fault:
    kind: str
    path: str
    status: int = 200
    body: str = ""
    exclude: str | None = None
    retry_after: int | None = None
    content_type: str = "text/html; charset=utf-8"


class FakePepper:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.deals: list[Deal] = []
        # the real feed is never empty; these fill it up and never appear on pages
        self.filler = [
            Deal(
                deal_id,
                f"Kubek numer {deal_id - FILLER_IDS[0]}",
                groups=(),
                category="Dom i mieszkanie",
            )
            for deal_id in FILLER_IDS
        ]
        self.requests: list[Request] = []
        self.thread_filters: list[Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.feed_filters: list[Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.extra_components: list[str] = []
        self.first_boot: datetime.datetime | None = None
        self._faults: list[_Fault] = []

    def add(self, *deals: Deal) -> None:
        self.deals.extend(deals)

    def remove(self, *deals: Deal) -> None:
        ids = {deal.id for deal in deals}
        self.deals = [deal for deal in self.deals if deal.id not in ids]

    def fail(
        self,
        status: int,
        path: str = "/",
        *,
        exclude: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        self._faults.append(
            _Fault("fail", path, status=status, exclude=exclude, retry_after=retry_after)
        )

    def timeout(self, path: str = "/", *, exclude: str | None = None) -> None:
        self._faults.append(_Fault("timeout", path, exclude=exclude))

    def replace(
        self,
        html_text: str,
        path: str = "/",
        *,
        exclude: str | None = None,
        content_type: str = "text/html; charset=utf-8",
    ) -> None:
        self._faults.append(
            _Fault("replace", path, body=html_text, exclude=exclude, content_type=content_type)
        )

    def heal(self) -> None:
        self._faults.clear()

    def _published_at(self, deal: Deal) -> datetime.datetime:
        if deal.published is not None:
            return local(deal.published)
        base = self.first_boot or self.sim.now
        if deal.id in FILLER_IDS:
            return base - datetime.timedelta(days=30, minutes=deal.id - FILLER_IDS[0])
        return base - datetime.timedelta(hours=1)

    def _visible(self) -> list[Deal]:
        now = self.sim.now.timestamp()
        return [deal for deal in self.deals if self._published_at(deal).timestamp() <= now]

    def _thread(self, deal: Deal) -> dict[str, Any]:
        thread: dict[str, Any] = copy.deepcopy(TEMPLATE)
        group = deal.groups[0] if deal.groups else ""
        image = thread.get("mainImage")
        image_data = dict(image) if isinstance(image, dict) else {}
        image_data["name"] = f"{deal.id}_1"
        thread.update(
            {
                "threadId": str(deal.id),
                "title": deal.title,
                "titleSlug": deal.slug_value,
                "temperature": deal.temperature,
                "price": deal.price,
                "publishedAt": int(self._published_at(deal).timestamp()),
                "isExpired": deal.expired,
                "shareableLink": f"https://www.pepper.pl/share-deal/{deal.id}",
                "mainGroup": {
                    "threadGroupName": _group_name(group),
                    "threadGroupUrlName": group,
                },
                "mainImage": image_data,
            }
        )
        thread.update(deal.patch)
        for filter_fn in list(self.thread_filters):
            result = filter_fn(thread)
            if result is not None:
                thread = result
        return thread

    def _vue_element(self, raw: str) -> str:
        encoded = html.escape(raw, quote=True)
        return f"<div class=\"js-vue3\" data-vue3='{encoded}'></div>"

    def _vue_div(self, payload: dict[str, Any]) -> str:
        return self._vue_element(json.dumps(payload, ensure_ascii=True))

    def _page_html(self, deals: list[Deal], page: int) -> str:
        start = (page - 1) * PAGE_SIZE
        selected = deals[start : start + PAGE_SIZE]
        parts = [
            "<!DOCTYPE html>",
            '<html lang="pl"><head><title>Pepper.pl</title></head><body>',
            self._vue_div({"name": "TagsCarousel", "props": {}}),
        ]
        for raw in self.extra_components:
            parts.append(self._vue_element(raw))
        for deal in selected:
            vue = {"name": "ThreadMainListItemNormalizer", "props": {"thread": self._thread(deal)}}
            parts.append(self._vue_div(vue))
            parts.append(self._vue_div({"name": "ThreadListCardDeal", "props": {}}))
        parts.append("</body></html>")
        return "\n".join(parts) + "\n"

    def _page_number(self, url: URL) -> int:
        raw = url.query.get("page")
        if raw is None:
            return 1
        try:
            page = int(raw)
        except ValueError:
            return 1
        return max(1, page)

    def _format_feed_price(self, price: float | int) -> str | None:
        value = float(price)
        if value == 0:
            return None
        if value.is_integer():
            return f"{int(value):,}".replace(",", " ") + "zł"
        return f"{value:,.2f}".replace(",", " ").replace(".", ",") + "zł"

    def _feed_price_text(self, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return self._format_feed_price(value)

    def _feed_image_url(self, deal: Deal) -> str:
        if deal.voucher:
            return _VOUCHER_IMAGE
        return (
            f"https://static.pepper.pl/threads/raw/AAAAA/{deal.id}_1/"
            f"re/150x150/qt/55/{deal.id}_1.jpg"
        )

    def _feed_link(self, deal: Deal) -> str:
        return (
            f"{deal.url}?utm_source=rss&utm_medium=rss&utm_campaign=all"
            f"&utm_content={deal.slug_value}-{deal.id}"
        )

    def _feed_description(self, deal: Deal, price: str | None, image: str) -> str:
        strong = " - ".join(part for part in (price, deal.merchant) if part)
        prefix = f"<strong>{strong}</strong><br />" if strong else ""
        return f'{prefix}<img src="{image}" width="100" height="100"/><br />{deal.description}'

    def _feed_item(self, deal: Deal) -> dict[str, Any]:
        price = self._feed_price_text(deal.price)
        image = self._feed_image_url(deal)
        item: dict[str, Any] = {
            "category": deal.feed_category,
            "merchant": deal.merchant,
            "price": price,
            "discount": deal.discount,
            "image": image,
            "title": deal.title,
            "description": self._feed_description(deal, price, image),
            "link": self._feed_link(deal),
            "pubDate": email.utils.format_datetime(self._published_at(deal)),
            "guid": deal.url,
        }
        item.update(deal.feed_patch)
        for filter_fn in list(self.feed_filters):
            result = filter_fn(item)
            if result is not None:
                item = result
        return item

    def _xml_attr(self, value: str) -> str:
        return xml_escape(value, {'"': "&quot;"})

    def _cdata(self, value: str) -> str:
        return value.replace("]]>", "]]]]><![CDATA[>")

    def _rss_item(self, item: dict[str, Any]) -> str:
        parts = ["<item>"]
        category = item.get("category")
        if category is not None:
            parts.append(f"<category><![CDATA[{self._cdata(str(category))}]]></category>")
        merchant = item.get("merchant")
        price = self._feed_price_text(item.get("price"))
        discount = item.get("discount")
        merchant_attr = f' name="{self._xml_attr(str(merchant))}"' if merchant is not None else ""
        price_attr = f' price="{self._xml_attr(price)}"' if price is not None else ""
        discount_attr = (
            f' discount="{self._xml_attr(str(discount))}"' if discount is not None else ""
        )
        if merchant_attr or price_attr or discount_attr:
            parts.append(f"<pepper:merchant{merchant_attr}{price_attr}{discount_attr}/>")
        image = item.get("image")
        if image is not None:
            image_url = self._xml_attr(str(image))
            parts.append(
                f'<media:content medium="image" url="{image_url}" width="100" height="100"/>'
            )
            parts.append(f'<media:thumbnail url="{image_url}" width="100" height="100"/>')
        title = item.get("title")
        if title is not None:
            parts.append(f"<title><![CDATA[{self._cdata(str(title))}]]></title>")
        description = item.get("description")
        if description is not None:
            parts.append(f"<description><![CDATA[{self._cdata(str(description))}]]></description>")
        link = item.get("link")
        if link is not None:
            parts.append(f"<link>{xml_escape(str(link))}</link>")
        pub_date = item.get("pubDate")
        if pub_date is not None:
            parts.append(f"<pubDate>{xml_escape(str(pub_date))}</pubDate>")
        guid = item.get("guid")
        if guid is not None:
            parts.append(f"<guid>{xml_escape(str(guid))}</guid>")
        parts.append("</item>")
        return "".join(parts)

    def _rss(self) -> str:
        now = self.sim.now.timestamp()
        feed_deals = [
            deal
            for deal in self.deals
            if self._published_at(deal).timestamp() <= now
            and (deal.feed_from is None or local(deal.feed_from).timestamp() <= now)
        ]
        feed_deals.sort(
            key=lambda deal: (self._published_at(deal).timestamp(), deal.id),
            reverse=True,
        )
        listed = (feed_deals + self.filler)[:PAGE_SIZE]
        items = [self._rss_item(self._feed_item(deal)) for deal in listed]
        return _RSS_HEADER + "\n".join(items) + "</channel></rss>\n"

    def _group_rss(self, slug: str) -> str | None:
        if not any(slug in deal.groups for deal in self.deals):
            return None
        deals = [deal for deal in self._visible() if slug in deal.groups]
        deals.sort(
            key=lambda deal: (self._published_at(deal).timestamp(), deal.id),
            reverse=True,
        )
        items = [self._rss_item(self._feed_item(deal)) for deal in deals[:PAGE_SIZE]]
        return _RSS_HEADER + "\n".join(items) + "</channel></rss>\n"

    def _match_fault(self, path: str) -> _Fault | None:
        for fault in reversed(self._faults):
            if fault.exclude is not None and path.startswith(fault.exclude):
                continue
            if fault.path == "/" or path.startswith(fault.path):
                return fault
        return None

    def _record(self, url: URL, status: int) -> None:
        self.requests.append(Request(self.sim.now, url.path_qs, status))

    def _content_headers(self, content_type: str) -> dict[str, str]:
        return {"Content-Type": content_type}

    async def _timeout_error(
        self, session: aiohttp.ClientSession, timeout: Any, fault: _Fault
    ) -> NoReturn:
        if timeout is sentinel:
            effective: aiohttp.ClientTimeout | None = session.timeout
        elif timeout is None:
            effective = None
        elif isinstance(timeout, aiohttp.ClientTimeout):
            effective = timeout
        else:
            effective = aiohttp.ClientTimeout(total=float(timeout))
        total = effective.total if effective is not None else None
        sock_read = effective.sock_read if effective is not None else None
        if total == 0:
            total = None
        if sock_read == 0:
            sock_read = None
        if total is None and sock_read is None:
            steps = 0
            while fault in self._faults and steps < _TIMEOUT_STEPS:
                await asyncio.sleep(_TIMEOUT_STEP)
                steps += 1
            raise aiohttp.ServerDisconnectedError()
        if sock_read is not None and (total is None or sock_read < total):
            await asyncio.sleep(sock_read)
            raise aiohttp.SocketTimeoutError("Timeout on reading data from socket")
        assert total is not None
        await asyncio.sleep(total)
        raise asyncio.TimeoutError()

    async def handle(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: URL,
        timeout: Any = sentinel,
    ) -> tuple[int, bytes, dict[str, str]]:
        path = url.path
        fault = self._match_fault(path)
        if fault is not None:
            if fault.kind == "timeout":
                self._record(url, 0)
                await self._timeout_error(session, timeout, fault)
            if fault.kind == "replace":
                self._record(url, 200)
                return (
                    200,
                    fault.body.encode("utf-8"),
                    self._content_headers(fault.content_type),
                )
            self._record(url, fault.status)
            headers = self._content_headers("text/html; charset=utf-8")
            if fault.retry_after is not None:
                headers["Retry-After"] = str(fault.retry_after)
            body = f"<html><body>HTTP {fault.status}</body></html>"
            return fault.status, body.encode("utf-8"), headers

        if method != "GET":
            self._record(url, 404)
            return (
                404,
                b"<html><body>Not Found</body></html>",
                self._content_headers("text/html; charset=utf-8"),
            )

        if path == "/":
            deals = sorted(self._visible(), key=lambda d: d.temperature, reverse=True)
            body = self._page_html(deals, self._page_number(url))
            self._record(url, 200)
            return (
                200,
                body.encode("utf-8"),
                self._content_headers("text/html; charset=utf-8"),
            )

        if path.startswith("/rss/grupa/"):
            slug = path[len("/rss/grupa/") :].strip("/")
            group_body = self._group_rss(slug)
            if group_body is None:
                self._record(url, 404)
                return (
                    404,
                    b"<html><body>Not Found</body></html>",
                    self._content_headers("text/html; charset=utf-8"),
                )
            self._record(url, 200)
            return 200, group_body.encode("utf-8"), self._content_headers(
                "text/xml; charset=utf-8"
            )

        if path == "/search":
            query = url.query.get("q", "")
            words = query.lower().split()
            matching_deals = [
                deal
                for deal in self._visible()
                if all(word in deal.title.lower() for word in words)
            ]
            matching_deals.sort(
                key=lambda deal: (self._published_at(deal).timestamp(), deal.id),
                reverse=True,
            )
            body = self._page_html(matching_deals, self._page_number(url))
            self._record(url, 200)
            return (
                200,
                body.encode("utf-8"),
                self._content_headers("text/html; charset=utf-8"),
            )

        if path == "/rss/nowe":
            self._record(url, 301)
            target = "https://www.pepper.pl/rss/wszystkie"
            headers = self._content_headers("text/html; charset=utf-8")
            headers["Location"] = target
            body = f'<html><body>Moved to <a href="{target}">{target}</a></body></html>'
            return 301, body.encode("utf-8"), headers

        if path == "/rss/wszystkie":
            body = self._rss()
            self._record(url, 200)
            return 200, body.encode("utf-8"), self._content_headers("text/xml; charset=utf-8")

        self._record(url, 404)
        return (
            404,
            b"<html><body>Not Found</body></html>",
            self._content_headers("text/html; charset=utf-8"),
        )
