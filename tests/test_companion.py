import datetime as dt

from jarvis.companion import TOPICS, Companion

TZ = dt.timezone(dt.timedelta(hours=0))


def at(h, m=0, day=10):
    return dt.datetime(2026, 11, day, h, m, tzinfo=TZ)


def said(memory, when):
    memory.add_message("s1", "user", "hello")
    memory.db.execute("UPDATE messages SET ts=? WHERE id=(SELECT max(id) FROM messages)", (when.isoformat(),))
    memory.db.commit()


def test_quiet_hours_and_mid_conversation(memory):
    c = Companion(memory, {})
    said(memory, at(22, 50))
    assert c.next_message(at(23, 0)) is None          # quiet hours
    said(memory, at(11, 55))
    assert c.next_message(at(12, 0)) is None          # you spoke 5 minutes ago


def test_getting_to_know_one_topic_a_day_skipping_known(memory):
    memory.upsert_fact("The user prefers to be called Akwasi", "manual")
    c = Companion(memory, {})
    said(memory, at(10, 0))
    q = c.next_message(at(10, 30))
    assert q == TOPICS[1][1]                          # call_me skipped: already known; asks about work
    said(memory, at(11, 0))
    assert c.next_message(at(13, 0)) != TOPICS[2][1]  # never two getting-to-know questions the same day


def test_midday_and_evening_checkins_once_each(memory):
    c = Companion(memory, {"companion": {"getting_to_know": False}})
    said(memory, at(9, 0))
    mid = c.next_message(at(13, 0))
    assert mid and "day" in mid.lower()
    assert c.next_message(at(14, 0)) is None          # spaced out, and midday is done
    eve = c.next_message(at(20, 40))
    assert eve and "day" in eve.lower()
    assert c.next_message(at(21, 0)) is None          # evening done; 21:30+ is quiet anyway


def test_evening_skipped_when_plan_review_asked_and_daily_cap(memory):
    c = Companion(memory, {"companion": {"max_per_day": 1, "getting_to_know": False}})
    said(memory, at(9, 0))
    assert c.next_message(at(20, 40), plan_reviewed_today=True) is None
    assert c.next_message(at(13, 0)) is not None
    assert c.next_message(at(20, 45)) is None         # cap of 1 reached


def test_hello_after_a_few_quiet_days(memory):
    c = Companion(memory, {})
    said(memory, at(18, 0, day=5))
    q = c.next_message(at(10, 0, day=10))
    assert q and "haven't heard from you in 4 days" in q
    assert not (c.next_message(at(12, 30, day=10)) or "").startswith("Hey, I haven't")


def test_disabled(memory):
    c = Companion(memory, {"companion": {"enabled": False}})
    said(memory, at(9, 0))
    assert c.next_message(at(20, 40)) is None


def test_address_as_goes_into_prompt_and_no_invented_names():
    from jarvis.agent.prompts import SYSTEM_PROMPT, address_line
    sir = address_line("Sir")
    assert '"Sir"' in sir and "Never call them by any other name" in sir
    assert "never guess or invent" in address_line("")
    text = SYSTEM_PROMPT.format(name="Tony", now="now", address=sir, memory_block="", schedule_block="")
    assert '"Sir"' in text and "Use their name" not in text


def test_name_question_skipped_when_address_set(memory):
    c = Companion(memory, {"user": {"address_as": "Sir"}})
    said(memory, at(10, 0))
    assert c.next_message(at(10, 30)) == TOPICS[1][1]
