"""Nothing goes out under the user's name with made-up claims: the IAPWE application had invented view counts, a
"high-traffic" blog, a link to a post that doesn't exist and an "attached" sample that wasn't attached."""
import pytest

from conftest import ScriptedLLM, call
from jarvis.skills import SkillContext
from jarvis.skills import honesty

FACTS = {"url": "https://storyhubentertainment.blogspot.com/", "live_posts": 12, "views_all": 308,
         "recent": [("Messi wins second straight MLS Golden Boot", "https://storyhubentertainment.blogspot.com/2026/11/messi.html")]}

APPLICATION = """I currently manage a high-traffic news site (storyhubentertainment.blogspot.com) where I produce daily articles.
Portfolio Highlights
* 35+ published news articles on my blog, each with > 1,000 views in the first week.
* Recent piece on "AI in Everyday Life" (link: https://storyhubentertainment.blogspot.com/ai-everyday-life) - 1,200+ views.
* Sample article (attached) on "Sustainable Fashion Trends".
Best regards,
Akwasi Boateng
[Email] | [Phone] | [Blog URL]"""


class Http:
    def get(self, url, **kw):
        code = 404 if "ai-everyday-life" in url else 200
        return type("R", (), {"status_code": code})()


def test_the_iapwe_application_is_caught():
    problems = "\n".join(honesty.check_claims(None, APPLICATION, http=Http(), facts=FACTS))
    assert "says something is attached, but nothing is attached" in problems
    assert "placeholders to fill in: [Blog URL], [Email], [Phone]" in problems
    assert "ai-everyday-life doesn't open (404)" in problems
    assert "“1,000 views”" in problems and "308 views in total" in problems
    assert "calls the blog “high-traffic”" in problems
    assert "“35+ published news articles”" in problems and "12 published posts" in problems


def test_a_true_application_passes():
    honest = ("I run a news blog (https://storyhubentertainment.blogspot.com/) with 12 published posts, for example "
              "https://storyhubentertainment.blogspot.com/2026/11/messi.html. I'd be glad to do a short paid trial.")
    assert honesty.check_claims(None, honest, http=Http(), facts=FACTS) == []


def email_ctx(memory, configured=True):
    cfg = {"email": {"address": "me@gmail.com"}} if configured else {}
    return SkillContext(config=cfg, memory=memory, router=None)


def test_email_not_set_up_is_said_before_asking_approval(memory, monkeypatch):
    from jarvis.skills.email_skills import SendEmail
    monkeypatch.delenv("JARVIS_EMAIL_PASSWORD", raising=False)
    msg = SendEmail(email_ctx(memory, configured=False)).precheck({"to": "a@b.com", "subject": "s", "body": "hi"})
    assert msg.startswith("email not set up") and "don't ask them to approve" in msg


def test_made_up_claims_never_reach_the_approval_box(memory, embedder, monkeypatch):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "x")
    monkeypatch.setattr(honesty, "blog_facts", lambda ctx: FACTS)
    monkeypatch.setattr(honesty, "link_problem", lambda url, http=None:
                        f"the link {url} doesn't open (404): it doesn't exist" if "ai-everyday" in url else None)
    import json
    llm = ScriptedLLM([call("send_email", json.dumps({"to": "write@iapwe.org", "subject": "Application", "body": APPLICATION})),
                       "I fixed the claims."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(email_ctx(memory), embedder)
    asked = []
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: asked.append(d) or True, learn=False)
    a.run("search for their email and send it")
    assert asked == []                                                # the user was never asked to approve it
    note = llm.calls[1]["messages"][-1]["content"]
    assert "not shown to the user for approval" in note and "What's true: The user runs the blog" in note
    assert "308 views in total so far" in note


def test_proposals_get_the_real_blog_facts(memory, monkeypatch):
    from jarvis.skills import business
    monkeypatch.setattr(honesty, "blog_facts", lambda ctx: FACTS)
    prof = business._profile(SkillContext(config={}, memory=memory, router=None), "writer")
    assert "12 published posts, 308 views in total so far" in prof and "messi.html" in prof


def test_pay_to_join_leads_are_flagged():
    from jarvis.skills.business import caution_for
    assert "IAPWE is a paid-membership" in caution_for({"company": "IAPWE", "url": "https://iapwe.org/jobs"})
    assert "mentions a fee" in caution_for({"company": "X", "summary": "A small registration fee applies."})
    assert caution_for({"company": "iMerit", "summary": "Annotate videos."}) == ""


def test_an_instruction_instead_of_yes_no_cancels_and_becomes_the_next_request(memory):
    import queue
    import threading

    from jarvis.integrations import telegram as tg
    bot = tg.TelegramBot.__new__(tg.TelegramBot)
    bot.app = type("A", (), {"cfg": {}})()
    bot.pending, sent = {}, []
    bot.send = lambda chat, text, buttons=None: sent.append(text)
    bot.jobs = queue.Queue()
    p = tg._Pending(chat_id=5, kind="confirm") if hasattr(tg, "_Pending") else None
    if p is None:
        pytest.skip("no _Pending type")
    bot.pending["t"] = p
    assert bot._answer_pending(5, "Let me look professional and looks like I sent it") is False
    assert p.event.is_set() and p.result is False and sent[-1].startswith("❌ Not done.")
    bot.pending["u"] = q = tg._Pending(chat_id=5, kind="confirm")
    assert bot._answer_pending(5, "hmm") is True and not q.event.is_set()          # too short to be an instruction
