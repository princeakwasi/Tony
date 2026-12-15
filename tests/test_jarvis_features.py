"""Five things taken from the user's Jarvis assistant:
1. web search with the user's own key first (Brave, Firecrawl), the free search only as the backup;
2. a question about something current is looked up, never answered from the model's memory;
3. the dashboard shows the reply as Tony writes it and speaks each finished sentence straight away;
4. the full Whisper model first (better on accents) with the user's own names as spelling hints;
5. a spoken message the dashboard heard wrong can be fixed and sent again."""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from conftest import ScriptedLLM, call
from jarvis import speech
from jarvis.agent import Agent
from jarvis.agent.quick import fresh, is_quick
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills import web

HUD = Path(__file__).resolve().parent.parent / "jarvis" / "integrations" / "dashboard_hud.html"


# ---- 1. search with a key first ---------------------------------------------------------------------------------

class Resp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


def no_free_search(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=lambda: pytest.fail("the free search ran")))


def test_a_brave_key_is_used_first(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "bk")
    no_free_search(monkeypatch)
    seen = {}

    def get(url, params, headers, timeout):
        seen.update(url=url, q=params["q"], key=headers["X-Subscription-Token"])
        return Resp(200, {"web": {"results": [{"title": "Cedi rate", "url": "https://bog.gov.gh/r",
                                               "description": "1 USD = <strong>15.4</strong> GHS"}]}})
    monkeypatch.setattr(web.httpx, "get", get)
    out = web.WebSearch(SkillContext(config={}, memory=None, router=None)).run("dollar rate ghana")
    assert seen == {"url": web.BRAVE_URL, "q": "dollar rate ghana", "key": "bk"}
    assert out == "[1] Cedi rate\nhttps://bog.gov.gh/r\n1 USD = 15.4 GHS"


def test_a_failing_brave_falls_back_to_firecrawl_then_the_free_search(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "bk")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fk")
    monkeypatch.setattr(web.httpx, "get", lambda *a, **k: Resp(429, {}))
    sent = {}

    def post(url, json, headers, timeout):
        sent.update(url=url, auth=headers["Authorization"])
        return Resp(200, {"data": {"web": [{"title": "T", "url": "https://u", "description": "d"}]}})
    monkeypatch.setattr(web.httpx, "post", post)
    no_free_search(monkeypatch)
    out = web.WebSearch(SkillContext(config={}, memory=None, router=None)).run("q")
    assert sent == {"url": web.FIRECRAWL_URL, "auth": "Bearer fk"} and out.startswith("[1] T\nhttps://u")

    monkeypatch.setattr(web.httpx, "post", lambda *a, **k: Resp(500, {}))
    free = types.SimpleNamespace(text=lambda q, max_results: [{"title": "F", "href": "https://f", "body": "b"}])
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=lambda: free))
    assert web.WebSearch(SkillContext(config={}, memory=None, router=None)).run("q") == "[1] F\nhttps://f\nb"


def test_the_key_can_come_from_the_jarvis_assistants_env_file_and_nothing_else_is_read(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text('GROQ_API_KEY=not-for-tony\nBRAVE_API_KEY="from-jarvis"\n')
    monkeypatch.setattr(web, "JARVIS_ENVS", (str(env),))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert web.search_key("BRAVE_API_KEY") == "from-jarvis"
    assert web.search_key("GROQ_API_KEY") == ""                     # only the two search keys are ever taken
    assert [n for n, _ in web.keyed_backends()] == ["Brave"]


def test_without_a_key_a_busy_free_search_says_how_to_make_it_reliable(monkeypatch):
    def busy():
        raise RuntimeError("202 Ratelimit")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=busy))
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = web.WebSearch(SkillContext(config={}, memory=None, router=None)).run("q")
    assert "couldn't get web results" in out and "BRAVE_API_KEY" in out


# ---- 2. current facts are looked up ----------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["what is the dollar rate today?", "who is the president of Ghana",
                                  "who won the match yesterday?", "latest news on the cedi", "is it going to rain?",
                                  "how many views today?", "what's the bitcoin price"])
def test_current_questions_are_recognised_and_skip_the_quick_lane(text):
    assert fresh(text) and not is_quick(text)


@pytest.mark.parametrize("text", ["what time is it?", "what day is it today?", "what is the capital of France?",
                                  "explain how solar panels work", "What is 12 times 7?"])
def test_timeless_questions_and_the_clock_are_not(text):
    assert not fresh(text)


def _agent(memory, embedder, chat, utility):
    llm, util = ScriptedLLM(chat), ScriptedLLM(utility + ['{"verdict": "done", "missing": [], "extra": []}'] * 3
                                               + ['{"facts": []}'] * 5)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    searched = []
    reg.skills["web_search"].run = lambda **k: searched.append(k["query"]) or "[1] Bank of Ghana\nhttps://bog.gov.gh\n1 USD = 15.4 GHS"
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 3, "smart_tools": True, "obey_check": True,
                                         "quick_lane": True, "fresh_facts": True}}, router, reg, memory,
                              lambda d: True, learn=False)
    return agent, llm, searched


PICKED = json.dumps({"tools": ["web_search"], "steps": [], "dont": []})


def test_a_current_fact_answered_from_memory_is_sent_back_to_be_looked_up(memory, embedder):
    final = "It's 15.4 cedis to the dollar today [1].\n\nSources:\n- [Bank of Ghana](https://bog.gov.gh)"
    agent, llm, searched = _agent(memory, embedder, [
        "The dollar is about 12 cedis, Sir.",                             # from memory: months old
        call("web_search", json.dumps({"query": "dollar to cedi rate today"})), final], [PICKED])
    assert agent.run("what is the dollar rate today?") == final
    assert searched == ["dollar to cedi rate today"]
    note = llm.calls[1]["messages"][-1]["content"]
    assert "changes over time" in note and "Look it up NOW" in note


def test_a_current_fact_that_was_looked_up_goes_straight_out(memory, embedder):
    final = "15.4 cedis [1].\n\nSources:\n- [Bank of Ghana](https://bog.gov.gh)"
    agent, llm, searched = _agent(memory, embedder, [
        call("web_search", json.dumps({"query": "dollar rate"})), final], [PICKED])
    assert agent.run("what is the dollar rate today?") == final and len(llm.calls) == 2


def test_a_timeless_question_is_answered_without_a_lookup(memory, embedder):
    agent, llm, searched = _agent(memory, embedder, ["Paris, Sir."], [])
    assert agent.run("what is the capital of France?") == "Paris, Sir." and len(llm.calls) == 1 and not searched


def test_the_lookup_rule_can_be_switched_off(memory, embedder):
    agent, llm, _ = _agent(memory, embedder, ["About 12 cedis, Sir."], [PICKED])
    agent.fresh_facts = False
    assert agent.run("what is the dollar rate today?") == "About 12 cedis, Sir." and len(llm.calls) == 1


# ---- 3. the dashboard shows and speaks the reply as it's written ----------------------------------------------

def test_the_dashboard_turn_carries_the_reply_so_far(monkeypatch):
    from jarvis.integrations.web import Dashboard
    go, wrote = threading.Event(), threading.Event()

    class Agent_:
        on_event = None

        def run(self, message, progress=None, stream=None):
            stream("Hello Sir. ")
            stream("The rate is 15.4")
            wrote.set()
            go.wait(5)
            return "Hello Sir. The rate is 15.4 cedis."
    app = types.SimpleNamespace(agent=Agent_(), lock=threading.RLock(), cfg={}, router=types.SimpleNamespace(last_used={}))
    d = Dashboard(app)
    tid = d.start_turn("rate?")
    assert wrote.wait(5)
    assert d.turn_state(tid)["partial"] == "Hello Sir. The rate is 15.4"
    go.set()
    for _ in range(200):
        if d.turn_state(tid)["status"] == "done":
            break
        time.sleep(0.01)
    st = d.turn_state(tid)
    assert st["answer"] == "Hello Sir. The rate is 15.4 cedis." and st["partial"] == ""


def test_streaming_to_the_dashboard_can_be_switched_off():
    from jarvis.integrations.web import Dashboard
    got = {}

    class Agent_:
        on_event = None

        def run(self, message, progress=None, **kw):
            got.update(kw)
            return "ok"
    app = types.SimpleNamespace(agent=Agent_(), lock=threading.RLock(), cfg={"dashboard": {"stream_replies": False}},
                                router=types.SimpleNamespace(last_used={}))
    d = Dashboard(app)
    tid = d.start_turn("hi")
    for _ in range(200):
        if d.turn_state(tid)["status"] == "done":
            break
        time.sleep(0.01)
    assert "stream" not in got


def _speaker_js(script: str) -> list[str]:
    """Run the HUD's own speakable/speakLive functions in node with a fake speech engine; -> what was spoken."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = HUD.read_text(encoding="utf-8")
    speakable = re.search(r"function speakable\(t,max\)\{[\s\S]*?\nwindow\.speakable=speakable;", html).group(0)
    live = re.search(r"const SOURCES_LINE=[\s\S]*?\nasync function pollTurn", html).group(0).rsplit("\n", 1)[0]
    prelude = ("const document={title:'Tony'};const window={speechSynthesis:{}};let VOICE=true;let ALOUD=false;const said=[];"
               "function talks(){return VOICE||ALOUD;}function sayNow(t,q){said.push((q?'+':'!')+t);}\n")
    out = subprocess.run([node, "-e", prelude + speakable + "\n" + live + "\n" + script
                          + "\nconsole.log(JSON.stringify(said));"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_each_finished_sentence_is_spoken_as_it_arrives_and_queued_not_cut_off():
    said = _speaker_js("""const sp=liveSpeaker();
      speakLive(sp,"Hello Sir. The rate is 15",false);
      speakLive(sp,"Hello Sir. The rate is 15.4 cedis. It rose",false);
      speakLive(sp,"Hello Sir. The rate is 15.4 cedis. It rose this week.",true);""")
    assert said == ["+Hello Sir.", "+The rate is 15.4 cedis.", "+It rose this week."]


def test_the_sources_list_is_never_read_aloud():
    said = _speaker_js("""const sp=liveSpeaker();
      speakLive(sp,"It's 15.4 cedis [1].\\n\\nSources:\\n- [Bank of Ghana](https://bog.gov.gh)\\n",false);
      speakLive(sp,"It's 15.4 cedis [1].\\n\\nSources:\\n- [Bank of Ghana](https://bog.gov.gh)\\n- more",true);""")
    assert said == ["+It's 15.4 cedis."]


def test_the_page_speaks_the_final_answer_when_it_changed_on_the_way():
    html = HUD.read_text(encoding="utf-8")
    assert "if(!queued)speechSynthesis.cancel()" in html                   # live sentences queue up
    assert "t.answer.startsWith(seen.slice(0,sp.upto))" in html and "speak(t.answer)" in html


# ---- 4. hearing an accent ----------------------------------------------------------------------------------------

def test_the_full_whisper_model_goes_first_with_the_users_names_as_hints(monkeypatch, memory):
    from jarvis.memory.personal import personal
    personal(memory).save_contact("Kofi Mensah")
    from jarvis import dictionary
    dictionary.add(memory, "Ghana Trending", "the user's blog")
    speech.set_hints(lambda: speech.memory_hints(memory))
    seen = {}

    class Transcriptions:
        def create(self, model, file, **kw):
            seen.setdefault("models", []).append(model)
            seen["prompt"] = kw.get("prompt", "")
            seen["language"] = kw.get("language")
            return types.SimpleNamespace(text="call Kofi")

    class OpenAI:
        def __init__(self, **k):
            self.audio = types.SimpleNamespace(transcriptions=Transcriptions())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=OpenAI))
    monkeypatch.setenv("GROQ_API_KEY", "x")
    import yaml
    real = yaml.safe_load((Path(__file__).resolve().parent.parent / "config.yaml").read_text(encoding="utf-8"))["speech"]
    cfg = {"providers": {"groq": {"base_url": "u", "api_key_env": "GROQ_API_KEY"}}, "speech": real}
    assert speech.transcribe(b"a", "v.ogg", cfg) == "call Kofi"
    assert seen["models"] == ["whisper-large-v3"] and seen["language"] == "en"
    assert seen["prompt"].startswith("Tony, Akwasi, Kumasi") and "Kofi Mensah" in seen["prompt"]
    assert "ghana trending" in seen["prompt"].lower()


def test_the_hints_never_repeat_and_stay_within_whispers_limit():
    speech.set_hints(lambda: ["Akwasi", "akwasi"] + [f"Name{i} Surname" for i in range(200)])
    p = speech.hint_prompt("Tony, Akwasi")
    assert p.lower().count("akwasi") == 1 and len(p) <= speech.HINT_CHARS and not p.endswith(",")


# ---- 5. fixing what the dashboard heard --------------------------------------------------------------------------

def test_a_spoken_message_gets_a_fix_button_that_puts_the_words_back_to_correct():
    html = HUD.read_text(encoding="utf-8")
    assert html.count("FROM_VOICE=true;") == 3                            # the tap fallback, hands-free in one breath, recorded speech (Space, mic, "Hey Tony")
    assert "if(spoken)fixButton(mine,msg)" in html
    assert re.search(r'b\.onclick=\(\)=>\{const i=\$\("input"\);i\.value=text;i\.focus\(\);', html)


# ---- search in Tony's Edge window when the free search is busy -------------------------------------------------

class FakeEdge:
    def __init__(self, pages):
        self.pages, self.looked, self.backs = pages, [], []

    def look_and_close(self, url, js):
        self.looked.append(url.split("?")[0])
        return self.pages.get(url.split("?")[0], {})

    def back_to_edge(self, why):
        self.backs.append(why)
        return False


def _real_browser_search(monkeypatch, edge):
    real = web.browser_search.real                                # (conftest blocks it everywhere else)
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda ctx: edge)
    monkeypatch.setattr("jarvis.school.use_edge", lambda ctx: None)
    return real


def test_a_busy_free_search_falls_back_to_google_in_edge(monkeypatch):
    edge = FakeEdge({"https://www.google.com/search": {"url": "https://www.google.com/search?q=x", "results": [
        {"title": "Cedi rate today", "url": "https://bog.gov.gh", "snippet": "1 USD = 15.4 GHS"}]}})
    real = _real_browser_search(monkeypatch, edge)
    from jarvis.skills import web as w
    monkeypatch.setattr(w, "browser_search", real)
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=lambda: (_ for _ in ()).throw(RuntimeError("busy"))))
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = w.WebSearch(SkillContext(config={}, memory=None, router=None)).run("dollar rate")
    assert out == "[1] Cedi rate today\nhttps://bog.gov.gh\n1 USD = 15.4 GHS"
    assert edge.looked == ["https://www.google.com/search"] and edge.backs   # Edge first, if Tony was on Chrome


def test_a_google_robot_check_moves_on_to_bing(monkeypatch):
    edge = FakeEdge({
        "https://www.google.com/search": {"url": "https://www.google.com/sorry/index?continue=x", "results": []},
        "https://www.bing.com/search": {"url": "https://www.bing.com/search?q=x", "results": [
            {"title": "B", "url": "https://b.com", "snippet": "s"}]}})
    real = _real_browser_search(monkeypatch, edge)
    assert real(SkillContext(config={}, memory=None, router=None), "q") == [{"title": "B", "url": "https://b.com",
                                                                            "snippet": "s"}]
    assert edge.looked == ["https://www.google.com/search", "https://www.bing.com/search"]


def test_the_edge_backup_can_be_switched_off(monkeypatch):
    from jarvis.skills import web as w
    monkeypatch.setattr(w, "browser_search", lambda *a: pytest.fail("Edge was used"))
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=lambda: (_ for _ in ()).throw(RuntimeError("busy"))))
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = w.WebSearch(SkillContext(config={"web_search": {"browser_fallback": False}}, memory=None, router=None)).run("q")
    assert "couldn't get web results" in out


def test_the_search_tab_is_tonys_own_and_closed_again():
    import inspect

    from jarvis.integrations.browser import Browser
    src = inspect.getsource(Browser.look_and_close)
    assert "ctx.new_page()" in src and "page.close()" in src and "finally" in src
