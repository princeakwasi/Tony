import datetime as dt
import json
import tarfile
import zipfile

import httpx
import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.memory.knowledge import chunk_text
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills import briefing, contacts, file_ops, info, knowledge_base, memory_skills, money, procedures, research, tasks, utilities


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(memory=memory, config={"files": {"allowed_dirs": [str(tmp_path)]}, "python": {"workdir": str(tmp_path / "ws")},
                                               "money": {"currency": "GHS"}})


@pytest.fixture
def http(monkeypatch):
    def install(routes, text=False):
        def fake(url, params=None, **kw):
            for frag, payload in routes.items():
                if frag in url:
                    if isinstance(payload, int):
                        return httpx.Response(payload, request=httpx.Request("GET", url))
                    kwargs = {"text": payload} if isinstance(payload, str) else {"json": payload}
                    return httpx.Response(200, request=httpx.Request("GET", url), **kwargs)
            return httpx.Response(404, request=httpx.Request("GET", url))
        monkeypatch.setattr("jarvis.skills._http.httpx.get", fake)
    return install


# ---------- knowledge base ----------
def test_chunk_text_respects_size_and_overlap():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(20))
    chunks = chunk_text(text, size=500, overlap=100)
    assert all(len(c) <= 600 for c in chunks) and len(chunks) > 5
    assert chunk_text("x" * 2500, size=1000, overlap=100)[1].startswith("x")


def test_index_and_search_knowledge(ctx, tmp_path):
    docs = tmp_path / "notes"
    docs.mkdir()
    (docs / "biology.md").write_text("Photosynthesis converts light energy into chemical energy in chloroplasts.\n\nMitochondria produce ATP.")
    (docs / "finance.txt").write_text("The mortgage interest rate is fixed at 4.5 percent for ten years.")
    (docs / ".hidden").mkdir()
    (docs / ".hidden" / "secret.md").write_text("should not be indexed")
    out = knowledge_base.IndexDocuments(ctx).run(path="notes")
    assert "Indexed 2 file(s)" in out
    assert "unchanged" in knowledge_base.IndexDocuments(ctx).run(path="notes") and "Indexed 0" in knowledge_base.IndexDocuments(ctx).run(path="notes")
    hits = knowledge_base.SearchKnowledge(ctx).run(query="mortgage interest rate")
    assert hits.startswith("[1] finance.txt")
    assert "secret" not in knowledge_base.ListKnowledge(ctx).run() and "2 document(s)" in knowledge_base.ListKnowledge(ctx).run()


def test_search_knowledge_empty(ctx):
    assert "empty" in knowledge_base.SearchKnowledge(ctx).run(query="x")


# ---------- research ----------
def test_deep_research(ctx, monkeypatch):
    llm = ScriptedLLM(['{"queries": ["q1", "q2"]}', "Answer citing [1] and [2].\nConfidence: medium"])
    ctx.router = Router({"chat": [llm]})
    results = {"q1": [{"title": "A", "href": "https://a.com", "body": "a"}, {"title": "B", "href": "https://b.com", "body": "b"}],
               "q2": [{"title": "A dup", "href": "https://a.com", "body": "a"}, {"title": "C", "href": "https://c.com", "body": "c"}]}
    monkeypatch.setattr(research, "_search", lambda q, n: results[q])
    monkeypatch.setattr(research.FetchPage, "run", lambda self, url, max_chars: f"content of {url}")
    out = research.DeepResearch(ctx).run(question="Is X good?", depth=2)
    assert out.startswith("Answer citing [1]") and out.count("https://a.com") == 1 and "https://c.com" in out
    synth = llm.calls[1]["messages"][0]["content"]
    assert "[1] A (https://a.com)\ncontent of https://a.com" in synth and "[2] A dup" not in synth


def test_summarize_document_map_reduce(ctx, tmp_path):
    (tmp_path / "long.txt").write_text("\n\n".join("Section text " * 100 for _ in range(12)))
    class ByPrompt(ScriptedLLM):
        def chat(self, messages, **kw):
            self.calls.append({"messages": messages})
            from jarvis.llm.client import AssistantMessage
            text = messages[0]["content"]
            return AssistantMessage(content="FINAL SUMMARY" if text.startswith("Combine") else f"part summary {len(self.calls)}")
    llm = ByPrompt([])
    ctx.router = Router({"chat": [llm]})
    out = research.SummarizeDocument(ctx).run(path="long.txt", focus="risks")
    assert out.endswith("FINAL SUMMARY") and "section(s)" in out
    assert "Focus especially on: risks" in llm.calls[-1]["messages"][0]["content"]
    assert len(llm.calls) == 4  # 3 sections mapped + 1 reduce
    assert "Part 3: part summary" in llm.calls[-1]["messages"][0]["content"]


# ---------- procedures & memories ----------
def test_procedures(ctx):
    assert "Learned" in procedures.SaveProcedure(ctx).run(name="Morning routine", steps="1. weather\n2. calendar")
    assert "Updated" in procedures.SaveProcedure(ctx).run(name="morning routine", steps="1. weather\n2. calendar\n3. email")
    out = procedures.GetProcedure(ctx).run(name="morning")
    assert "3. email" in out and "Carry out" in out
    assert "Morning routine" in procedures.ListProcedures(ctx).run()
    with pytest.raises(SkillError, match="Known routines: Morning routine"):
        procedures.GetProcedure(ctx).run(name="evening")
    procedures.DeleteProcedure(ctx).run(name="Morning routine")
    assert procedures.ListProcedures(ctx).run() == "No routines yet."


def test_memory_skills(ctx, memory):
    fid, _ = memory.upsert_fact("User likes jollof rice.")
    assert f"#{fid} User likes jollof" in memory_skills.ListMemories(ctx).run()
    assert "Forgot" in memory_skills.ForgetMemory(ctx).run(memory_id=fid)
    assert memory_skills.ListMemories(ctx).run() == "No memories stored."


# ---------- tasks ----------
def test_tasks_lifecycle(ctx):
    a = tasks.AddTask(ctx)
    a.run(title="Later thing")
    a.run(title="Pay rent", due="yesterday", priority="high", project="home")
    a.run(title="Essay", due="tomorrow", project="school")
    listing = tasks.ListTasks(ctx).run()
    lines = listing.splitlines()
    assert "Pay rent" in lines[0] and "OVERDUE" in lines[0] and "Later thing" in lines[-1]
    assert "Essay" in tasks.ListTasks(ctx).run(project="school") and "Pay rent" not in tasks.ListTasks(ctx).run(project="school")
    assert "Essay" not in tasks.ListTasks(ctx).run(due_within_days=0)
    tasks.UpdateTask(ctx).run(task_id=3, due="2030-01-01", priority="low")
    assert "due 2030-01-01" in tasks.ListTasks(ctx).run(project="school")
    assert tasks.CompleteTask(ctx).run(task_id=2).startswith("Done: Pay rent")
    assert "already done" in tasks.CompleteTask(ctx).run(task_id=2)
    assert "[x] 2. Pay rent" in tasks.ListTasks(ctx).run(status="done")
    tasks.DeleteTask(ctx).run(task_id=1)
    with pytest.raises(SkillError):
        tasks.CompleteTask(ctx).run(task_id=1)


# ---------- contacts ----------
def test_contacts_and_birthdays(ctx):
    soon = dt.date.today() + dt.timedelta(days=3)
    contacts.SaveContact(ctx).run(name="Kofi Mensah", email="kofi@example.com", birthday=f"1990-{soon:%m-%d}")
    assert "Updated" in contacts.SaveContact(ctx).run(name="kofi mensah", phone="+233 20 000 0000")
    found = contacts.FindContact(ctx).run(query="kofi")
    assert "kofi@example.com" in found and "+233" in found
    b = contacts.UpcomingBirthdays(ctx).run(days=7)
    assert "Kofi Mensah" in b and "in 3 days" in b and f"turning {soon.year - 1990}" in b
    with pytest.raises(SkillError):
        contacts.SaveContact(ctx).run(name="X", email="nope")
    assert contacts._norm_birthday("5 March") == "03-05"


# ---------- money ----------
def test_expenses(ctx):
    log = money.LogExpense(ctx)
    log.run(amount=50, category="Food", note="lunch")
    log.run(amount=150, category="transport")
    log.run(amount=10, category="food", currency="usd")
    log.run(amount=999, category="rent", date="2001-01-01")
    rep = money.ExpenseReport(ctx).run(period="this_month")
    assert "200.00 GHS" in rep and "10.00 USD" in rep and "transport" in rep and "rent" not in rep
    assert "75%" in rep
    assert "No expenses" in money.ExpenseReport(ctx).run(category="rent")


def test_period_range():
    t = dt.date(2026, 3, 15)
    assert money.period_range("last_month", t) == (dt.date(2026, 2, 1), dt.date(2026, 2, 28))
    assert money.period_range("this_week", t)[0] == dt.date(2026, 3, 9)


def test_stock_and_crypto(http, ctx):
    http({"stooq.com": "Symbol,Date,Time,Open,High,Low,Close,Volume\nAAPL.US,2026-11-04,22:00:00,200,210,199,205,1000\n",
          "simple/price": {"bitcoin": {"usd": 70000.5, "usd_24h_change": -1.234}}})
    assert "AAPL: 205.00 (+2.50%" in money.StockQuote(ctx).run(symbol="aapl")
    assert "bitcoin: 70,000.5 USD (-1.23% 24h)" == money.CryptoPrice(ctx).run(coin="BTC")
    http({"stooq.com": "Symbol,Date,Time,Open,High,Low,Close,Volume\nZZZ.US,N/D,N/D,N/D,N/D,N/D,N/D,N/D\n"})
    with pytest.raises(SkillError, match="no quote"):
        money.StockQuote(ctx).run(symbol="zzz")


# ---------- info ----------
def test_dictionary(http, ctx):
    http({"dictionaryapi.dev": [{"word": "serene", "phonetic": "/səˈriːn/", "meanings": [
        {"partOfSpeech": "adjective", "definitions": [{"definition": "Calm and peaceful.", "example": "a serene lake"}], "synonyms": ["calm"]}]}]})
    out = info.Dictionary(ctx).run(word="Serene")
    assert "/səˈriːn/" in out and "Calm and peaceful." in out and "Synonyms: calm" in out
    http({"dictionaryapi.dev": 404})
    with pytest.raises(SkillError, match="no dictionary entry"):
        info.Dictionary(ctx).run(word="zzxq")


def test_holidays(http, ctx):
    y = dt.date.today().year
    http({f"PublicHolidays/{y}/GH": [{"date": f"{y}-12-25", "localName": "Christmas Day", "name": "Christmas Day"}],
          f"PublicHolidays/{y + 1}/GH": [{"date": f"{y + 1}-03-06", "localName": "Independence Day", "name": "Independence Day"}]})
    out = info.PublicHolidays(ctx).run(country_code="gh")
    assert "Independence Day" in out
    with pytest.raises(SkillError, match="2-letter"):
        info.PublicHolidays(ctx).run()


def test_arxiv_and_rss(http, ctx):
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><title>arXiv</title><entry><id>http://arxiv.org/abs/1</id>
      <title>Attention Is
      All You Need</title><published>2017-06-12T00:00:00Z</published><summary>Transformers.</summary>
      <author><name>Vaswani</name></author></entry></feed>"""
    rss = """<rss><channel><title>Blog</title><item><title>Post 1</title><link>https://b/1</link>
      <pubDate>Thu, 05 Nov 2026</pubDate><description>&lt;p&gt;Hello&lt;/p&gt;</description></item></channel></rss>"""
    http({"export.arxiv.org": atom, "blog.example": rss})
    a = info.ArxivSearch(ctx).run(query="transformers")
    assert "Attention Is All You Need (2017-06-12)" in a and "Vaswani" in a
    r = info.ReadRss(ctx).run(url="https://blog.example/feed")
    assert r.startswith("Blog") and "Post 1" in r and "Hello" in r and "<p>" not in r
    assert info.parse_feed(atom, 5)[1][0]["link"] == ""


# ---------- files ----------
def test_file_ops(ctx, tmp_path, monkeypatch):
    d = tmp_path / "Downloads"
    d.mkdir()
    for n in ("a.jpg", "b.pdf", "c.mp3", "d.xyz"):
        (d / n).write_text("x")
    (d / "big.bin").write_bytes(b"0" * (2 * 2**20))
    org = file_ops.OrganizeFolder(ctx)
    assert not org.is_risky({"path": "Downloads"}) and org.is_risky({"path": "Downloads", "preview": False})
    assert "Call again" in org.run(path="Downloads")
    assert (d / "a.jpg").exists()
    org.run(path="Downloads", preview=False)
    assert (d / "Images" / "a.jpg").exists() and (d / "Documents" / "b.pdf").exists() and (d / "Other" / "d.xyz").exists()
    assert "big.bin" in file_ops.FindLargeFiles(ctx).run(path="Downloads", min_mb=1)

    file_ops.CreateFolder(ctx).run(path="Archive/2026")
    file_ops.MoveFile(ctx).run(source="Downloads/Images/a.jpg", destination="Archive/2026")
    assert (tmp_path / "Archive/2026/a.jpg").exists()
    with pytest.raises(SkillError, match="outside"):
        file_ops.MoveFile(ctx).run(source="Archive/2026/a.jpg", destination="/tmp/escape.jpg")

    trashed = []
    monkeypatch.setattr("send2trash.send2trash", lambda p: trashed.append(p))
    file_ops.DeleteFile(ctx).run(path="Archive/2026/a.jpg")
    assert trashed and trashed[0].endswith("a.jpg")
    with pytest.raises(SkillError, match="root"):
        file_ops.DeleteFile(ctx).run(path=str(tmp_path))


def test_zip_and_extract(ctx, tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "x.txt").write_text("hi")
    out = file_ops.ZipFiles(ctx).run(paths=["proj"], output="backup")
    assert "backup.zip" in out and "1 files" in out
    res = file_ops.ExtractArchive(ctx).run(path="backup.zip")
    assert (tmp_path / "backup" / "proj" / "x.txt").read_text() == "hi" and "1 items" in res
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../escaped.txt", "pwned")
    with pytest.raises(SkillError, match="unsafe"):
        file_ops.ExtractArchive(ctx).run(path="evil.zip")
    assert not (tmp_path.parent / "escaped.txt").exists()
    t = tmp_path / "a.tar.gz"
    with tarfile.open(t, "w:gz") as tf:
        tf.add(tmp_path / "proj" / "x.txt", arcname="x.txt")
    file_ops.ExtractArchive(ctx).run(path="a.tar.gz", destination="untarred")
    assert (tmp_path / "untarred" / "x.txt").exists()


# ---------- utilities ----------
def test_qr_code(ctx, tmp_path):
    out = utilities.QrCode(ctx).run(content="https://example.com", filename="site")
    assert (tmp_path / "ws" / "site.png").exists() and "site.png" in out


def test_http_request(ctx, monkeypatch):
    seen = []

    def fake(method, url, headers=None, json=None, **kw):
        seen.append((method, json))
        return httpx.Response(201, json={"ok": True}, request=httpx.Request(method, url))
    monkeypatch.setattr("jarvis.skills.utilities.httpx.request", fake)
    h = utilities.HttpRequest(ctx)
    assert not h.is_risky({"url": "u"}) and h.is_risky({"url": "u", "method": "POST"})
    out = h.run(url="https://api.x/items", method="POST", json_body={"a": 1})
    assert out.startswith("HTTP 201") and '"ok": true' in out and seen == [("POST", {"a": 1})]


def test_random_pick(ctx):
    r = utilities.RandomPick(ctx)
    assert r.run(action="coin") in {"heads", "tails"}
    assert "total" in r.run(action="dice", count=3)
    assert 1 <= int(r.run(action="number", min=1, max=3)) <= 3
    assert sorted(r.run(action="shuffle", options=["a", "b", "c"]).split(", ")) == ["a", "b", "c"]
    with pytest.raises(SkillError):
        r.run(action="choose")


@pytest.mark.parametrize("op,expr,var,want", [
    ("solve", "x^2 - 5x + 6 = 0", "", "[2, 3]"), ("differentiate", "sin(x)*x", "x", "x*cos(x) + sin(x)"),
    ("integrate", "2*x", "x", "x**2"), ("factor", "x^2 - 1", "", "(x - 1)*(x + 1)"), ("evaluate", "sqrt(2)", "", "1.41421356237310"),
])
def test_solve_math(ctx, op, expr, var, want):
    assert want in utilities.SolveMath(ctx).run(operation=op, expression=expr, variable=var)


@pytest.mark.parametrize("bad", ["__import__('os').system('id')", "x.__class__", "open('f')", "(1).real", "os"])
def test_solve_math_blocks_code(ctx, bad):
    with pytest.raises(SkillError, match="unsupported"):
        utilities.SolveMath(ctx).run(operation="simplify", expression=bad)


# ---------- briefing ----------
def test_daily_briefing_skips_unconfigured(ctx, monkeypatch):
    tasks.AddTask(ctx).run(title="Submit form", due="today")
    monkeypatch.setattr(briefing.News, "run", lambda self, **kw: "- Headline A")
    out = briefing.DailyBriefing(ctx).run()
    assert "Here's your brief for" in out.splitlines()[0] and "Due today: Submit form" in out and "Headline A" in out
    assert "Weather" not in out and "email" not in out.lower().split("headlines")[0]  # unconfigured sections skipped


# ---------- sticky skill selection ----------
def test_sticky_skills_carry_over_to_follow_up(memory, embedder):
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    picked = reg.select("and the other one too", k=3, sticky=["unit_convert"])
    assert [s.name for s in picked if not s.always_offer][0] == "unit_convert"

    llm = ScriptedLLM([call("calculator", '{"expression": "2+2"}'), "4", "ok"])
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]}), reg, memory, lambda d: True,
                  top_k_skills=3, learn=False)
    agent.run("2+2")
    agent.run("and that again please")
    offered = [t["function"]["name"] for t in llm.calls[-1]["tools"]]
    assert "calculator" in offered


def test_tasks_removed_or_done_by_name_without_listing_first(ctx):
    import re

    import pytest

    from jarvis.skills.base import SkillError
    a = tasks.AddTask(ctx)
    a.run(title="Send love quote to girlfriend", due="yesterday")
    a.run(title="Send invoice to client")
    a.run(title="Buy airtime")
    out = tasks.DeleteTask(ctx).run(task="love quote")
    assert "Removed the task 'Send love quote to girlfriend'" in out and "love quote" not in tasks.ListTasks(ctx).run()
    assert tasks.CompleteTask(ctx).run(task="the airtime task").startswith("Done: Buy airtime")
    a.run(title="Send report to boss")
    with pytest.raises(SkillError, match="several tasks match") as e:
        tasks.DeleteTask(ctx).run(task="send")
    assert "Send invoice to client" in str(e.value) and "Send report to boss" in str(e.value)
    with pytest.raises(SkillError, match="no open task matches"):
        tasks.DeleteTask(ctx).run(task="zebra")
    assert not tasks.DeleteTask.risky
    for q in ("remove this from the dashboard", "delete the overdue task", "clear that task please"):
        assert re.search(tasks.DeleteTask.triggers, q, re.I), q
    assert re.search(tasks.CompleteTask.triggers, "mark the love quote task as done", re.I)
