"""Tony's own files are protected: no file tool, command or script of his may move, delete or overwrite his running
install or ~/.jarvis (memory, keys, settings, pairing, self-made skills). He once improvised a script to 'move all his
skills and important files to the Tony folder'; with a different guess it could have moved ~/.jarvis and lost them."""
import pytest

from jarvis import selfguard
from jarvis.skills import SkillContext
from jarvis.skills.code_exec import RunPython
from jarvis.skills.file_ops import DeleteFile, MoveFile, OrganizeFolder
from jarvis.skills.files import WriteFile
from jarvis.skills.shell import Shell


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The user's real layout: Tony installed in ~/Tony, personal data in ~/.jarvis, commands run from home."""
    h = tmp_path / "home"
    root = h / "Tony"
    for d in (root / "jarvis" / "skills", root / ".venv", root / ".git", h / ".jarvis" / "skills", h / "Downloads"):
        d.mkdir(parents=True)
    for f in ("setup.bat", "config.yaml", "README.md"):
        (root / f).write_text("x")
    (h / ".jarvis" / "env").write_text("GROQ_API_KEY=secret")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setattr(selfguard, "install_root", lambda: root)
    return h


def ctx(home):
    return SkillContext(config={"files": {"allowed_dirs": [str(home)]}})


# ---- the rule itself ---------------------------------------------------------------------------------------------
def test_personal_data_folder_is_protected_and_said_truthfully(home):
    assert "is your personal data folder" in selfguard.reason(home / ".jarvis")
    assert "is inside your personal data folder" in selfguard.reason(home / ".jarvis" / "env")
    assert "holds your personal data folder" in selfguard.reason(home)          # deleting home deletes .jarvis


def test_install_is_protected_but_a_note_next_to_it_is_not(home):
    root = home / "Tony"
    for p in (root, root / "jarvis", root / "jarvis" / "skills" / "x.py", root / ".venv", root / "setup.bat"):
        assert "running install" in selfguard.reason(p), p
    assert selfguard.reason(root / "notes.txt") is None
    assert selfguard.reason(home / "Downloads" / "a.pdf") is None


def test_a_destination_that_merely_holds_them_is_fine(home):
    # moving a file INTO the home folder is harmless; moving the home folder itself is not
    assert selfguard.reason(home, contains=False) is None
    assert selfguard.reason(home / "Tony" / "jarvis", contains=False) is not None


def test_installed_straight_into_home_protects_only_tonys_own_entries(home, monkeypatch):
    monkeypatch.setattr(selfguard, "install_root", lambda: home)      # his old layout: cloned into the home folder
    assert selfguard.reason(home / "jarvis") is not None
    assert selfguard.reason(home / "setup.bat") is not None
    assert selfguard.reason(home / "Downloads" / "a.pdf") is None
    assert selfguard.reason(home, contains=False) is None


# ---- commands --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "mv ~/.jarvis ~/Tony/",                                   # the 'move important files to the Tony folder' mistake
    "rm -rf $HOME/.jarvis",
    "rm -rf Tony/jarvis",                                     # relative: commands run from the home folder
    "Move-Item -Path ~/Tony/jarvis/skills -Destination ~/Desktop",
    "Get-ChildItem ~/Tony/jarvis | Remove-Item -Recurse",     # the path and the delete in one pipeline
    "cp notes.py ~/Tony/jarvis/skills/",                      # overwriting his code
    "echo x > ~/Tony/config.yaml",
    "cd ~ && rm -rf Tony",
])
def test_commands_that_would_harm_his_files_are_refused(home, cmd):
    assert selfguard.command_reason(cmd) is not None
    assert Shell(ctx(home)).precheck({"command": cmd}) is not None    # before the user is even asked


@pytest.mark.parametrize("cmd", [
    "mv ~/Downloads/a.pdf ~",                                 # into the home folder: fine
    "cp ~/.jarvis/env ~/Desktop/env-backup",                  # a backup copy leaves the original alone
    "git -C ~/Tony status 2>&1",
    "pip install requests",
    "dir",
    "rm -rf ~/Downloads/old",
])
def test_ordinary_commands_still_go_ahead(home, cmd):
    assert selfguard.command_reason(cmd) is None


# ---- scripts ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("code", [
    "import shutil\nfrom pathlib import Path\nshutil.move(Path.home() / '.jarvis', 'x')",
    "import os, shutil\nshutil.rmtree(os.path.join(os.path.expanduser('~'), 'Tony'))",
    "from pathlib import Path\nhome = Path.home()\nopen(f'{home}/.jarvis/env', 'w').write('')",
])
def test_scripts_that_would_harm_his_files_are_refused(home, code):
    assert RunPython(ctx(home)).precheck({"code": code}) is not None


@pytest.mark.parametrize("code", [
    "print(open('data.csv').read())",
    "from pathlib import Path\nopen(Path.home() / 'Desktop' / 'out.txt', 'w').write('hi')",
    "import os\nprint(os.listdir(os.path.expanduser('~/.jarvis')))",     # looking is not changing
])
def test_ordinary_scripts_still_go_ahead(home, code):
    assert RunPython(ctx(home)).precheck({"code": code}) is None


# ---- file tools ------------------------------------------------------------------------------------------------
def test_file_tools_refuse_his_own_files_before_asking(home):
    c = ctx(home)
    assert MoveFile(c).precheck({"source": str(home / "Tony" / "jarvis"), "destination": str(home / "Desktop")})
    assert DeleteFile(c).precheck({"path": str(home / "Tony")})
    assert WriteFile(c).precheck({"path": str(home / "Tony" / "config.yaml"), "content": "x"})
    assert WriteFile(c).precheck({"path": str(home / "Tony" / "notes.txt"), "content": "x"}) is None


def test_moving_a_file_into_home_still_works(home):
    (home / "Downloads" / "a.pdf").write_text("pdf")
    move = MoveFile(ctx(home))
    args = {"source": str(home / "Downloads" / "a.pdf"), "destination": str(home)}
    assert move.precheck(args) is None
    assert "Moved" in move.run(**args) and (home / "a.pdf").exists()


def test_organizing_a_folder_never_sorts_away_his_files(home):
    (home / "Tony" / "photo.jpg").write_text("img")
    plan = OrganizeFolder(ctx(home)).run(path=str(home / "Tony"), preview=True)
    assert "1 -> Images/" in plan and "Documents" not in plan     # README/config/setup.bat stay where they are
