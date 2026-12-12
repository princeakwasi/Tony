"""What Tony's own learning review said kept going wrong: broken create_skill calls, retrying the same failed call,
made-up tool names, a missing weather location, email setup, and Blogger drafts in the wrong shape."""
import json
import os

import httpx
import pytest
import yaml

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.parsing import parse_arguments
from jarvis.config import find_secret
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills import blog, weather
from jarvis.skills.custom import normalize_skill_source, validate_skill_source
from jarvis.skills.meta import CreateSkill

_agents = []


@pytest.fixture(autouse=True)
def _drain_background():
    yield
    for a in _agents:
        a.wait_background(5)
    _agents.clear()


def make_agent(memory, embedder, replies, config=None):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    reg = SkillRegistry.discover(SkillContext(config=config if config is not None else {}, memory=memory, router=router),
                                 embedder)
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=20, learn=False)
    _agents.append(agent)
    return agent, llm


def tool_msgs(llm, i=-1):
    return [m for m in llm.calls[i]["messages"] if m["role"] == "tool"]


# ---------- create_skill: the arguments and the code as models really send them ----------
SKILL = '''from jarvis.skills.base import Skill


class Shout(Skill):
    name = "shout"
    description = "Say something loudly."
    parameters = {"type": "object", "properties": {"text": {"type": "string"}, "twice": {"type": "boolean", "default": false},
                  "suffix": {"type": "string", "default": null}}, "required": ["text"]}

    def run(self, text: str, twice: bool = False, suffix: str = "") -> str:
        out = text.upper() + (suffix or "")
        return f"{out} {out}" if twice else out
'''


def test_tool_arguments_with_raw_newlines_or_stray_backslashes_still_parse():
    args, err = parse_arguments('{"code": "line one\nline two", "name": "x"}')     # a real newline inside a string
    assert err is None and args["code"] == "line one\nline two"
    args, err = parse_arguments(r'{"code": "re.findall(\"\d+\", s)"}')              # \d isn't a JSON escape
    assert err is None and args["code"] == r're.findall("\d+", s)'
    args, err = parse_arguments(r'{"a": "C:\\temp and \w"}')                         # a proper \\ next to a stray \w
    assert err is None and args["a"] == r"C:\temp and \w"
    assert parse_arguments('{"code": "unfinished')[1]                                # really broken: still an error


def test_skill_code_in_a_fence_with_json_true_false_null_is_repaired():
    assert validate_skill_source(SKILL)["errors"]                                    # `false`/`null` aren't Python
    fixed = normalize_skill_source("```python\n" + SKILL + "```")
    assert not validate_skill_source(fixed)["errors"]
    assert '"default": False' in fixed and '"default": None' in fixed
    keeps = normalize_skill_source('x = "true"\ny = self.ctx.true\n')               # a string, an attribute: untouched
    assert keeps == 'x = "true"\ny = self.ctx.true\n'
    one_line = SKILL.replace("false", "False").replace("null", "None").replace("\n", "\\n").replace('"', '\\"')
    assert not validate_skill_source(normalize_skill_source(one_line))["errors"]    # sent with \n instead of newlines


def test_create_skill_installs_code_sent_in_a_fence_with_json_literals(memory, embedder, tmp_path):
    cfg = {"self_extend": {"enabled": True, "dir": str(tmp_path / "skills")}}
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory), embedder)
    ctx = SkillContext(config=cfg, memory=memory, registry=reg)
    out = CreateSkill(ctx).run(name="shout", description="Shout.", code="```python\n" + SKILL + "\n```")
    assert "Installed new skill 'shout'" in out
    assert reg.get("shout").run(text="hi", twice=True) == "HI HI"


# ---------- retrying blindly, made-up tools, missing values ----------
def test_a_made_up_tool_name_gets_real_tools_suggested(memory, embedder):
    agent, llm = make_agent(memory, embedder, [call("weather_forecast", '{"location": "Accra"}'), "ok"])
    agent.run("will it rain in Accra")
    said = tool_msgs(llm)[0]["content"]
    assert "no tool called 'weather_forecast'" in said and "weather" in said.split("may do it:")[1]
    assert "Never call a tool name you made up" in said


def test_a_missing_required_value_means_ask_the_user(memory, embedder):
    agent, llm = make_agent(memory, embedder, [call("read_email", "{}"), "ok"])
    agent.run("read that email")
    said = tool_msgs(llm)[0]["content"]
    assert "invalid arguments for read_email" in said and "ask_user" in said
    agent2, llm2 = make_agent(memory, embedder, [call("calculator", '{"expr": "1+1"}'), "ok"])
    agent2.run("1+1")
    said2 = tool_msgs(llm2)[0]["content"]
    assert "ask_user" not in said2 and "no argument 'expr'" in said2 and "expression" in said2   # a wrong name


def test_the_same_call_failing_the_same_way_again_says_stop_retrying(memory, embedder):
    bad = '{"email_id": "abc"}'
    agent, llm = make_agent(memory, embedder, [call("read_email", bad), "ok", call("read_email", bad), "ok",
                                               call("read_email", '{"email_id": "xyz"}'), "ok"])
    agent.run("read the email")
    first = tool_msgs(llm, 1)[0]["content"]
    assert first.startswith("ERROR: email_id must be") and "already failed" not in first
    agent.run("try reading it again")                               # a later message: the same call, the same failure
    again = tool_msgs(llm, 3)[-1]["content"]
    assert again.startswith("ERROR: email_id must be") and "already failed the same way" in again
    assert "don't retry it" in again
    agent.run("and that one")                                       # a different call isn't flagged
    assert "already failed" not in tool_msgs(llm, 5)[-1]["content"]


def test_a_retry_that_now_works_is_not_flagged(memory, embedder, monkeypatch):
    agent, _ = make_agent(memory, embedder, [])
    assert "already failed" not in agent._failed_again("k", "ERROR: offline")
    assert "already failed" in agent._failed_again("k", "ERROR: offline")
    assert "already failed" not in agent._failed_again("k", "ERROR: a different problem")
    clock = [1000.0]
    monkeypatch.setattr("jarvis.agent.loop.time.time", lambda: clock[0])
    agent._failed_again("j", "ERROR: x")
    clock[0] += 3600                                                # long ago: worth one fresh try
    assert "already failed" not in agent._failed_again("j", "ERROR: x")


# ---------- weather: a home location, remembered ----------
FORECAST = {
    "current": {"temperature_2m": 29.1, "apparent_temperature": 33.0, "relative_humidity_2m": 78,
                "precipitation": 0, "weather_code": 2, "wind_speed_10m": 12},
    "daily": {"time": ["2026-12-12"], "weather_code": [61], "temperature_2m_max": [31],
              "temperature_2m_min": [24], "precipitation_probability_max": [70]},
}


@pytest.fixture
def web(monkeypatch):
    weather._GUESS.clear()
    seen = []

    def install(routes):
        def get(url, params=None, **kw):
            seen.append((url, params))
            for frag, payload in routes.items():
                if frag in url:
                    return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
            return httpx.Response(404, request=httpx.Request("GET", url))
        monkeypatch.setattr("jarvis.skills._http.httpx.get", get)
        return seen
    yield install
    weather._GUESS.clear()


def geo(name, country="Ghana"):
    return {"results": [{"name": name, "country": country, "latitude": 6.7, "longitude": -1.6}]}


def test_weather_remembers_the_home_town_it_is_told(web, tmp_path):
    seen = web({"geocoding-api": geo("Kumasi"), "api.open-meteo.com": FORECAST})
    ctx = SkillContext(config={"user": {"location": ""}})
    out = weather.Weather(ctx).run(location="Kumasi", remember_as_home=True, days=1)
    assert "Kumasi, Ghana now" in out and "Saved Kumasi, Ghana as your home" in out
    assert ctx.config["user"]["location"] == "Kumasi"                               # in use straight away
    saved = yaml.safe_load(open(os.environ["JARVIS_USER_CONFIG"], encoding="utf-8"))
    assert saved["user"]["location"] == "Kumasi"                                    # and kept after a restart
    seen.clear()
    assert "Kumasi, Ghana now" in weather.Weather(ctx).run(days=1)                  # no place named: home
    assert seen[0][1]["name"] == "Kumasi"


def test_a_place_that_does_not_exist_is_not_remembered(web):
    web({"geocoding-api": {"results": []}})
    ctx = SkillContext(config={"user": {"location": ""}})
    with pytest.raises(SkillError, match="couldn't find"):
        weather.Weather(ctx).run(location="Nowhereville", remember_as_home=True)
    assert ctx.config["user"]["location"] == ""


def test_no_home_yet_uses_a_stated_guess_from_the_connection(web):
    web({"ipapi.co": {"city": "Accra", "region": "Greater Accra", "country_name": "Ghana"},
         "geocoding-api": geo("Accra"), "api.open-meteo.com": FORECAST})
    out = weather.Weather(SkillContext(config={})).run(days=1)
    assert "Accra, Ghana now" in out and "guessed from your internet connection" in out
    assert "remember_as_home=true" in out


def test_no_home_and_no_guess_says_to_ask_the_user(web):
    web({})                                                         # both lookups fail
    with pytest.raises(SkillError, match="ask the user which city"):
        weather.Weather(SkillContext(config={})).run()


# ---------- email: the app password pasted in chat ----------
APP_PW = "abcd efgh ijkl mnop"


def test_a_gmail_app_password_is_recognised_only_after_the_words_app_password():
    assert find_secret(f"my gmail app password is {APP_PW}") == ("JARVIS_EMAIL_PASSWORD", "abcdefghijklmnop")
    assert find_secret("App-Password: abcdefghijklmnop") == ("JARVIS_EMAIL_PASSWORD", "abcdefghijklmnop")
    assert find_secret("check my email: what does this mean") is None              # four short words aren't a key
    assert find_secret("my gmail is misunderstanding everything") is None
    assert find_secret("app password abcd efgh ijkl mnopq") is None                # 17 letters: not one


class FakeIMAP:
    logins = []
    refuse = False

    def __init__(self, host, timeout=None):
        self.host = host

    def login(self, user, pw):
        if FakeIMAP.refuse:
            import imaplib
            raise imaplib.IMAP4.error(f"[AUTHENTICATIONFAILED] Invalid credentials {pw}")
        FakeIMAP.logins.append((user, pw))

    def select(self, *a, **k):
        return "OK", [b"1"]

    def logout(self):
        pass


@pytest.fixture
def mailbox(monkeypatch, tmp_path):
    FakeIMAP.logins, FakeIMAP.refuse = [], False
    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeIMAP)
    monkeypatch.delenv("JARVIS_EMAIL_PASSWORD", raising=False)

    def save(k, v):
        os.environ[k] = v
        return tmp_path / "env"
    monkeypatch.setattr("jarvis.config.set_env_value", save)
    yield FakeIMAP
    os.environ.pop("JARVIS_EMAIL_PASSWORD", None)


def test_app_password_and_address_in_one_message_set_up_email_and_get_checked(memory, embedder, mailbox):
    cfg = {"email": {"address": "", "password_env": "JARVIS_EMAIL_PASSWORD", "imap_host": "imap.gmail.com"}}
    agent, llm = make_agent(memory, embedder, ["should not be called"], config=cfg)
    out = agent.run(f"my gmail is someone.test@gmail.com and the app password is {APP_PW}")
    assert "Saved your Gmail app password" in out and "someone.test@gmail.com" in out and "I can open your inbox" in out
    assert mailbox.logins == [("someone.test@gmail.com", "abcdefghijklmnop")]
    assert cfg["email"]["address"] == "someone.test@gmail.com"
    saved = yaml.safe_load(open(os.environ["JARVIS_USER_CONFIG"], encoding="utf-8"))
    assert saved["email"]["address"] == "someone.test@gmail.com"
    assert llm.calls == []
    everything = " ".join(m["content"] for m in memory.session_transcript(agent.session_id))
    assert "abcd" not in everything and "abcdefghijklmnop" not in everything


def test_app_password_alone_asks_for_the_address_and_takes_it_next(memory, embedder, mailbox):
    cfg = {"email": {"address": ""}}
    agent, llm = make_agent(memory, embedder, ["should not be called"], config=cfg)
    out = agent.run(f"app password: {APP_PW}")
    assert "send me the Gmail address" in out and mailbox.logins == []
    out = agent.run("someone.test@gmail.com")
    assert "someone.test@gmail.com" in out and "I can open your inbox" in out
    assert mailbox.logins == [("someone.test@gmail.com", "abcdefghijklmnop")] and llm.calls == []


def test_a_refused_app_password_is_said_at_once_without_echoing_it(memory, embedder, mailbox):
    mailbox.refuse = True
    cfg = {"email": {"address": "someone.test@gmail.com"}}
    agent, _ = make_agent(memory, embedder, [], config=cfg)
    out = agent.run(f"here's the app password {APP_PW}")
    assert "Gmail didn't let me in" in out and "AUTHENTICATIONFAILED" in out
    assert "abcdefghijklmnop" not in out and "[hidden]" in out


def test_an_email_address_is_only_taken_right_after_it_was_asked_for(memory, embedder, mailbox):
    agent, llm = make_agent(memory, embedder, ["Sure."], config={"email": {"address": ""}})
    assert agent.run("send it to someone.test@gmail.com") == "Sure."            # an ordinary message: the model
    assert llm.calls


# ---------- Blogger drafts in the shape models really write them ----------
BODY_HTML = ("<h2>What happened</h2><p>" + "The central bank sold dollars to commercial banks this week. " * 6
             + "</p><h2>Sources</h2><ul><li><a href=\"https://citi/x\">Citi</a></li></ul>")


def test_a_fenced_draft_with_bold_labels_parses():
    raw = ("```\n**Title:** Why the cedi is gaining this week\n**Meta:** The cedi rose.\n**Labels:** Ghana, Economy\n"
           "**Social:** The cedi had a good week.\n**Body:**\n" + BODY_HTML + "\n```")
    d = blog.parse_draft(raw)
    assert d["title"] == "Why the cedi is gaining this week" and d["labels"] == ["Ghana", "Economy"]
    assert d["meta"] == "The cedi rose." and d["social"] == "The cedi had a good week." and "<h2>" in d["html"]


def test_a_markdown_draft_with_no_title_line_uses_its_heading():
    md = ("Here's the post:\n\n# Cedi gains against the dollar\n\n"
          + "The central bank sold **dollars** to banks this week. " * 6
          + "\n\n## Sources\n\n- [Citi Newsroom](https://citi/x)\n- [Joy](https://joy/y)\n")
    d = blog.parse_draft(md)
    assert d["title"] == "Cedi gains against the dollar"
    assert "<strong>dollars</strong>" in d["html"] and "<h2>Sources</h2>" in d["html"]
    assert '<a href="https://citi/x"' in d["html"] and "<li>" in d["html"]
    assert "Cedi gains against the dollar" not in d["html"]                    # not twice


def test_a_tags_line_deep_inside_the_post_is_not_a_label_line():
    raw = ("TITLE: Cedi gains\nMETA: m\nSOCIAL: s\nBODY:\n<p>" + "Words about the cedi this week. " * 15 + "</p>\n"
           "<p>Tags: these are words in the post</p>\n<p>" + "More words. " * 5 + "</p>")
    d = blog.parse_draft(raw)
    assert "Tags: these are words in the post" in d["html"] and d["labels"] == []


def test_a_draft_in_the_wrong_shape_gets_one_more_try(monkeypatch, memory, tmp_path):
    good = "TITLE: Cedi gains\nMETA: m\nLABELS: Ghana\nSOCIAL: s\nBODY:\n" + BODY_HTML
    llm = ScriptedLLM(["Sorry, I can't format that.", good])
    d = blog.write_draft(Router({"chat": [llm]}), "write the post")
    assert d["title"] == "Cedi gains"
    assert "couldn't be used" in llm.calls[1]["messages"][0]["content"]
    with pytest.raises(SkillError, match="unusable draft twice"):
        blog.write_draft(Router({"chat": [ScriptedLLM(["no", "still no"])]}), "write the post")
