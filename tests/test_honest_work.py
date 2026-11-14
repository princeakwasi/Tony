"""'I was making up the status of your files': claims of work no tool did are sent back, and the Blogger draft files
get a real tool (status + import) instead of guesses and offers to write a script."""
from pathlib import Path

import pytest

from conftest import ScriptedLLM, call
from jarvis import blog_files
from jarvis.agent.loop import unbacked_claims
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext
from jarvis.skills.base import take_reports


@pytest.mark.parametrize("text", ["I've synced all 15 files to Blogger.", "Synced them to Blogger.",
                                  "All 3 drafts have been uploaded to Blogger.",
                                  "I published draft 12 and shared it on Facebook and X.",
                                  "I've moved the files to the Blogger folder.", "I installed VLC for you."])
def test_claims_without_a_tool_are_caught(text):
    assert unbacked_claims(text, set())


@pytest.mark.parametrize("text", ["I did not sync anything.", "I can sync these files to Blogger when you're ready.",
                                  "Would you like me to publish them?", "Blogger has 35 drafts.",
                                  "I published it yesterday.", "Your post was published by you on Monday."])
def test_honest_sentences_are_left_alone(text):
    assert not unbacked_claims(text, set())


def test_a_tool_that_really_did_it_backs_the_claim():
    assert not unbacked_claims("I published draft 12.", {"blog_publish"})
    assert not unbacked_claims("I've synced 2 drafts to Blogger.", {"blog_sync_drafts"})


def test_agent_is_sent_back_after_a_made_up_sync(memory, embedder):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM(["I've synced all 15 files to Blogger, Sir.", call("blog_files", '{"action": "status"}'),
                       "I checked: 3 are in Blogger, 12 aren't imported yet."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["blog_files"].run = lambda **k: "I checked 15 file(s): 3 already in Blogger, 12 not known to me yet."
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run("sync my blogger files")
    note = llm.calls[1]["messages"][-1]["content"]
    assert "no tool that does that succeeded" in note and "synced all 15 files to Blogger" in note
    assert "blog_files" in {t["function"]["name"] for t in llm.calls[1]["tools"]}
    assert "synced all 15" not in answer


# ---- the files ---------------------------------------------------------------------------------------------------------

EXPORT = """TITLE: Cedi falls against the dollar
LABELS: Ghana, Economy
TEASER (for Facebook/X): The cedi slipped again this week.

============================================================
POST TEXT (read and review this)
============================================================

The cedi fell to a new low against the dollar on Monday, traders said.

============================================================
HTML (in Blogger: switch the post editor to 'HTML view' and paste this to keep headings and links)
============================================================

<p>The cedi fell to a new low against the dollar on Monday, traders said, as demand for imports rose.</p>
"""


@pytest.fixture
def setup(memory, tmp_path, monkeypatch):
    desk, docs = tmp_path / "Desktop", tmp_path / "Documents"
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: desk)
    monkeypatch.setattr("jarvis.skills.blog.documents_dir", lambda: docs)
    (desk / "Blogger").mkdir(parents=True)
    (docs / "Blogger").mkdir(parents=True)
    pd = personal(memory)
    pub = pd.add_blog_draft(topic="t", title="Gold prices rise", html="<p>x</p>", labels="[]", social="", warnings="")
    pd.update_blog_post(pub, status="published", url="https://ghanadaily.blogspot.com/gold")
    inb = pd.add_blog_draft(topic="t", title="Floods in Accra", html="<p>x</p>", labels="[]", social="", warnings="",
                            remote_id="999")
    (desk / "Blogger" / "001 - Gold prices rise.txt").write_text("TITLE: Gold prices rise\n\nPOST TEXT\n====\n"
                                                                 "Gold prices rose sharply this week in Ghana and abroad.\n")
    (desk / "Blogger" / "002 - Floods in Accra.txt").write_text("TITLE: Floods in Accra\n\nPOST TEXT\n====\n"
                                                                "Heavy rain flooded parts of Accra on Tuesday night.\n")
    (docs / "Blogger" / "Cedi falls.txt").write_text(EXPORT)
    (docs / "Blogger" / "my own post.txt").write_text("Why I love Kumasi\n\nKumasi is green, busy and friendly, "
                                                      "and the food at Kejetia market is the best in the country.\n")
    (docs / "Blogger" / "empty.txt").write_text("hi")
    ctx = SkillContext(config={"blog": {}}, memory=memory, router=None)
    return ctx, pd


def test_status_of_every_file(setup):
    ctx, _ = setup
    res = blog_files.scan(ctx)
    states = {Path(f["file"]).name: f["state"] for f in res["files"]}
    assert states == {"001 - Gold prices rise.txt": "published", "002 - Floods in Accra.txt": "in_blogger",
                      "Cedi falls.txt": "new", "my own post.txt": "new", "empty.txt": "unreadable"}
    out = blog_files.report(res)
    assert "published — https://ghanadaily.blogspot.com/gold" in out and "say 'import the blog files'" in out


def test_export_format_is_read_with_its_html_labels_and_teaser(setup, tmp_path):
    d = blog_files.parse_file(tmp_path / "Documents" / "Blogger" / "Cedi falls.txt")
    assert d["title"] == "Cedi falls against the dollar" and d["labels"] == ["Ghana", "Economy"]
    assert d["html"].startswith("<p>The cedi fell") and d["social"].startswith("The cedi slipped")


def test_import_adds_only_the_new_ones(setup):
    from jarvis.skills.blog import BlogFiles
    ctx, pd = setup
    tool = BlogFiles(ctx)
    assert tool.is_risky({"action": "import"}) and not tool.is_risky({})
    assert "import 2 new file(s)" in tool.describe_call({"action": "import"})
    text, reports = take_reports(tool.run(action="import"))
    titles = [p["title"] for p in pd.blog_posts("draft", limit=50)]
    assert "Cedi falls against the dollar" in titles and "Why I love Kumasi" in titles
    assert any("2 just imported" in r for r in reports)
    again = blog_files.scan(ctx)                                       # the second time they're known
    assert not [f for f in again["files"] if f["state"] == "new"]


def test_the_request_reaches_the_tool(memory, embedder):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    for q in ("sync the files in my blogger folder to blogger", "what's the status of my blog files"):
        assert "blog_files" in [s.name for s in reg.select(q, 6)], q
