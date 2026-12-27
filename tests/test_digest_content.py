from __future__ import annotations

import datetime

import pytest

from utils.deal import Deal
from utils.digest_content import (
    Filters,
    choose,
    digest_embed,
    flight_embed,
    noted_outage,
    nothing_embed,
    page_note,
    refusal,
)
from utils.source import SourceUnavailable
from utils.words import DigestWords

UTC = datetime.timezone.utc
EIGHT = datetime.datetime(2027, 1, 12, 8, 0, tzinfo=UTC)
CATEGORY = {"slug": "lampy", "schedule_type": "daily", "schedule_time": "09:00"}
ANYTHING = Filters(0, None)
WORDS = DigestWords(("zasilacz",), ("laptop",))


def make_deal(
    number: int = 1,
    title: str = "Zasilacz",
    *,
    temperature: float | None = None,
    price: float | None = 10.0,
    hours: int = 0,
    expired: bool | None = None,
    merchant: str | None = "x-kom",
) -> Deal:
    return Deal(
        thread_id=1400000 + number,
        title=title,
        link=f"https://www.pepper.pl/promocje/okazja-{1400000 + number}",
        posted_at=EIGHT + datetime.timedelta(hours=hours),
        price=price,
        merchant=merchant,
        temperature=temperature,
        expired=expired,
    )


@pytest.mark.parametrize(
    ("filters", "deal", "expected"),
    [
        pytest.param(ANYTHING, make_deal(price=None), None, id="no_filters"),
        pytest.param(ANYTHING, make_deal(temperature=-20), None, id="no_minimum_and_cold"),
        pytest.param(
            Filters(100, None),
            make_deal(),
            "temperature unknown, the digest wants at least 100°",
            id="unknown_temperature",
        ),
        pytest.param(
            Filters(100, None),
            make_deal(temperature=50),
            "temperature 50° is under the minimum of 100°",
            id="cold",
        ),
        pytest.param(Filters(100, None), make_deal(temperature=100), None, id="just_warm"),
        pytest.param(
            Filters(0, 100),
            make_deal(price=150),
            "price 150 zł is over the cap of 100 zł",
            id="expensive",
        ),
        pytest.param(
            Filters(0, 100),
            make_deal(price=None),
            "no price given and the digest has a cap of 100 zł",
            id="unpriced",
        ),
        pytest.param(
            Filters(0, 100), make_deal(title="Zasilacz za darmo", price=None), None, id="free"
        ),
        pytest.param(Filters(0, 100), make_deal(price=100), None, id="at_the_cap"),
    ],
)
def test_refusal(filters: Filters, deal: Deal, expected: str | None) -> None:
    assert refusal(filters, deal) == expected


@pytest.mark.parametrize("cap", [0, 0.0, None])
def test_stored_cap_of_zero_is_no_cap(cap: float | None) -> None:
    config = {"min_temperature": None, "max_price": cap}
    assert Filters.stored(config) == Filters(0, None)
    assert Filters.stored({"min_temperature": 50, "max_price": 99.5}) == Filters(50, 99.5)


def test_choose_takes_the_whole_page_and_matching_feed_deals() -> None:
    page = [make_deal(1, "Monitor", temperature=5)]
    feed = [make_deal(2), make_deal(3, "Zasilacz do laptopa"), make_deal(4, "Kubek")]
    choice = choose(page, feed, WORDS, ANYTHING)
    assert [deal.thread_id for deal in choice.deals] == [1400001, 1400002]
    assert choice.refused == [], "deals that match no words are not candidates"


def test_choose_without_words_ignores_the_feed() -> None:
    choice = choose([make_deal(1)], [make_deal(2)], None, ANYTHING)
    assert [deal.thread_id for deal in choice.deals] == [1400001]


def test_choose_prefers_the_page_for_a_deal_on_both() -> None:
    warm = make_deal(1, temperature=150)
    choice = choose([warm], [make_deal(1)], WORDS, Filters(100, None))
    assert choice.deals == [warm]
    assert choice.refused == []


def test_choose_refuses_an_expired_page_deal_the_feed_still_shows() -> None:
    expired = make_deal(1, expired=True, temperature=500)
    choice = choose([expired], [make_deal(1)], WORDS, ANYTHING)
    assert choice.deals == []
    assert choice.refused == [(expired, "expired")]


def test_choose_orders_by_temperature_then_newest() -> None:
    page = [
        make_deal(1, temperature=0, hours=1),
        make_deal(2, temperature=300, hours=1),
        make_deal(3, temperature=300, hours=2),
        make_deal(4, temperature=-5, hours=9),
    ]
    feed = [make_deal(5, hours=3), make_deal(6, hours=4)]
    choice = choose(page, feed, WORDS, ANYTHING)
    assert [deal.thread_id - 1400000 for deal in choice.deals] == [3, 2, 1, 4, 6, 5]


def test_embed_of_a_warm_deal() -> None:
    embed = digest_embed(CATEGORY, [make_deal(temperature=120.7), make_deal(2)])
    assert embed.title == "📂 lampy"
    assert embed.description == "Found **2** new deals. Hottest:"
    assert embed.fields[0].name == "1. Zasilacz"
    assert embed.fields[0].value == (
        "💰 **10 zł** | 🔥 120° | 🪐 x-kom\n"
        "[🔗 View deal](https://www.pepper.pl/promocje/okazja-1400001)"
    )
    assert "°" not in str(embed.fields[1].value)


def test_embed_of_a_deal_with_nothing_known() -> None:
    embed = digest_embed(CATEGORY, [make_deal(price=None, merchant=None)], "Uwaga.")
    assert embed.description == "Found **1** new deal.\nUwaga."
    assert str(embed.fields[0].value).startswith("💰 **price not given**\n")


def test_embed_shows_a_free_deal() -> None:
    value = str(digest_embed(CATEGORY, [make_deal(price=0.0)]).fields[0].value)
    assert value.startswith("💰 **za darmo**"), value


@pytest.mark.parametrize(("length", "shown"), [(80, "a" * 80), (81, "a" * 80 + "…")])
def test_embed_marks_only_a_cut_title(length: int, shown: str) -> None:
    [field] = digest_embed(CATEGORY, [make_deal(title="a" * length)]).fields
    assert field.name == f"1. {shown}"


def test_embed_keeps_the_limits_of_discord() -> None:
    deals = []
    for number in range(10):
        title = "Zasilacz " * 200
        slug = title.strip().replace(" ", "-")
        deals.append(
            Deal(
                1400000 + number,
                title,
                f"https://www.pepper.pl/promocje/{slug}-{1400000 + number}",
                EIGHT,
                merchant="m" * 2000,
            )
        )
    embed = digest_embed(CATEGORY, deals, "Uwaga.")
    assert len(embed) <= 6000, f"the embed has {len(embed)} characters"
    for deal, field in zip(deals, embed.fields, strict=True):
        assert len(str(field.name)) <= 256
        assert len(str(field.value)) <= 1024
        assert str(deal.thread_id) in str(field.value)


def test_flight_embed() -> None:
    deals = [make_deal(temperature=120.7), make_deal(2, price=0.0, merchant=None)]
    embed = flight_embed(deals, "Uwaga.", 7)
    assert str(embed.title).startswith("✈️ Dzienny Raport Lotniczy - ")
    assert embed.description == "Znaleziono **2** okazji. Najlepsze:\nUwaga."
    assert embed.footer.text == "Pepper.pl Bot • Aktualizacja codzienna o 07:00"
    assert [field.value for field in embed.fields] == [
        "💰 **10 zł** | 🔥 120° | 🏪 x-kom\n"
        "[🔗 Zobacz okazję](https://www.pepper.pl/promocje/okazja-1400001)",
        "💰 **za darmo**\n[🔗 Zobacz okazję](https://www.pepper.pl/promocje/okazja-1400002)",
    ]


def test_flight_embed_without_temperature_or_hour() -> None:
    embed = flight_embed([make_deal(title="a" * 81)], None, None)
    assert embed.description == "Znaleziono **1** okazji."
    assert embed.footer.text == "Pepper.pl Bot"
    assert embed.fields[0].name == "1. " + "a" * 80 + "…"


def test_flight_title_has_no_none_and_the_report_names_the_hour() -> None:
    without_hour = flight_embed([], None, None)
    with_hour = flight_embed([], None, 7)
    assert "None" not in str(without_hour.title)
    assert str(with_hour.title) == str(without_hour.title)
    assert "07:00" in str(with_hour.footer.text)


@pytest.mark.parametrize("kind", ["category", "flights"])
def test_embed_shortens_a_long_link(kind: str) -> None:
    link = f"https://www.pepper.pl/promocje/{'a' * 900}-1400001"
    deal = Deal(1400001, "Lot", link, EIGHT)
    embed = digest_embed(CATEGORY, [deal]) if kind == "category" else flight_embed([deal], None, 8)
    assert "(https://www.pepper.pl/share-deal/1400001)" in str(embed.fields[0].value)


@pytest.mark.parametrize(
    ("problem", "expected"),
    [
        (
            "blocked",
            "⚠️ Group pages blocked since 2027-01-12 09:00: new deals come from the news "
            "feed, without temperature.",
        ),
        (
            "unreadable",
            "⚠️ Group pages unreadable since 2027-01-12 09:00: new deals come from the news "
            "feed, without temperature.",
        ),
        (
            "down",
            "⚠️ Group pages down since 2027-01-12 09:00: their deals follow when they answer.",
        ),
    ],
)
def test_page_note(problem: str, expected: str) -> None:
    exc = SourceUnavailable("group pages", problem, EIGHT)  # type: ignore[arg-type]
    note = page_note(exc)
    assert note == expected
    assert noted_outage(note) == f"Group pages {problem} since 2027-01-12 09:00"


@pytest.mark.parametrize("problem", ["blocked", "unreadable", "down"])
def test_page_note_without_the_feed(problem: str) -> None:
    exc = SourceUnavailable("group pages", problem, EIGHT)  # type: ignore[arg-type]
    note = page_note(exc, feed=False)
    if problem == "down":
        assert note == page_note(exc)
    else:
        assert note == (
            f"⚠️ Group pages {problem} since 2027-01-12 09:00: "
            "new deals of this group cannot be read."
        )
        assert noted_outage(note) == f"Group pages {problem} since 2027-01-12 09:00"


def test_nothing_embed_names_the_outage_and_the_way_out() -> None:
    note = page_note(SourceUnavailable("group pages", "blocked", EIGHT))
    embed = nothing_embed(CATEGORY, note)
    assert embed.title == "📂 lampy"
    assert embed.description == (
        "⚠️ Group pages blocked since 2027-01-12 09:00: this digest reads only the group page, "
        "so it has nothing to show. Give it words to fill it from the news feed: "
        "`p cat words:lampy a, b`."
    )


@pytest.mark.parametrize(("least", "temperature", "fits"), [(1, 0.9, False), (0.5, 0.5, True)])
def test_a_minimum_of_one_degree_or_less_counts(
    least: float, temperature: float, fits: bool
) -> None:
    why = refusal(Filters(least, None), make_deal(temperature=temperature))
    assert (why is None) is fits, f"refusal was {why!r}"
    assert refusal(Filters(least, None), make_deal()) is not None


def test_a_deal_at_zero_degrees_ranks_below_a_warmer_one() -> None:
    page = [make_deal(1, temperature=0.0), make_deal(2, temperature=0.5), make_deal(3, temperature=-1)]
    chosen = choose(page, [], None, ANYTHING).deals
    assert [deal.thread_id for deal in chosen] == [1400002, 1400001, 1400003]
