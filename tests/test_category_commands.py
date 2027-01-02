from __future__ import annotations

import logging
from typing import Any

import pytest
from support.clock import local
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, says_blocked_since

from utils.deal import Deal as StoredDeal
from utils.embeds import cut

SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
UNKNOWN_SLUG = "nie-ma-takiej-grupy"
CHANNEL = 1001
OTHER_CHANNEL = 1002
ADMIN = 2
MEMBER = 3
DAY = "2027-01-12"
NOW = f"{DAY} 09:00"


def boot(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(OTHER_CHANNEL)
    sim.env["FLIGHT_SCHEDULE_HOUR"] = "3"
    sim.boot(NOW)
    # the digest reads the group of the flight digest between runs, before any command
    sim.run_for(seconds=6)


def group_deal(
    number: int,
    *,
    title: str | None = None,
    temperature: float = 300,
    price: float | None = 99.99,
    expired: bool = False,
) -> Deal:
    return Deal(
        id=1400000 + number,
        title=title or f"Okazja numer {number}",
        published=f"{DAY} 07:00",
        temperature=temperature,
        price=price,
        groups=(SLUG,),
        expired=expired,
    )


def configs(sim: Sim) -> list[tuple[Any, ...]]:
    return sim.sql("SELECT * FROM category_configs ORDER BY id")


def group_requests(sim: Sim, slug: str = SLUG) -> list[Any]:
    return [
        request.at
        for request in sim.site.requests
        if request.path_qs == f"/rss/grupa/{slug}"
    ]


def said(sim: Sim, user: int, text: str, *, admin: bool = True) -> str:
    mark = len(sim.discord.messages)
    sim.say(user, text, admin=admin, channel=CHANNEL)
    return "\n".join(
        message.text for message in sim.discord.messages[mark:] if message.kind == "reply"
    )


def slashed(sim: Sim, user: int, command: str, *, admin: bool = True, **options: Any) -> str:
    mark = len(sim.discord.messages)
    require(
        sim.slash(user, command, admin=admin, channel=CHANNEL, **options),
        f"/{command} was not allowed for user {user}",
    )
    return "\n".join(
        message.text
        for message in sim.discord.messages[mark:]
        if message.kind == "interaction"
    )


def preview(sim: Sim, way: str, slug: str = SLUG) -> str:
    if way == "text":
        return said(sim, ADMIN, f"p preview:{slug}")
    return slashed(sim, ADMIN, "category preview", slug=slug)


@pytest.mark.parametrize(
    ("command", "options"),
    [
        pytest.param(
            "add",
            {"slug": SLUG, "frequency": "daily", "time": "09:00"},
            id="add",
        ),
        pytest.param("words", {"slug": SLUG, "words": "lampa"}, id="words"),
        pytest.param("remove", {"slug": SLUG}, id="remove"),
        pytest.param("trigger", {"slug": SLUG}, id="trigger"),
        pytest.param("pause", {"slug": SLUG}, id="pause"),
        pytest.param("resume", {"slug": SLUG}, id="resume"),
    ],
)
def test_member_is_refused_by_every_category_command(
    sim: Sim, command: str, options: dict[str, Any]
) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    add_schedule(sim, f"{SLUG} daily 23:00 <#{CHANNEL}>")
    before = configs(sim)
    require(before, "the schedule was not added before the member tried")
    mark = len(sim.logs)
    answer = slashed(sim, MEMBER, f"category {command}", admin=False, **options)
    assert "❌ Admin permission required." in answer, f"the member got {answer!r}"
    assert configs(sim) == before, f"the member changed category_configs to {configs(sim)}"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR, since=mark)]
    assert not errors, f"the bot logged errors: {errors}"


def test_unexpected_error_in_a_category_command_is_answered(sim: Sim) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    add_schedule(sim, f"{SLUG} daily 23:00 <#{CHANNEL}>")

    async def broken(guild_id: int, slug: str) -> dict[str, Any] | None:
        raise RuntimeError("boom")

    sim.monkeypatch.setattr(sim.bot.db, "get_category_by_slug", broken)
    mark = len(sim.logs)
    answer = slashed(sim, ADMIN, "category pause", slug=SLUG)
    assert "⚠️ Unexpected error." in answer, f"the admin got {answer!r}"
    records = sim.logged(logging.ERROR, since=mark)
    assert len(records) == 1, f"logged records were {[r.getMessage() for r in records]}"
    assert "boom" in records[0].getMessage(), f"the error says {records[0].getMessage()!r}"
    assert records[0].exc_info is not None, "the error was logged without a traceback"


class _DmMessage:
    def __init__(self) -> None:
        self.guild = None
        self.author = object()
        self.replies: list[tuple[str, float | None]] = []

    async def reply(self, content: str, *, delete_after: float | None = None) -> None:
        self.replies.append((content, delete_after))


def test_direct_message_list_is_refused(sim: Sim) -> None:
    boot(sim)
    message = _DmMessage()
    mark = len(sim.logs)
    sim.call(
        lambda bot: bot.get_cog("CategoriesCog").handle_cat_command(message, "cat list")
    )
    assert message.replies == [("❌ Admin only.", 10)], (
        f"the person got {message.replies}"
    )
    errors = [record.getMessage() for record in sim.logged(logging.ERROR, since=mark)]
    assert not errors, f"the bot logged errors: {errors}"


def test_member_text_command_is_refused_in_a_guild(sim: Sim) -> None:
    boot(sim)
    answer = said(sim, MEMBER, "p cat list", admin=False)
    assert answer == "❌ Admin only.", f"the member got {answer!r}"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_category_preview_shows_three_current_deals(sim: Sim, way: str) -> None:
    boot(sim)
    deals = [
        group_deal(1, title="Karta graficzna RTX", temperature=300),
        group_deal(2, title="Monitor Dell", temperature=150),
        group_deal(3, title="Dysk SSD", temperature=500),
        group_deal(4, title="Czwarta okazja", temperature=900),
    ]
    sim.site.add(*deals)
    answer = preview(sim, way)
    assert f"✅ Preview: {SLUG}" in answer, f"the bot answered {answer!r}"
    assert "Latest 3 deals:" in answer, f"the bot answered {answer!r}"
    for shown in (deals[3], deals[2], deals[1]):
        assert shown.title in answer, f"deal {shown.id} is missing from {answer!r}"
    assert deals[0].title not in answer, f"a fourth deal was shown in {answer!r}"
    assert "💰 99.99 zł" in answer, f"the price is missing from {answer!r}"
    assert "°" not in answer, f"the preview shows a temperature in {answer!r}"
    assert "🪐 x-kom" in answer, f"the merchant is missing from {answer!r}"
    footer = (
        f"Add with: p cat add:{SLUG} ..."
        if way == "text"
        else f"Add with: /category add {SLUG} ..."
    )
    assert footer in answer, f"the footer is missing from {answer!r}"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_category_preview_cuts_only_long_titles(sim: Sim, way: str) -> None:
    boot(sim)
    long_title = "Bardzo dlugi tytul okazji z wieloma slowami " * 2
    short_title = "Krotki tytul"
    sim.site.add(
        group_deal(1, title=long_title, temperature=300),
        group_deal(2, title=short_title, temperature=100),
    )
    answer = preview(sim, way)
    assert f"{long_title.strip()[:59]}…" in answer, (
        f"the long title was not cut to 60 characters in {answer!r}"
    )
    assert short_title in answer, f"the short title is missing from {answer!r}"
    assert f"{short_title}…" not in answer, f"the short title was cut in {answer!r}"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_category_preview_of_a_deal_without_temperature_or_price(
    sim: Sim, way: str
) -> None:
    boot(sim)

    async def group(slug: str, *, for_digest: bool = False) -> list[StoredDeal]:
        return [
            StoredDeal(
                thread_id=1400100,
                title="Tajemnicza okazja",
                link="https://www.pepper.pl/promocje/tajemnicza-okazja-1400100",
                posted_at=local(f"{DAY} 07:00"),
                price=None,
                temperature=None,
                merchant=None,
            )
        ]

    sim.monkeypatch.setattr(sim.bot.source, "group", group)
    answer = preview(sim, way)
    assert "Tajemnicza okazja" in answer, f"the bot answered {answer!r}"
    assert "price not given" in answer, f"the price is missing from {answer!r}"
    assert "None" not in answer, f"the bot answered {answer!r}"
    assert "0°" not in answer, f"the bot answered {answer!r}"
    assert "°" not in answer, f"an unknown temperature was shown in {answer!r}"
    assert "🪐" not in answer, f"an unknown merchant was shown in {answer!r}"


@pytest.mark.parametrize("way", ["text", "slash"])
@pytest.mark.parametrize("slug", [UNKNOWN_SLUG, "a" * 60])
def test_category_preview_of_an_unknown_group(sim: Sim, way: str, slug: str) -> None:
    boot(sim)
    answer = preview(sim, way, slug)
    assert answer == f"❌ **{slug[:50]}** not found on Pepper.pl", (
        f"the bot answered {answer!r}"
    )


@pytest.mark.parametrize("way", ["text", "slash"])
def test_category_preview_says_when_the_group_feeds_are_blocked(sim: Sim, way: str) -> None:
    boot(sim)
    sim.site.fail(403, "/rss/grupa")
    answer = preview(sim, way)
    asked = group_requests(sim)
    require(len(asked) == 1, f"the group feed was asked {len(asked)} times: {asked}")
    assert says_blocked_since(answer, asked[0]), f"the bot answered {answer!r}"
    assert f"**{SLUG}** cannot be checked now." in answer, f"the bot answered {answer!r}"
    assert "not found" not in answer, f"the bot answered {answer!r}"
    again = preview(sim, way)
    assert len(group_requests(sim)) == 1, "the blocked group feed was asked a second time"
    assert says_blocked_since(again, asked[0]), f"the bot answered {again!r}"


def test_text_add_takes_the_channel_only_from_the_guild(sim: Sim) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    refused = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#4242>")
    assert refused == "❌ Channel not found. Use #channel mention.", (
        f"the bot answered {refused!r}"
    )
    assert configs(sim) == [], "a category was created for a foreign channel"
    accepted = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{OTHER_CHANNEL}>")
    assert "✅ Added:" in accepted, f"the bot answered {accepted!r}"
    assert sim.sql("SELECT slug FROM category_configs") == [(SLUG,)]


@pytest.mark.parametrize(
    ("part", "example"),
    [
        pytest.param("min:abc", "p cat add:slug daily 09:00 #channel max:500", id="min_letters"),
        pytest.param("min:-5", "p cat add:slug daily 09:00 #channel max:500", id="min_negative"),
        pytest.param("max:-5", "max:500", id="max_negative"),
        pytest.param("min:nan", "p cat add:slug daily 09:00 #channel max:500", id="min_nan"),
        pytest.param("max:nan", "max:500", id="max_nan"),
        pytest.param("min:inf", "p cat add:slug daily 09:00 #channel max:500", id="min_inf"),
        pytest.param("max:inf", "max:500", id="max_inf"),
        pytest.param("min:1.5", "p cat add:slug daily 09:00 #channel max:500", id="min_decimal"),
        pytest.param("max:1e3", "max:500", id="max_exponent"),
        pytest.param("max:" + "x" * 40, "max:500", id="max_long"),
    ],
)
def test_text_add_refuses_unreadable_limits(sim: Sim, part: str, example: str) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    answer = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> {part}")
    expected = f"❌ Cannot read `{cut(part, 30)}`. Example: `{example}`"
    assert answer == expected, f"the bot answered {answer!r}"
    assert configs(sim) == [], f"a category was created: {configs(sim)}"


@pytest.mark.parametrize(
    ("written", "cap"),
    [
        pytest.param("max:1.299", 1299.0, id="dot_thousands"),
        pytest.param("max:1,299", 1299.0, id="comma_thousands"),
        pytest.param("max:99,99", 99.99, id="comma_decimal"),
        pytest.param("max:99.99", 99.99, id="dot_decimal"),
        pytest.param("max:500zł", 500.0, id="currency"),
    ],
)
def test_text_add_reads_max_like_the_alert_command(sim: Sim, written: str, cap: float) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    answer = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> {written}")
    assert "✅ Added:" in answer, f"the bot answered {answer!r}"
    stored = sim.sql("SELECT max_price FROM category_configs")
    assert stored == [(cap,)], f"stored {stored}, expected max_price {cap}"
    expected = f"💰 Max: {int(cap) if cap.is_integer() else cap} zł"
    assert expected in answer, f"the bot answered {answer!r}, expected {expected!r}"


@pytest.mark.parametrize(
    ("frequency", "extra", "refused"),
    [
        pytest.param("daily", "max:1 299", "299", id="split_amount"),
        pytest.param("daily", "299", "299", id="day_on_daily"),
        pytest.param("monthly", "32", "32", id="day_over_month"),
        pytest.param("daily", "extra", "extra", id="word"),
        pytest.param("daily", "x" * 40, "x" * 29 + "…", id="long"),
    ],
)
def test_text_add_refuses_a_part_it_does_not_know(
    sim: Sim, frequency: str, extra: str, refused: str
) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    if frequency == "monthly":
        answer = said(sim, ADMIN, f"p cat add:{SLUG} monthly 09:00 15 {extra} <#{CHANNEL}>")
    else:
        answer = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> {extra}")
    expected = (
        f"❌ Cannot read `{refused}`. "
        "Example: `p cat add:slug daily 09:00 #channel max:500`"
    )
    assert answer == expected, f"the bot answered {answer!r}"
    assert configs(sim) == [], f"a category was created: {configs(sim)}"


def test_text_add_accepts_a_monthly_day_and_a_late_channel(sim: Sim) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    answer = said(sim, ADMIN, f"p cat add:{SLUG} monthly 09:00 max:500 15 <#{CHANNEL}>")
    assert "✅ Added:" in answer, f"the bot answered {answer!r}"
    stored = sim.sql("SELECT schedule_type, schedule_date, max_price FROM category_configs")
    assert stored == [("monthly", 15, 500.0)], f"stored {stored}"
    assert "🌡️ Min" not in answer, f"the bot answered {answer!r}, expected no minimum"
    assert "💰 Max: 500 zł" in answer, f"the bot answered {answer!r}"


def test_text_add_answer_shows_the_limits(sim: Sim) -> None:
    boot(sim)
    sim.site.add(
        group_deal(1),
        Deal(
            id=1400002,
            title="Okazja numer 2",
            published=f"{DAY} 07:00",
            temperature=300,
            price=99.99,
            groups=("monitory",),
        ),
    )
    answer = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> max:500")
    assert "💰 Max: 500 zł" in answer, f"the bot answered {answer!r}"
    assert "Min" not in answer, f"the bot answered {answer!r}, expected no minimum"
    without = said(sim, ADMIN, f"p cat add:monitory daily 10:00 <#{CHANNEL}>")
    assert "✅ Added:" in without, f"the bot answered {without!r}"
    assert "Min:" not in without, f"the bot answered {without!r}, expected no limits"
    assert "Max:" not in without, f"the bot answered {without!r}, expected no limits"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_adding_a_digest_with_a_minimum_temperature_is_refused(sim: Sim, way: str) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    if way == "text":
        answer = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> min:100")
    else:
        answer = slashed(
            sim, ADMIN, "category add",
            slug=SLUG, frequency="daily", time="09:00", min_temp=100,
        )
    expected = "❌ Group feeds give no temperature, so a minimum cannot work. Leave it out."
    assert answer == expected, f"the bot answered {answer!r}"
    assert configs(sim) == [], f"a category was created: {configs(sim)}"


def test_a_max_price_of_zero_is_no_limit(sim: Sim) -> None:
    boot(sim)
    deal = group_deal(1, price=99.99)
    sim.site.add(deal)
    added = said(sim, ADMIN, f"p cat add:{SLUG} daily 10:00 <#{CHANNEL}> max:0")
    assert "✅ Added:" in added, f"the bot answered {added!r}"
    assert "Max" not in added, f"the bot answered {added!r}"
    listed = said(sim, ADMIN, "p cat list")
    assert "No filters" in listed, f"the list was {listed!r}"
    sim.run_until(f"{DAY} 10:10")
    assert sim.discord.delivered(deal, channel=CHANNEL), "the digest used 0 as a price cap"


def test_text_add_keeps_zero_and_decimal_limits(sim: Sim) -> None:
    boot(sim)
    sim.site.add(
        group_deal(1),
        Deal(
            id=1400002,
            title="Okazja numer 2",
            published=f"{DAY} 07:00",
            temperature=300,
            price=99.99,
            groups=("monitory",),
        ),
    )
    first = said(sim, ADMIN, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> min:0 max:0")
    assert "✅ Added:" in first, f"the bot answered {first!r}"
    second = said(
        sim, ADMIN,
        f"p cat add:monitory daily 10:00 <#{CHANNEL}> min:0 max:99.99",
    )
    assert "✅ Added:" in second, f"the bot answered {second!r}"
    assert sim.sql(
        "SELECT slug, min_temperature, max_price FROM category_configs ORDER BY id"
    ) == [(SLUG, 0, 0.0), ("monitory", 0, 99.99)]


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"max_price": -1.0}, id="negative_price"),
        pytest.param({"min_temp": -1}, id="negative_temp"),
        pytest.param({"max_price": -0.01, "min_temp": -5}, id="both_negative"),
    ],
)
def test_slash_category_add_refuses_negative_limits(
    sim: Sim, options: dict[str, Any]
) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    answer = slashed(
        sim, ADMIN, "category add",
        slug=SLUG, frequency="daily", time="09:00", **options,
    )
    assert answer == "❌ Prices and temperatures cannot be negative.", (
        f"the bot answered {answer!r}"
    )
    assert configs(sim) == [], f"a category was created: {configs(sim)}"


def test_slash_add_answers_with_the_stored_schedule_and_slug(sim: Sim) -> None:
    boot(sim)
    sim.site.add(group_deal(1))
    answer = slashed(
        sim, ADMIN, "category add",
        slug=" Podzespoly-Komputerowe ",
        frequency="Daily",
        time="09:00",
    )
    assert "💻 **podzespoly-komputerowe**" in answer, f"the bot answered {answer!r}"
    assert "Daily at 09:00" in answer, f"the bot answered {answer!r}"
    assert "Unknown schedule" not in answer, f"the bot answered {answer!r}"
    stored = sim.sql("SELECT slug FROM category_configs")
    assert stored == [(SLUG,)], f"stored {stored}"


def test_bilety_lotnicze_can_be_paused_resumed_and_removed(sim: Sim) -> None:
    sim.site.add(
        Deal(
            id=1400001,
            title="Lot do Rzymu",
            published=f"{DAY} 07:00",
            temperature=300,
            price=99.99,
            groups=(FLIGHT_SLUG,),
        )
    )
    boot(sim)
    added = slashed(
        sim, ADMIN, "category add",
        slug=FLIGHT_SLUG, frequency="daily", time="23:00",
    )
    assert "✅ Category Added!" in added, f"the bot answered {added!r}"
    assert sim.sql("SELECT slug, status FROM category_configs") == [(FLIGHT_SLUG, "active")]

    paused = slashed(sim, ADMIN, "category pause", slug=FLIGHT_SLUG)
    assert paused == f"⏸️ Paused: **{FLIGHT_SLUG}**", f"the bot answered {paused!r}"
    assert sim.sql(
        "SELECT status FROM category_configs WHERE slug = ?", FLIGHT_SLUG
    ) == [("paused",)]

    resumed = slashed(sim, ADMIN, "category resume", slug=FLIGHT_SLUG)
    assert resumed.startswith(f"▶️ Resumed: **{FLIGHT_SLUG}**"), f"the bot answered {resumed!r}"
    assert sim.sql(
        "SELECT status FROM category_configs WHERE slug = ?", FLIGHT_SLUG
    ) == [("active",)]

    removed = slashed(sim, ADMIN, "category remove", slug=FLIGHT_SLUG)
    assert removed == f"🗑️ Removed: **{FLIGHT_SLUG}**", f"the bot answered {removed!r}"
    assert configs(sim) == [], f"a category remained: {configs(sim)}"

    added_again = said(sim, ADMIN, f"p cat add:{FLIGHT_SLUG} daily 23:00 <#{CHANNEL}>")
    assert "✅ Added:" in added_again, f"the bot answered {added_again!r}"
    require(configs(sim), "the category was not added again")
    removed_text = said(sim, ADMIN, f"p cat rm:{FLIGHT_SLUG}")
    assert removed_text == f"🗑️ Removed: **{FLIGHT_SLUG}**", (
        f"the bot answered {removed_text!r}"
    )
    assert configs(sim) == [], f"a category remained: {configs(sim)}"


def test_pause_with_a_long_slug_is_answered(sim: Sim) -> None:
    boot(sim)
    slug = "a" * 1900
    mark = len(sim.logs)
    answer = said(sim, ADMIN, f"p cat pause:{slug}")
    expected = f"⚠️ **{slug[:99]}…** not found."
    assert answer == expected, f"the bot answered {answer!r}"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR, since=mark)]
    assert not errors, f"the bot logged errors: {errors}"


def test_category_group_is_guild_only(sim: Sim) -> None:
    boot(sim)
    [group] = [entry for entry in sim.discord.commands if entry.get("name") == "category"]
    assert group.get("dm_permission") is False, f"the group is {group}"


def test_trigger_says_when_the_digest_channel_is_missing(sim: Sim) -> None:
    boot(sim)

    async def add_category(bot: Any) -> None:
        await bot.db.add_category_config(
            guild_id=bot.guilds[0].id, slug=SLUG, channel_id=4242,
            schedule_type="daily", schedule_time="23:00",
        )

    sim.call(add_category)
    sim.discord.fail("fetch_channel", 404, 10003, "Unknown Channel")
    answer = said(sim, ADMIN, f"p cat run:{SLUG}")
    assert "⚠️ Channel not found." in answer, f"the bot answered {answer!r}"
