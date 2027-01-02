from __future__ import annotations

from typing import Any

import pytest
from support.clock import WARSAW
from support.discord_api import OWNER_USER_ID
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, words_option

SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
TEAM_OWNER_ID = 5
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
DAY_THREE = "2027-01-14"
MONITORS = "monitory"
FEED_PATH = "/rss/wszystkie"
GROUP_PATH = "/rss/grupa"
FLIGHT_GROUP = f"{GROUP_PATH}/bilety-lotnicze"
BOT_CHECK_HTML = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    "<body><p>Checking your browser</p></body></html>"
)


def notices(sim: Sim) -> list[Any]:
    return sim.discord.sent(user=OWNER_USER_ID)


def notice_times(sim: Sim) -> list[str]:
    return [message.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M:%S") for message in notices(sim)]


def notice_titles(sim: Sim) -> list[str]:
    return [str(message.embeds[0]["title"]) for message in notices(sim)]


def refuse_owner(sim: Sim) -> None:
    sim.discord.fail(
        "send", 403, 50007, "Cannot send messages to this user", user=OWNER_USER_ID
    )


def boot(sim: Sim, when: str) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)


def break_feed(sim: Sim, case: str) -> None:
    if case == "bot_check":
        sim.site.replace(BOT_CHECK_HTML, FEED_PATH)
    else:
        sim.site.fail(int(case), FEED_PATH)


def unreadable_group_feeds(sim: Sim, *, exclude: str | None = None) -> None:
    sim.site.replace(
        "<rss><channel>", GROUP_PATH, exclude=exclude, content_type="text/xml; charset=utf-8"
    )


def drop_title(item: dict[str, Any]) -> dict[str, Any]:
    item.pop("title", None)
    return item


def check_notice_texts(sim: Sim, source: str, state: str) -> None:
    texts = [message.text for message in notices(sim)]
    assert len(texts) >= 2, (
        f"{len(texts)} owner notices {texts}, expected a start and an end notice"
    )
    first = texts[0].lower()
    last = texts[-1].lower()
    assert source.lower() in first, (
        f"first owner notice {texts[0]!r} does not name source {source!r}; notice texts: {texts}"
    )
    assert state.lower() in first, (
        f"first owner notice {texts[0]!r} does not name state {state!r}; notice texts: {texts}"
    )
    assert source.lower() in last, (
        f"last owner notice {texts[-1]!r} does not name source {source!r}; notice texts: {texts}"
    )
    assert last != first, (
        f"last owner notice {texts[-1]!r} equals the first {texts[0]!r}; notice texts: {texts}"
    )


@pytest.mark.parametrize("case", ["403", "bot_check"])
def test_owner_is_told_once_about_a_blocked_feed(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    break_feed(sim, case)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 11:05")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 11:35")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 14:00")
    sim.kill()
    sim.boot(f"{DAY_ONE} 14:05")
    sim.run_until(f"{DAY_ONE} 14:30")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 10:00")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 17:00")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 20:00")
    counts.append(len(notices(sim)))
    expected = [0, 1, 1, 1, 2, 2]
    moments = f"{DAY_ONE} 11:05, 11:35, 14:30, {DAY_TWO} 10:00, 17:00 and 20:00"
    assert counts == expected, (
        f"owner notices at {moments} during the {case} feed outage were {counts}, expected "
        f"{expected}; notices arrived at {notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "blocked")


def test_short_refusal_is_not_worth_a_message(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, FEED_PATH)
    sim.run_until(f"{DAY_ONE} 10:40")
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 13:00")
    got = len(notices(sim))
    assert got == 0, f"{got} owner notices after a 35-minute 403 on the feed: {notice_times(sim)}"


def test_owner_is_told_about_an_unreadable_feed(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:20")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 10:35")
    counts.append(len(notices(sim)))
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 10:55")
    counts.append(len(notices(sim)))
    expected = [0, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:20 and 10:35 with feed titles dropped, and at 10:55 "
        f"after the feed healed, were {counts}, expected {expected}; notices arrived at "
        f"{notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "unreadable")


@pytest.mark.parametrize("case", ["503", "timeout"])
def test_owner_is_told_after_three_hours_of_errors(sim: Sim, case: str) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    if case == "timeout":
        sim.site.timeout(FEED_PATH)
    else:
        sim.site.fail(int(case), FEED_PATH)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 12:50")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 13:50")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 14:10")
    counts.append(len(notices(sim)))
    expected = [0, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 12:50, 13:50 and 14:10 during the {case} feed errors were "
        f"{counts}, expected {expected}; notices arrived at {notice_times(sim)}"
    )
    check_notice_texts(sim, "feed", "down")


def test_owner_is_told_about_blocked_group_feeds(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 08:30")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 07:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY_ONE} 07:00", groups=("monitory",)),
        Deal(
            1400003,
            "Lot do Rzymu",
            published=f"{DAY_ONE} 07:00",
            groups=("bilety-lotnicze",),
        ),
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"monitory daily 10:30 <#{CHANNEL}> {words_option('monitor')}")
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, GROUP_PATH)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:20")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_ONE} 10:40")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 07:50")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 09:10")
    counts.append(len(notices(sim)))
    expected = [0, 1, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:20 and 10:40, at {DAY_TWO} 07:50 and at 09:10 after the "
        f"group feeds healed were {counts}, expected {expected}; notices arrived at "
        f"{notice_times(sim)}"
    )
    check_notice_texts(sim, "group feeds", "blocked")


def test_owner_is_told_about_unreadable_group_feeds(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 08:30")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 07:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY_ONE} 07:00", groups=("monitory",)),
        Deal(
            1400003,
            "Lot do Rzymu",
            published=f"{DAY_ONE} 07:00",
            groups=("bilety-lotnicze",),
        ),
    )
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"monitory daily 10:30 <#{CHANNEL}> {words_option('monitor')}")
    sim.run_until(f"{DAY_ONE} 08:50")
    unreadable_group_feeds(sim)
    counts: list[int] = []
    sim.run_until(f"{DAY_ONE} 10:40")
    counts.append(len(notices(sim)))
    sim.run_until(f"{DAY_TWO} 07:50")
    counts.append(len(notices(sim)))
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 09:10")
    counts.append(len(notices(sim)))
    expected = [1, 1, 2]
    assert counts == expected, (
        f"owner notices at {DAY_ONE} 10:40, at {DAY_TWO} 07:50 and at 09:10 after the group "
        f"feeds were readable again were {counts}, expected {expected}; notices arrived at "
        f"{notice_times(sim)}"
    )
    check_notice_texts(sim, "group feeds", "unreadable")


def test_unreachable_owner_is_logged(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, FEED_PATH)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=OWNER_USER_ID)
    sim.run_until(f"{DAY_ONE} 11:35")
    assert "send" in sim.discord.fault_hits, (
        f"no send to the owner was attempted by 11:35: faults hit {sim.discord.fault_hits}, "
        f"notices {len(notices(sim))} at {notice_times(sim)}"
    )
    refused = sim.discord.refused
    assert refused, "no message was refused before the log was checked"
    since = refused[-1]["at"]
    errors = sim.logged("ERROR", since=since)
    assert errors, (
        f"{len(errors)} ERROR records since the refused owner message at "
        f"{since.astimezone(WARSAW):%Y-%m-%d %H:%M:%S}, expected at least one"
    )


def test_refused_start_is_tried_again_after_six_hours(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, FEED_PATH)
    refuse_owner(sim)
    sim.run_until(f"{DAY_ONE} 11:40")
    first = sim.discord.fault_hits.count("send")
    assert first == 1, (
        f"refused sends to the owner by 11:40: {first}, expected one; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.run_until(f"{DAY_ONE} 17:10")
    waiting = sim.discord.fault_hits.count("send")
    assert waiting == 1, (
        f"refused sends to the owner by 17:10: {waiting}, expected no retry before six hours; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.discord.heal()
    sim.run_until(f"{DAY_ONE} 17:30")
    sent = [message.text for message in notices(sim)]
    assert len(sent) == 1, (
        f"owner notices by 17:30: {len(sent)}, expected the retried start; "
        f"notices arrived at {notice_times(sim)}"
    )
    assert "blocked" in sent[0].lower(), f"the retried notice said {sent[0]!r}"
    sim.run_until(f"{DAY_TWO} 00:30")
    said = len(notices(sim))
    assert said == 1, (
        f"owner notices by {DAY_TWO} 00:30: {said}, expected the start only; "
        f"notices arrived at {notice_times(sim)}"
    )


def test_a_second_kind_of_problem_gives_one_more_start_and_one_end(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    starts = notice_titles(sim)
    assert starts == [f"⚠️ Pepper: feed unreadable since {DAY_ONE} 10:15"], (
        f"owner notices by 10:40: {starts}, expected the unreadable start only; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.site.feed_filters.clear()
    sim.site.fail(403, FEED_PATH)
    sim.run_until(f"{DAY_ONE} 12:10")
    both = notice_titles(sim)
    expected = [
        f"⚠️ Pepper: feed unreadable since {DAY_ONE} 10:15",
        f"⚠️ Pepper: feed blocked since {DAY_ONE} 10:45",
    ]
    assert both == expected, (
        f"owner notices by 12:10: {both}, expected one start per kind; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 18:10")
    texts = [message.text for message in notices(sim)]
    assert len(texts) == 3, (
        f"owner notices by 18:10: {len(texts)}, expected one end message more; "
        f"notices arrived at {notice_times(sim)}"
    )
    last = texts[-1]
    assert "✅ Pepper: feed works again" in last, f"the last notice said {last!r}"
    assert f"Was unreadable and blocked since {DAY_ONE} 10:15." in last, (
        f"the end notice said {last!r}"
    )


def test_an_outage_whose_start_was_refused_still_gets_the_end(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    refuse_owner(sim)
    sim.run_until(f"{DAY_ONE} 10:40")
    refused = sim.discord.refused
    assert refused, f"the start message was never attempted: {notice_times(sim)}"
    sim.discord.heal()
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 11:00")
    texts = [message.text for message in notices(sim)]
    assert len(texts) == 1, (
        f"owner notices after the outage: {len(texts)}, expected the end only; "
        f"notices arrived at {notice_times(sim)}"
    )
    assert "✅ Pepper: feed works again" in texts[0], f"the notice said {texts[0]!r}"
    assert f"Was unavailable since {DAY_ONE} 10:15." in texts[0], (
        f"the end notice said {texts[0]!r}"
    )
    sim.run_until(f"{DAY_ONE} 18:00")
    later = len(notices(sim))
    assert later == 1, (
        f"owner notices by 18:00: {later}, expected the end only, no retry of the start; "
        f"notices arrived at {notice_times(sim)}"
    )


def test_a_restart_between_start_and_end_repeats_nothing(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    before = notice_titles(sim)
    assert len(before) == 1, (
        f"owner notices before the restart: {before}, expected one start; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.kill()
    sim.boot(f"{DAY_ONE} 11:00")
    sim.run_until(f"{DAY_ONE} 11:30")
    after = len(notices(sim))
    assert after == 1, (
        f"owner notices after the restart: {after}, expected no repeat; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 12:10")
    texts = [message.text for message in notices(sim)]
    assert len(texts) == 2, (
        f"owner notices after the feed healed: {len(texts)}, expected one end message more; "
        f"notices arrived at {notice_times(sim)}"
    )
    assert "✅ Pepper: feed works again" in texts[-1], f"the last notice said {texts[-1]!r}"


def test_a_team_application_tells_the_team_owner(sim: Sim) -> None:
    app_payload = sim.discord.app_payload

    def team_payload() -> dict[str, Any]:
        payload = app_payload()
        payload["team"] = {
            "id": "700",
            "name": "team",
            "icon": None,
            "owner_user_id": str(TEAM_OWNER_ID),
            "members": [],
        }
        return payload

    sim.monkeypatch.setattr(sim.discord, "app_payload", team_payload)
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    team = [message.text for message in sim.discord.sent(user=TEAM_OWNER_ID)]
    owner = [message.text for message in sim.discord.sent(user=OWNER_USER_ID)]
    assert len(team) == 1, f"messages to the team owner: {team}, expected one notice"
    assert "feed unreadable" in team[0].lower(), f"the team owner got {team[0]!r}"
    assert not owner, f"the application owner got {owner}, expected nothing"


def test_one_503_on_a_group_feed_alone_is_not_worth_a_message(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 08:30")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 07:00", groups=(SLUG,))
    )
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(503, GROUP_PATH, exclude=FLIGHT_GROUP)
    mark = len(sim.site.requests)
    sim.say(2, f"p group:{SLUG}")
    asked = [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs == f"{GROUP_PATH}/{SLUG}"
    ]
    require(
        len(asked) == 1 and asked[0].status == 503,
        f"group feed requests after the command: {[(r.path_qs, r.status) for r in asked]}",
    )
    sim.run_until(f"{DAY_ONE} 13:00")
    requests = [
        request
        for request in sim.site.requests[mark:]
        if request.path_qs == f"{GROUP_PATH}/{SLUG}"
    ]
    assert len(requests) == 1, (
        f"group feed requests for {SLUG} in the four hours after the 503:"
        f" {[(r.path_qs, r.status) for r in requests]}, expected the one from the command"
    )
    got = len(notices(sim))
    assert got == 0, f"{got} owner notices after one 503 on a group feed: {notice_times(sim)}"


def test_feed_blocked_and_recovered_titles_are_exact(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.fail(403, FEED_PATH)
    sim.run_until(f"{DAY_ONE} 11:40")
    start = notices(sim)
    assert len(start) == 1, (
        f"owner notices by 11:40: {len(start)}, expected the start; "
        f"notices arrived at {notice_times(sim)}"
    )
    sim.site.heal()
    sim.run_until(f"{DAY_ONE} 18:00")
    titles = notice_titles(sim)
    expected = [
        f"⚠️ Pepper: feed blocked since {DAY_ONE} 10:15",
        "✅ Pepper: feed works again",
    ]
    assert titles == expected, (
        f"owner notice titles were {titles}, expected {expected}; notices: {notice_times(sim)}"
    )
    description = str(notices(sim)[0].embeds[0]["description"])
    expected_start = (
        "Pepper refuses the bot. It asks again rarely and does not try to get around it."
        "\n\nThe bot reads no new deals from the main feed until this ends: alerts and"
        " digests get only the deals of the group feeds."
        "\n\nYou get one more message when it is over."
    )
    assert description == expected_start, (
        f"the start notice described {description!r}, expected {expected_start!r}"
    )
    description = str(notices(sim)[1].embeds[0]["description"])
    expected_end = (
        f"Was blocked since {DAY_ONE} 10:15.\n\n"
        "Deals that came and went in the meantime were missed."
    )
    assert description == expected_end, (
        f"the end notice described {description!r}, expected {expected_end!r}"
    )


def test_repeated_unreadable_group_commands_tell_the_owner_nothing(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 09:00", groups=(SLUG,))
    )
    unreadable_group_feeds(sim, exclude=FLIGHT_GROUP)
    for _ in range(3):
        sim.say(2, f"p group:{SLUG}")
        sim.run_for(minutes=6)
    sim.run_for(minutes=2)
    got = notices(sim)
    assert not got, (
        f"owner got {len(got)} notices after three commands on one unreadable group feed:"
        f" {notice_times(sim)}"
    )


def test_adding_a_digest_for_an_unreadable_group_tells_the_owner_nothing(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 09:00", groups=(MONITORS,))
    )
    unreadable_group_feeds(sim, exclude=FLIGHT_GROUP)
    for _ in range(3):
        sim.say(2, f"p cat add:{MONITORS} daily 23:00 <#{CHANNEL}>", admin=True)
    asked = [r for r in sim.site.requests if r.path_qs == f"{GROUP_PATH}/{MONITORS}"]
    assert len(asked) == 1, f"three tries to add one group made {len(asked)} requests"
    sim.run_for(minutes=2)
    assert not notices(sim), f"owner notices: {notice_titles(sim)}"
    assert sim.sql("SELECT slug FROM category_configs") == [], "a digest was added unchecked"


def test_two_unreadable_groups_by_command_tell_the_owner_once(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY_ONE} 09:00", groups=(SLUG,)),
        Deal(1400002, "Monitor Dell", published=f"{DAY_ONE} 09:00", groups=(MONITORS,)),
    )
    unreadable_group_feeds(sim, exclude=FLIGHT_GROUP)
    sim.say(2, f"p group:{SLUG}")
    sim.say(2, f"p group:{MONITORS}")
    sim.run_for(minutes=2)
    got = notices(sim)
    assert len(got) == 1, (
        f"owner got {len(got)} notices after commands on two unreadable groups:"
        f" {notice_titles(sim)}"
    )
    text = got[0].text.lower()
    assert "group feeds" in text, f"the owner notice said {got[0].text!r}"
    assert "unreadable" in text, f"the owner notice said {got[0].text!r}"


def test_a_refused_end_is_tried_again_after_six_hours(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    assert len(notices(sim)) == 1, (
        f"owner notices before the feed healed: {len(notices(sim))}, expected the start"
    )
    sim.discord.fail("send", 500, 0, "Internal Server Error", user=OWNER_USER_ID)
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 11:00")
    tried = sim.discord.fault_hits.count("send")
    assert tried >= 1, "the end notice was never tried while Discord answered 500"
    assert len(notices(sim)) == 1, (
        f"owner notices while Discord answers 500: {len(notices(sim))},"
        " expected the start only"
    )
    sim.discord.heal()
    sim.run_until(f"{DAY_ONE} 17:30")
    ends = [message for message in notices(sim) if "works again" in message.text]
    assert len(ends) == 1, (
        f"owner got {len(ends)} works-again notices by 17:30: {notice_times(sim)}"
    )


def test_a_refused_end_is_dropped_after_two_days(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    assert len(notices(sim)) == 1, "the start notice was not sent before the feed healed"
    refuse_owner(sim)
    sim.site.feed_filters.clear()
    before = sim.discord.fault_hits.count("send")
    sim.run_until(f"{DAY_THREE} 12:00")
    tries = sim.discord.fault_hits.count("send") - before
    assert 1 <= tries <= 9, f"the refused end was tried {tries} times, expected at most 9"
    rows = sim.sql("SELECT source FROM notices WHERE source = ?", "feed")
    assert not rows, f"the feed notice row is still in notices after two days: {rows}"
    errors = [record.getMessage() for record in sim.logged("ERROR")]
    assert any("gave up" in message.lower() for message in errors), (
        f"no ERROR says the end was given up: {[message[:100] for message in errors[-5:]]}"
    )
    mark = len(sim.logs)
    sim.run_for(hours=24)
    later = [record.getMessage() for record in sim.logged("ERROR", since=mark)]
    assert not later, f"ERRORs logged in the day after giving up the end: {later}"


def test_an_end_after_a_longer_outage_is_tried_afresh(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    sim.run_until(f"{DAY_ONE} 10:40")
    refuse_owner(sim)
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 11:00")
    sim.site.feed_filters.append(drop_title)
    sim.discord.heal()
    sim.run_until(f"{DAY_THREE} 14:00")
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_THREE} 14:40")
    ends = [message for message in notices(sim) if "works again" in message.text]
    assert len(ends) == 1, f"owner notices: {notice_titles(sim)}"


def test_a_second_outage_after_a_refused_end_keeps_its_own_start(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 10:00")
    sim.run_until(f"{DAY_ONE} 10:05")
    sim.site.feed_filters.append(drop_title)
    refuse_owner(sim)
    sim.run_until(f"{DAY_ONE} 10:40")
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 10:50")
    sim.site.feed_filters.append(drop_title)
    sim.discord.heal()
    sim.run_until(f"{DAY_ONE} 11:20")
    titles = notice_titles(sim)
    assert titles == [f"⚠️ Pepper: feed unreadable since {DAY_ONE} 11:00"], (
        f"owner notices after the second outage began: {titles};"
        f" notices arrived at {notice_times(sim)}"
    )
    sim.site.feed_filters.clear()
    sim.run_until(f"{DAY_ONE} 11:50")
    texts = [message.text for message in notices(sim)]
    assert len(texts) == 2, (
        f"owner notices after the second outage: {len(texts)}, expected the start and the end;"
        f" notices arrived at {notice_times(sim)}"
    )
    assert "✅ Pepper: feed works again" in texts[-1], f"the last notice said {texts[-1]!r}"
    assert f"Was unreadable since {DAY_ONE} 11:00." in texts[-1], (
        f"the end notice said {texts[-1]!r}, expected the start of the second outage"
    )
