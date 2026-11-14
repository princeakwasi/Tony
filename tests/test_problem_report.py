"""'Send me a problem report': one file with the real errors and answers (secrets removed), sent to the user to
forward, so problems are fixed from facts instead of guesses."""
import re

from conftest import ScriptedLLM, call
from jarvis import channels, diagnostics
from jarvis.skills import SkillContext


def agent_with(memory, embedder, replies):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    return Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False), reg, router


def test_tool_errors_and_turns_are_recorded_word_for_word(memory, embedder):
    agent, reg, _ = agent_with(memory, embedder, [call("share_blog_post", '{"draft_id": 7}'), "X didn't post."])
    from jarvis.skills.base import SkillError

    def fails(**k):
        raise SkillError("X: NOT posted (pressed Post, but the post isn't on your profile)")
    reg.skills["share_blog_post"].run = fails
    agent.run("share the influencer post on X")
    err = diagnostics._rows(memory, diagnostics.ERRORS)[-1]
    assert err["tool"] == "share_blog_post" and "isn't on your profile" in err["error"]
    assert err["asked"] == "share the influencer post on X" and '"draft_id": 7' in err["args"]
    turn = diagnostics._rows(memory, diagnostics.TURNS)[-1]
    assert turn["asked"] == "share the influencer post on X" and turn["answer"] == "X didn't post."


def test_secrets_never_reach_the_report(memory):
    diagnostics.record_error(memory, "connect_google", {"token": "abc"}, "failed with access_token=EAABsecret123 and "
                             "Authorization: Bearer abcdefgh12345", "my key gsk_abcdefghijklmnopqrstuvwxyz0123")
    text = diagnostics.build_report({}, memory)
    assert "EAABsecret123" not in text and "abcdefgh12345" not in text and "gsk_abcdef" not in text
    assert text.count("[removed]") >= 3


def test_the_report_has_every_section(memory):
    diagnostics.record_turn(memory, "test call", "NO call was made yet", "groq/x", ["call_me"], 4.2)
    text = diagnostics.build_report({"blog": {"blogger_blog_id": "1"}}, memory)
    for head in ("Summary", "Version", "Recent tool errors", "Recent conversation", "AI models", "Speed",
                 "Facebook/X shares waiting", "Telegram calls", "Settings (no secrets)", "Computer", "End of the log file"):
        assert f"=== {head}" in text, head
    assert "USER: test call" in text and "TONY: NO call was made yet" in text
    assert re.search(r"GROQ_API_KEY is (set|missing)", text)


def test_send_me_a_problem_report_sends_the_file(memory, tmp_path):
    from jarvis.skills.system import ProblemReport
    diagnostics.record_error(memory, "share_blog_post", {}, "ERROR: X: NOT posted", "share it")
    sent = []
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append((p, c)) or "Telegram",
                        "confirm": lambda s, d: True, "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        out = ProblemReport(SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory)).run()
    finally:
        channels.use(None)
    assert sent and sent[0][0].endswith(".txt") and "1 tool error(s) recorded, most from: share_blog_post (1)" in out
    assert "sent it to you on Telegram" in out


def test_the_request_is_answered_directly():
    from jarvis.skills.system import ProblemReport
    for q in ("Tony, send me a problem report", "send me the logs", "diagnostics report please"):
        assert re.search(ProblemReport.direct, q, re.I), q
