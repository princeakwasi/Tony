"""'Undo that': Tony takes back his own last action (a file he wrote, a move, a folder, a Blogger draft) — only
things he did and recorded, only with approval, and only once."""
import pytest

from jarvis import undo
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.file_ops import CreateFolder, MoveFile
from jarvis.skills.files import WriteFile
from jarvis.skills.undo_skill import Undo


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]},
                                "python": {"workdir": str(tmp_path)}}, memory=memory)


def test_undo_a_new_file_removes_it(ctx, tmp_path):
    WriteFile(ctx).run(path="note.txt", content="hello")
    assert (tmp_path / "note.txt").read_text() == "hello"
    out = Undo(ctx).run()
    assert "took that back" in out and not (tmp_path / "note.txt").exists()


def test_undo_an_overwrite_restores_the_old_contents(ctx, tmp_path):
    f = tmp_path / "note.txt"
    f.write_text("original")
    WriteFile(ctx).run(path="note.txt", content="changed")
    assert f.read_text() == "changed"
    Undo(ctx).run()
    assert f.read_text() == "original"


def test_undo_a_move_puts_it_back(ctx, tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x")
    MoveFile(ctx).run(source="a.txt", destination="b.txt")
    assert not src.exists() and (tmp_path / "b.txt").exists()
    Undo(ctx).run()
    assert src.exists() and not (tmp_path / "b.txt").exists()


def test_undo_a_new_folder_removes_it(ctx, tmp_path):
    CreateFolder(ctx).run(path="stuff")
    assert (tmp_path / "stuff").is_dir()
    Undo(ctx).run()
    assert not (tmp_path / "stuff").exists()


def test_a_folder_that_filled_up_is_not_removed(ctx, tmp_path):
    CreateFolder(ctx).run(path="stuff")
    (tmp_path / "stuff" / "f.txt").write_text("x")
    with pytest.raises(SkillError) as e:
        Undo(ctx).run()
    assert "isn't empty" in str(e.value) and (tmp_path / "stuff").is_dir()


def test_list_is_newest_first_and_each_undo_happens_once(ctx, tmp_path):
    WriteFile(ctx).run(path="one.txt", content="1")
    WriteFile(ctx).run(path="two.txt", content="2")
    listed = Undo(ctx).run(action="list")
    assert listed.index("two.txt") < listed.index("one.txt")          # newest first
    Undo(ctx).run()                                                   # takes back two.txt
    assert not (tmp_path / "two.txt").exists() and (tmp_path / "one.txt").exists()
    Undo(ctx).run()                                                   # then one.txt
    assert not (tmp_path / "one.txt").exists()
    assert Undo(ctx).run(action="list") == "There's nothing I can take back right now."


def test_undo_by_words_picks_the_right_one(ctx, tmp_path):
    WriteFile(ctx).run(path="keep.txt", content="k")
    WriteFile(ctx).run(path="trash.txt", content="t")
    Undo(ctx).run(which="trash.txt")
    assert not (tmp_path / "trash.txt").exists() and (tmp_path / "keep.txt").exists()


def test_nothing_to_undo_is_a_clear_message_and_gated(ctx):
    assert Undo(ctx).is_risky({"action": "list"}) is False            # listing is safe
    assert Undo(ctx).is_risky({}) is True                             # undoing is risky (asks first)
    assert "nothing I can take back" in (Undo(ctx).precheck({}) or "")
    with pytest.raises(SkillError):
        Undo(ctx).run()


def test_blogger_draft_undo_deletes_it_via_the_api(ctx, monkeypatch):
    calls = []
    import jarvis.skills.blog as blog
    monkeypatch.setattr(blog, "blogger_request", lambda c, method, path, **k: calls.append((method, path)))
    undo.record(ctx.memory, "blogger_draft", {"draft_id": "99"}, "save Blogger draft “x”")
    out = Undo(ctx).run()
    assert calls == [("DELETE", "/posts/99")] and "Deleted the Blogger draft" in out


def test_saving_a_blogger_draft_records_an_undo_entry(ctx, monkeypatch):
    import jarvis.skills.blog as blog
    monkeypatch.setattr(blog, "pace_blogger_saves", lambda c: None)
    monkeypatch.setattr(blog, "record_blogger_save", lambda c: None)
    monkeypatch.setattr(blog, "_api_save_draft", lambda c, t, h, labels: "RID7")
    res = blog.save_blogger_draft(ctx, "My title", "<p>body</p>", [])
    assert res == {"id": "RID7", "via": "api"}
    top = undo.recent(ctx.memory, 1)[0]
    assert top["kind"] == "blogger_draft" and top["payload"]["draft_id"] == "RID7"
