from __future__ import annotations

import datetime
from typing import Any

import pytest
from support.clock import WARSAW
from support.discord_api import Message
from support.pepper import Deal, group_page
from support.sim import Sim

DAY = "2027-01-20"
SLUG = "podzespoly-komputerowe"
ADMIN = 2
MEMBER = 3


def replies(sim: Sim, mark: int) -> list[Message]:
    return [message for message in sim.discord.messages[mark:] if message.kind == "reply"]


def texts(sim: Sim, mark: int) -> list[str]:
    return [message.text for message in sim.discord.messages[mark:]]


def answers(sim: Sim, mark: int) -> list[str]:
    result: list[str] = []
    for message in sim.discord.messages[mark:]:
        if message.embeds:
            result.append(str(message.embeds[0].get("description", "")))
        else:
            result.append(message.content)
    return result


def refused_since(sim: Sim, path: str) -> str:
    refused = [
        request
        for request in sim.site.requests
        if request.status == 403 and request.path_qs == path
    ]
    assert refused, f"no Pepper request to {path} was refused with 403"
    return refused[0].at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")


def test_search_ignores_polish_letters_and_case(sim: Sim) -> None:
    deal = Deal(1400001, "Szybka Ładowarka USB", published=f"{DAY} 11:00")
    sim.site.add(deal)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p LADOWARKA")
    shown = [message for message in replies(sim, mark) if message.shows(deal)]
    assert shown, (
        f"no reply shows deal {deal.id} for 'p LADOWARKA': "
        f"{[message.text[:100] for message in replies(sim, mark)]}"
    )


def test_search_keeps_last_fourteen_days(sim: Sim) -> None:
    recent = Deal(1400001, "Okazja trzynascie", published="2027-01-07 12:00")
    old = Deal(1400002, "Okazja piętnascie", published="2027-01-05 12:00")
    sim.site.add(recent, old)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p okazja")
    answer = "\n".join(texts(sim, mark))
    assert str(recent.id) in answer, (
        f"13-day-old deal {recent.id} missing from replies: {texts(sim, mark)}"
    )
    assert str(old.id) not in answer, (
        f"15-day-old deal {old.id} shown in replies: {texts(sim, mark)}"
    )


def test_unknown_temperature_is_not_shown_as_zero(sim: Sim) -> None:
    deal = Deal(1400001, "Zasilacz bez oceny", published=f"{DAY} 11:00")
    sim.site.add(deal)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p zasilacz")
    shown = [message for message in replies(sim, mark) if message.shows(deal)]
    assert len(shown) == 1, (
        f"deal {deal.id} shown in {len(shown)} replies: {texts(sim, mark)}"
    )
    answer = shown[0].text
    assert "nieznana" in answer, f"unknown temperature not named: {answer}"
    assert "0°" not in answer, f"unknown temperature shown as 0°: {answer}"


def test_deal_without_price_is_shown(sim: Sim) -> None:
    deal = Deal(1400001, "Kabel bez ceny", published=f"{DAY} 11:00", price=None)
    sim.site.add(deal)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p kabel")
    shown = [message for message in replies(sim, mark) if message.shows(deal)]
    assert len(shown) == 1, (
        f"unpriced deal {deal.id} shown in {len(shown)} replies: {texts(sim, mark)}"
    )
    assert "nie podano" in shown[0].text, f"price text: {shown[0].text}"


def test_twenty_five_matches_show_the_newest_twenty(sim: Sim) -> None:
    deals = [
        Deal(1410000 + index, f"Latarka okazja {index}", published=f"{DAY} 11:{index:02d}")
        for index in range(25)
    ]
    sim.site.add(*deals)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p latarka")
    messages = texts(sim, mark)
    assert len(messages) == 1, f"expected one reply, got {messages}"
    assert "Found 25" in messages[0], f"heading lacks the total 25: {messages[0]}"
    assert "the newest 20" in messages[0], f"heading lacks the cut: {messages[0]}"
    assert "z 20" in messages[0], f"paginator lacks the 20 shown: {messages[0]}"
    answer: Any = sim.call(
        lambda bot: bot.get_cog("SearchCog").search("latarka", polish=False)
    )
    newest = sorted(deals, key=lambda deal: deal.published or "", reverse=True)[:20]
    found = [int(deal.thread_id) for deal in answer.deals]
    assert found == [deal.id for deal in newest], f"shown deals were {found}"


def test_search_makes_no_site_request(sim: Sim) -> None:
    deal = Deal(1400001, "Kabel HDMI", published=f"{DAY} 11:00")
    sim.site.add(deal)
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    for kind, command in (("text", "p kabel"), ("slash", "pepper")):
        mark_requests = len(sim.site.requests)
        mark_messages = len(sim.discord.messages)
        if kind == "text":
            sim.say(MEMBER, command)
        else:
            sim.slash(MEMBER, command, query="kabel")
        asked = sim.site.requests[mark_requests:]
        assert not asked, (
            f"{command!r} asked the site: {[(r.path_qs, r.status) for r in asked]}"
        )
        shown = [
            message
            for message in sim.discord.messages[mark_messages:]
            if message.shows(deal)
        ]
        assert shown, (
            f"{command!r} answered without deal {deal.id}: "
            f"{texts(sim, mark_messages)}"
        )


def test_blocked_front_page_answer_exactly(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    sim.site.fail(403, "/", exclude="/rss")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p hot")
    since = refused_since(sim, "/")
    english = (
        f"⚠️ Front page blocked since {since}. "
        "`p <words>` still searches the news feed."
    )
    polish = (
        f"⚠️ Strona główna Peppera jest zablokowana od {since}. "
        "`/pepper` nadal szuka w kanale RSS."
    )
    assert answers(sim, mark) == [english], (
        f"p hot answered {answers(sim, mark)!r}, expected {[english]!r}"
    )
    cases: list[tuple[str, str, str]] = [
        ("text", "p hot", english),
        ("slash", "pepperhot", polish),
    ]
    for kind, command, expected in cases:
        request_mark = len(sim.site.requests)
        message_mark = len(sim.discord.messages)
        if kind == "text":
            sim.say(MEMBER, command)
        else:
            sim.slash(MEMBER, command)
        asked = sim.site.requests[request_mark:]
        assert not asked, (
            f"{command!r} asked while blocked: {[(r.path_qs, r.status) for r in asked]}"
        )
        assert answers(sim, message_mark) == [expected], (
            f"{command!r} answered {answers(sim, message_mark)!r}, expected {[expected]!r}"
        )


def test_blocked_group_feeds_answer_exactly(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    sim.site.fail(403, "/rss/grupa")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p group:x")
    since = refused_since(sim, "/rss/grupa/x")
    english = (
        f"⚠️ Group feeds blocked since {since}. "
        "`p <words>` still searches the news feed."
    )
    polish = (
        f"⚠️ Kanały grup Peppera są zablokowane od {since}. "
        "`/pepper` nadal szuka w kanale RSS."
    )
    assert answers(sim, mark) == [english], (
        f"p group:x answered {answers(sim, mark)!r}, expected {[english]!r}"
    )
    cases: list[tuple[str, str, str | None, str]] = [
        ("text", "p group:x", None, english),
        ("slash", "pepper_group", "x", polish),
    ]
    for kind, command, group, expected in cases:
        request_mark = len(sim.site.requests)
        message_mark = len(sim.discord.messages)
        if kind == "text":
            sim.say(MEMBER, command)
        elif group is None:
            sim.slash(MEMBER, command)
        else:
            sim.slash(MEMBER, command, group=group)
        asked = sim.site.requests[request_mark:]
        assert not asked, (
            f"{command!r} asked while blocked: {[(r.path_qs, r.status) for r in asked]}"
        )
        assert answers(sim, message_mark) == [expected], (
            f"{command!r} answered {answers(sim, message_mark)!r}, expected {[expected]!r}"
        )


def test_unreadable_front_page_answer_exactly(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    new_layout = group_page().replace("ThreadMainListItemNormalizer", "ThreadCardNext")
    sim.site.replace(new_layout, "/", exclude="/rss")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p hot")
    [page] = [request for request in sim.site.requests if request.path_qs == "/"]
    since = page.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
    english = (
        f"⚠️ Front page unreadable since {since}. "
        "`p <words>` still searches the news feed."
    )
    polish = (
        f"⚠️ Strona główna Peppera jest nieczytelna od {since}. "
        "`/pepper` nadal szuka w kanale RSS."
    )
    assert answers(sim, mark) == [english], (
        f"p hot answered {answers(sim, mark)!r}, expected {[english]!r}"
    )
    mark = len(sim.discord.messages)
    sim.slash(MEMBER, "pepperhot")
    assert answers(sim, mark) == [polish], (
        f"/pepperhot answered {answers(sim, mark)!r}, expected {[polish]!r}"
    )


def test_group_shows_an_old_deal(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    deal = Deal(
        1400001,
        "Chłodny kubek",
        published="2027-01-17 12:00",
        price=None,
        groups=(SLUG,),
    )
    sim.site.add(deal)
    mark = len(sim.discord.messages)
    sim.say(MEMBER, f"p group:{SLUG}")
    shown = [message for message in replies(sim, mark) if message.shows(deal)]
    assert shown, (
        f"old deal {deal.id} missing from replies: {texts(sim, mark)}"
    )


def test_unknown_group_is_answered(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p group:nie-ma")
    expected_en = "❌ Pepper.pl has no group **nie-ma**."
    assert answers(sim, mark) == [expected_en], (
        f"p group:nie-ma answered {answers(sim, mark)!r}"
    )
    mark = len(sim.discord.messages)
    sim.slash(MEMBER, "pepper_group", group="Nie Ma")
    expected_pl = "❌ Pepper.pl nie ma grupy **nie-ma**."
    assert answers(sim, mark) == [expected_pl], (
        f"/pepper_group answered {answers(sim, mark)!r}"
    )


def test_braces_in_the_query_are_not_formatted(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    mark = len(sim.discord.messages)
    sim.say(MEMBER, "p {a}")
    expected = "🤷 No deals for: **{a}** in the news feed of the last 14 days."
    assert answers(sim, mark) == [expected], f"p {{a}} answered {answers(sim, mark)!r}"


@pytest.mark.parametrize("command", ["p clean x", "p clean 0", "p clean -3"])
def test_bad_clean_argument_deletes_nothing(sim: Sim, command: str) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    sim.slash(MEMBER, "pepperhot")
    kept = sim.discord.messages[-1]
    before = {message.id for message in sim.discord.messages}
    mark = len(sim.discord.messages)
    sim.say(ADMIN, command, admin=True)
    expected = "❌ Usage: `p clean [N]`"
    assert answers(sim, mark) == [expected], f"{command!r} answered {answers(sim, mark)!r}"
    deleted = [
        message.text
        for message in sim.discord.messages
        if message.id in before and message.deleted
    ]
    assert not deleted, f"{command!r} deleted messages: {deleted}"
    assert not kept.deleted, f"{command!r} deleted the bot message"


def test_long_link_is_shown_short(sim: Sim) -> None:
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    deal = Deal(
        1400001,
        "Długa okazja",
        published=f"{DAY} 11:00",
        temperature=100,
        slug="a" * 600,
        groups=(SLUG,),
    )
    sim.site.add(deal)
    short = f"https://www.pepper.pl/share-deal/{deal.id}"
    mark = len(sim.discord.messages)
    sim.say(MEMBER, f"p group:{SLUG}")
    shown = [message for message in replies(sim, mark) if message.shows(deal)]
    assert shown, f"long-link deal {deal.id} missing from replies: {texts(sim, mark)}"
    answer = shown[0].text
    assert short in answer, f"short link {short} missing from reply: {answer[:300]}"
    assert deal.url not in answer, f"long link shown in reply: {answer[:300]}"
    assert not sim.discord.refused, f"Discord refused the message: {sim.discord.refused}"


def test_front_page_failing_during_an_old_block_is_asked_once(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    sim.site.fail(403, "/", exclude="/rss")
    sim.site.fail(404, "/rss/grupa/bilety-lotnicze")
    sim.say(MEMBER, "p hot")
    pages = sim.call(lambda bot: bot.source.status()).pages
    assert pages.next_attempt is not None, f"blocked pages have no next_attempt: {pages}"
    sim.run_until(pages.next_attempt + datetime.timedelta(minutes=1))
    sim.site.heal()
    sim.site.fail(500, "/", exclude="/rss")
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    for _ in range(3):
        sim.say(MEMBER, "p hot")
    asked = [r.path_qs for r in sim.site.requests[mark_requests:] if r.path_qs == "/"]
    assert len(asked) == 1, f"three p hot made {len(asked)} requests"
    answers = texts(sim, mark_messages)
    assert len(answers) == 3, f"three p hot got {answers}"
    assert all("blocked since" in answer for answer in answers), f"the bot said {answers}"


def test_command_asks_a_refused_source_when_its_next_attempt_is_due(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.boot(f"{DAY} 12:00")
    sim.run_until(f"{DAY} 12:01")
    deal = Deal(
        1400001,
        "Okazja w grupie",
        published=f"{DAY} 11:00",
        temperature=120,
        groups=(SLUG,),
    )
    sim.site.add(deal)
    sim.site.fail(403, "/rss/grupa")
    sim.site.fail(404, "/rss/grupa/bilety-lotnicze")
    sim.say(MEMBER, f"p group:{SLUG}")
    groups = sim.call(lambda bot: bot.source.status()).groups
    assert groups.state == "blocked", f"groups status after p group is {groups}"
    assert groups.next_attempt is not None, f"blocked groups have no next_attempt: {groups}"
    target = groups.next_attempt
    sim.run_until(target - datetime.timedelta(minutes=1))
    mark_requests = len(sim.site.requests)
    sim.say(MEMBER, f"p group:{SLUG}")
    asked = [
        r for r in sim.site.requests[mark_requests:] if r.path_qs == f"/rss/grupa/{SLUG}"
    ]
    assert not asked, (
        "p group asked a minute before the next attempt: "
        f"{[(r.path_qs, r.status) for r in asked]}"
    )
    sim.run_until(target + datetime.timedelta(minutes=1))
    mark_requests = len(sim.site.requests)
    sim.say(MEMBER, f"p group:{SLUG}")
    asked = [
        r for r in sim.site.requests[mark_requests:] if r.path_qs == f"/rss/grupa/{SLUG}"
    ]
    assert len(asked) == 1, (
        f"p group asked {len(asked)} times when due: "
        f"{[(r.path_qs, r.status) for r in sim.site.requests[mark_requests:]]}"
    )
    mark_requests = len(sim.site.requests)
    sim.say(MEMBER, f"p group:{SLUG}")
    asked = [
        r for r in sim.site.requests[mark_requests:] if r.path_qs == f"/rss/grupa/{SLUG}"
    ]
    assert not asked, (
        "a second command asked right after: "
        f"{[(r.path_qs, r.status) for r in asked]}"
    )
    groups = sim.call(lambda bot: bot.source.status()).groups
    assert groups.next_attempt is not None, f"blocked groups lost next_attempt: {groups}"
    later = groups.next_attempt + datetime.timedelta(minutes=1)
    sim.site.heal()
    sim.run_until(later)
    mark_requests = len(sim.site.requests)
    mark_messages = len(sim.discord.messages)
    sim.say(MEMBER, f"p group:{SLUG}")
    asked = [
        r for r in sim.site.requests[mark_requests:] if r.path_qs == f"/rss/grupa/{SLUG}"
    ]
    assert len(asked) == 1, (
        f"p group asked {len(asked)} times after the groups answered: "
        f"{[(r.path_qs, r.status) for r in sim.site.requests[mark_requests:]]}"
    )
    assert any(message.shows(deal) for message in replies(sim, mark_messages)), (
        "after the groups answered the group command showed no deal: "
        f"{texts(sim, mark_messages)}"
    )
