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
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import escape as xml_escape

import aiohttp
from selectolax.parser import HTMLParser
from yarl import URL

from .clock import WARSAW, local

if TYPE_CHECKING:
    from .sim import Sim

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "group-page.html"
PAGE_SIZE = 30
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

    @property
    def slug_value(self) -> str:
        return self.slug if self.slug is not None else _slugify(self.title)

    @property
    def url(self) -> str:
        return f"https://www.pepper.pl/promocje/{self.slug_value}-{self.id}"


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


class FakePepper:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.deals: list[Deal] = []
        self.requests: list[Request] = []
        self.thread_filters: list[Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.extra_components: list[str] = []
        self.first_boot: datetime.datetime | None = None
        self._faults: list[_Fault] = []

    def add(self, *deals: Deal) -> None:
        self.deals.extend(deals)

    def remove(self, *deals: Deal) -> None:
        ids = {deal.id for deal in deals}
        self.deals = [deal for deal in self.deals if deal.id not in ids]

    def fail(self, status: int, path: str = "/", *, exclude: str | None = None) -> None:
        self._faults.append(_Fault("fail", path, status=status, exclude=exclude))

    def timeout(self, path: str = "/", *, exclude: str | None = None) -> None:
        self._faults.append(_Fault("timeout", path, exclude=exclude))

    def replace(self, html_text: str, path: str = "/", *, exclude: str | None = None) -> None:
        self._faults.append(_Fault("replace", path, body=html_text, exclude=exclude))

    def heal(self) -> None:
        self._faults.clear()

    def _published_at(self, deal: Deal) -> datetime.datetime:
        if deal.published is not None:
            return local(deal.published)
        base = self.first_boot or self.sim.now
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

    def _format_price(self, price: Any) -> str:
        return f"{float(price):.2f}".replace(".", ",") + "zł"

    def _xml_attr(self, value: str) -> str:
        return xml_escape(value, {'"': "&quot;"})

    def _rss(self) -> str:
        visible = sorted(
            self._visible(),
            key=lambda deal: (self._published_at(deal).timestamp(), deal.id),
            reverse=True,
        )[:PAGE_SIZE]
        items: list[str] = []
        for deal in visible:
            thread = self._thread(deal)
            title = str(thread.get("title", deal.title))
            published_at = int(thread.get("publishedAt", int(self._published_at(deal).timestamp())))
            published = datetime.datetime.fromtimestamp(published_at, WARSAW)
            group_data = thread.get("mainGroup")
            group = (
                str(group_data.get("threadGroupName", "")) if isinstance(group_data, dict) else ""
            )
            merchant_data = thread.get("merchant")
            merchant = (
                str(merchant_data.get("merchantName", ""))
                if isinstance(merchant_data, dict)
                else ""
            )
            price = thread.get("price", deal.price)
            price_attr = (
                "" if price is None else f' price="{self._xml_attr(self._format_price(price))}"'
            )
            title_cdata = title.replace("]]>", "]]]]><![CDATA[>")
            link = f"{deal.url}?utm_source=rss&utm_medium=rss"
            items.append(
                "<item>"
                f"<title><![CDATA[{title_cdata}]]></title>"
                f"<link>{xml_escape(link)}</link>"
                f"<guid>{xml_escape(deal.url)}</guid>"
                f"<pubDate>{email.utils.format_datetime(published)}</pubDate>"
                f"<category>{xml_escape(group)}</category>"
                f'<pepper:merchant name="{self._xml_attr(merchant)}"{price_attr}/>'
                "</item>"
            )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<rss version="2.0" xmlns:pepper="https://pepper.pl/rss">'
            "<channel>"
            "<title>Pepper.pl</title>"
            "<link>https://www.pepper.pl/</link>"
            "<description>Najnowsze okazje</description>" + "".join(items) + "</channel></rss>"
        )

    def _match_fault(self, path: str) -> _Fault | None:
        for fault in reversed(self._faults):
            if fault.exclude is not None and path.startswith(fault.exclude):
                continue
            if fault.path == "/" or path.startswith(fault.path):
                return fault
        return None

    def _record(self, url: URL, status: int) -> None:
        self.requests.append(Request(self.sim.now, url.path_qs, status))

    def _timeout_seconds(
        self, session: aiohttp.ClientSession, timeout: aiohttp.ClientTimeout | float | None
    ) -> float:
        effective: aiohttp.ClientTimeout | float | None = (
            session.timeout if timeout is None else timeout
        )
        if effective is None:
            return 300.0
        if not isinstance(effective, aiohttp.ClientTimeout):
            effective = aiohttp.ClientTimeout(total=float(effective))
        limits = [value for value in (effective.total, effective.sock_read) if value is not None]
        return min(limits) if limits else 300.0

    async def handle(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: URL,
        timeout: aiohttp.ClientTimeout | float | None = None,
    ) -> tuple[int, bytes, str]:
        path = url.path
        fault = self._match_fault(path)
        if fault is not None:
            if fault.kind == "timeout":
                self._record(url, 0)
                await asyncio.sleep(self._timeout_seconds(session, timeout))
                raise aiohttp.ServerTimeoutError("pepper request timed out")
            if fault.kind == "replace":
                self._record(url, 200)
                return 200, fault.body.encode("utf-8"), "text/html; charset=utf-8"
            self._record(url, fault.status)
            body = f"<html><body>HTTP {fault.status}</body></html>"
            return fault.status, body.encode("utf-8"), "text/html; charset=utf-8"

        if method != "GET":
            self._record(url, 404)
            return 404, b"<html><body>Not Found</body></html>", "text/html; charset=utf-8"

        if path == "/":
            deals = sorted(self._visible(), key=lambda d: d.temperature, reverse=True)
            body = self._page_html(deals, self._page_number(url))
            self._record(url, 200)
            return 200, body.encode("utf-8"), "text/html; charset=utf-8"

        if path.startswith("/grupa/"):
            slug = path[len("/grupa/") :].strip("/")
            matching = [deal for deal in self.deals if slug in deal.groups]
            if not matching:
                self._record(url, 404)
                return 404, b"<html><body>Not Found</body></html>", "text/html; charset=utf-8"
            deals = sorted(self._visible(), key=lambda d: d.temperature, reverse=True)
            deals = [deal for deal in deals if slug in deal.groups]
            body = self._page_html(deals, self._page_number(url))
            self._record(url, 200)
            return 200, body.encode("utf-8"), "text/html; charset=utf-8"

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
            return 200, body.encode("utf-8"), "text/html; charset=utf-8"

        if path in ("/rss/nowe", "/rss/wszystkie"):
            body = self._rss()
            self._record(url, 200)
            return 200, body.encode("utf-8"), "application/rss+xml"

        self._record(url, 404)
        return 404, b"<html><body>Not Found</body></html>", "text/html; charset=utf-8"
