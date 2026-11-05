import pytest

from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills.calculator import safe_eval
from jarvis.skills.files import ReadFile, WriteFile
from jarvis.skills.web import html_to_text


def test_discovery_finds_all_starter_skills(memory, embedder):
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    assert {"web_search", "fetch_page", "calculator", "read_file", "list_dir", "search_files", "write_file",
            "run_shell", "system_status", "open_url", "add_note", "search_notes", "delete_note",
            "remember", "recall", "weather", "currency_convert", "wikipedia", "news", "world_clock",
            "date_calc", "read_document", "run_python", "open_app", "set_reminder", "list_reminders",
            "cancel_reminder", "look_at_screen", "describe_image", "check_email", "read_email", "send_email",
            "calendar_events", "youtube_transcript", "read_clipboard", "copy_to_clipboard", "generate_password",
            "media_control", "top_processes", "kill_process", "unit_convert", "download_file"} <= set(reg.skills)


def test_selection_ranks_relevant_skill_first(memory, embedder):
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    picked = reg.select("evaluate this math expression", k=3)
    assert {"web_search", "ask_user"} <= {s.name for s in picked}  # always offered
    ranked = [s.name for s in picked if not s.always_offer]
    assert ranked[0] == "calculator" and len(ranked) == 3


def test_selection_keyword_fallback_without_embeddings(memory):
    reg = SkillRegistry.discover(SkillContext(memory=memory))
    assert [s.name for s in reg.select("convert dollars to euros", k=3) if not s.always_offer][0] == "currency_convert"


def test_validate_reports_missing_and_wrong_types(memory):
    reg = SkillRegistry.discover(SkillContext(memory=memory))
    assert reg.validate("calculator", {}) and "expression" in reg.validate("calculator", {})[0]
    assert reg.validate("web_search", {"query": "x", "max_results": "five"})
    assert reg.validate("web_search", {"query": "x"}) == []


@pytest.mark.parametrize("expr,want", [("2+3*4", 14), ("2^10", 1024), ("sqrt(16)", 4.0), ("0.175*240", 42.0), ("-(3)", -3)])
def test_calculator(expr, want):
    assert safe_eval(expr) == pytest.approx(want)


@pytest.mark.parametrize("expr", ["__import__('os')", "open('x')", "(1).__class__", "9**99999", "1/0"])
def test_calculator_rejects_unsafe_or_bad(expr):
    with pytest.raises(SkillError):
        safe_eval(expr)


def test_file_sandbox(tmp_path):
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}})
    w, r = WriteFile(ctx), ReadFile(ctx)
    w.run(path="sub/a.txt", content="hello")
    assert r.run(path="sub/a.txt") == "hello"
    with pytest.raises(SkillError):
        r.run(path="../../etc/passwd")
    with pytest.raises(SkillError):
        r.run(path="/etc/passwd")


def test_html_to_text_strips_chrome():
    html = "<html><nav>menu</nav><script>x()</script><article><h1>Title</h1><p>Body text</p></article></html>"
    assert html_to_text(html) == "Title\nBody text"
