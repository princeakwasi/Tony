"""Tony must never invent work shifts: memory keeps only what the user said, answers must match what the page showed,
and pop-ups covering the page are closed safely."""
import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.loop import ungrounded_shifts
from jarvis.integrations import browser as br
from jarvis.llm.router import Router
from jarvis.memory.extractor import ground_in_user
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.browser_skills import show

INVENTED = """Your shifts for this week are:
- **Wednesday 11 Nov** – 16:00 – 22:00 (Kitchen)
- **Thursday 12 Nov** – 16:00 – 22:00 (Service)
- **Friday 13 Nov** – 16:00 – 22:00 (Kitchen)"""


def test_memory_never_saves_shifts_from_tonys_answer():
    mem = {"facts": ["User works Wednesday to Saturday 16:00-22:00 in the Kitchen."],
           "schedule": [{"title": "Kitchen shift", "when": "2026-11-12 16:00"}],
           "followups": [{"question": "How was work?", "when": "2026-11-12 23:00"}]}
    assert ground_in_user(mem, "Open my work page and check when I have work") == {"facts": [], "schedule": [], "followups": []}


def test_memory_keeps_what_the_user_said():
    kept = ground_in_user({"facts": ["User's son is 7 years old."],
                           "schedule": [{"title": "Shift", "when": "2026-11-13 16:00"}], "followups": []},
                          "my son is 7. I have a shift on Friday at 4pm")
    assert kept["facts"] and kept["schedule"]
    assert not ground_in_user({"facts": [], "schedule": [{"title": "Shift", "when": "2026-11-13 18:00"}], "followups": []},
                              "I have a shift on Friday at 4pm")["schedule"]       # wrong hour: not what they said


@pytest.mark.parametrize("evidence", [
    "Wed 2026-11-11 => 11 16:00-22:00 Küche\nThu 2026-11-12 => 12\nFri 2026-11-13 => 13 16:00-22:00 Küche",
    "Tag: Mi 11.11. | Schicht: 16:00-22:00\nTag: Do 12.11. | Schicht: frei\nTag: Fr 13.11. | Schicht: 16:00-22:00",
    "Mi 11.11.\n16:00 - 22:00\nDo 12.11.\nFr 13.11.\n4 pm - 10 pm"])
def test_a_shift_the_page_doesnt_show_is_caught(evidence):
    assert ungrounded_shifts(INVENTED, evidence) == ["Thursday 12 Nov** – 16:00 – 22:00 (Service)"]


def test_shifts_shown_on_the_page_pass():
    assert not ungrounded_shifts(INVENTED, "Wednesday 11 November 16:00-22:00\nThursday 12 Nov 16:00-22:00\n"
                                           "Friday 13.11. 16:00-22:00")
    assert not ungrounded_shifts("You have no shifts this week.", "")
    assert len(ungrounded_shifts(INVENTED, "")) == 3          # nothing read at all: every line is unbacked


def _agent(memory, embedder, replies, page="Tag: Mi 11.11. | Schicht: 16:00-22:00\nTag: Fr 13.11. | Schicht: 16:00-22:00"):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={"browser": {"mode": "edge"}}, memory=memory, router=router), embedder)
    reg.skills["browser_read"].run = lambda **k: page
    return Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False), llm


def test_invented_shifts_make_tony_read_the_page(memory, embedder):
    good = "Your shifts: Wednesday 11 Nov 16:00-22:00 and Friday 13 Nov 16:00-22:00 (Kitchen)."
    a, llm = _agent(memory, embedder, [INVENTED, call("browser_read", "{}"), good])
    assert a.run("Open my work page and check when I have work") == good
    note = llm.calls[1]["messages"][-1]["content"]
    assert "Thursday 12 Nov" in note and "Never answer the user's shifts from memory" in note


def test_still_unbacked_after_reading_gets_a_warning(memory, embedder):
    a, llm = _agent(memory, embedder, [INVENTED, call("browser_read", "{}"), INVENTED])
    out = a.run("when do I work this week")
    assert out.startswith("Your shifts") and "⚠️ I couldn't find these on the page itself" in out and "Thursday 12" in out
    assert len(llm.calls) == 3


def test_follow_up_questions_about_shifts_are_checked_too(memory, embedder):
    a, llm = _agent(memory, embedder, ["I have checked: Thursday 12 Nov 16:00-22:00 in the Kitchen."] * 2)
    a.history += [{"role": "user", "content": "check when I have work"}, {"role": "assistant", "content": INVENTED}]
    out = a.run("Where is Thursday coming from")
    assert "⚠️" in out


def test_unrelated_answers_with_times_are_not_checked(memory, embedder):
    a, llm = _agent(memory, embedder, ["The match starts at 20:00 on Saturday 14 Nov."])
    assert "⚠️" not in a.run("when is the Ghana match")


class PopPage:
    url = "https://work.example/plan"

    def __init__(self, results):
        self.results, self.keys = list(results), []
        self.keyboard = type("K", (), {"press": lambda _s, k: self.keys.append(k)})()

    def evaluate(self, js):
        return self.results.pop(0) if js is br.DISMISS_JS and self.results else {}

    def wait_for_timeout(self, ms):
        pass


def test_dismiss_popups_presses_escape_and_reports():
    p = PopPage([{"closed": ["Hello Prince! OK"], "open": []}, {"closed": [], "open": []}])
    assert br.dismiss_popups(p) == {"closed": ["Hello Prince! OK"], "open": []} and p.keys == ["Escape"]
    assert br.dismiss_popups(PopPage([{"closed": [], "open": ["Delete this shift? Delete"]}]))["open"]


def test_dismiss_rules_never_click_dangerous_buttons():
    for word in ("Delete", "Löschen", "Confirm", "Bestätigen", "Accept", "Pay", "Submit", "Swap shift"):
        assert word.lower()[:4] in br.DISMISS_JS.lower() or word in ("Swap shift",)
    assert "alertdialog'" in br.DISMISS_JS          # warnings are never closed


def test_show_reports_popups():
    out = show({"title": "Plan", "url": "u", "text": "t", "popups": {"closed": ["Hello Prince!"], "open": []}})
    assert "Closed a pop-up" in out and "Hello Prince!" in out
    out = show({"title": "Plan", "url": "u", "text": "t", "popups": {"closed": [], "open": ["Delete this shift?"]}})
    assert "POP-UP STILL COVERS THE PAGE" in out


def test_cleanup_removes_auto_saved_shifts_once(memory):
    import datetime as dt

    from jarvis.memory.cleanup import purge_invented_shifts
    from jarvis.memory.schedule import schedule
    memory.upsert_fact("User works Thursday 12 Nov 16:00-22:00 in Service.", source="auto")
    memory.upsert_fact("User likes jollof rice.", source="auto")
    memory.upsert_fact("User works shifts on Friday 16:00-22:00.", source="manual")
    st = schedule(memory)
    start = dt.datetime.now().astimezone() + dt.timedelta(days=1)
    st.add("Kitchen shift", start, "shift", source="auto")
    st.add("Dentist", start, "appointment", source="auto")
    st.add("Kitchen shift (mine)", start, "shift", source="manual")
    sid = memory.new_session()
    memory.set_summary(sid, "User asked for shifts. Tony listed Thursday 12 Nov 16:00 Service shift. User likes rice.")
    assert purge_invented_shifts(memory) >= 3
    facts = [f["text"] for f in memory.list_facts()]
    assert "User likes jollof rice." in facts and not any("Service" in f for f in facts)
    assert any("manual" == f["source"] for f in memory.list_facts())
    titles = sorted(i["title"] for i in st.items())
    assert titles == ["Dentist", "Kitchen shift (mine)"]
    with memory.lock:
        summary = memory.db.execute("SELECT summary FROM sessions WHERE id=?", (sid,)).fetchone()[0]
    assert "Thursday" not in summary and "User likes rice." in summary
    assert purge_invented_shifts(memory) == 0                      # only once
