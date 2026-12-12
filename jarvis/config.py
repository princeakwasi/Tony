from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def load_env_file(path: str | Path | None = None) -> list[str]:
    """Load KEY=VALUE lines from ~/.jarvis/env into os.environ so API keys work
    however Tony is launched (not only via setup.bat / setup.command).

    Tolerant of real-world mistakes: a .txt twin of the file, UTF-8/UTF-16 with or
    without a BOM, surrounding quotes, blank lines and # comments. Existing
    environment variables are never overwritten. Returns the names it set.
    """
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    else:
        base = Path("~/.jarvis").expanduser()
        candidates += [base / "env", base / "env.txt", base / ".env"]
        try:   # other spellings Notepad produces: env.txt.txt, Env, "env (1).txt"...
            candidates += [f for f in sorted(base.glob("[eE]nv*")) if f not in candidates and f.stat().st_size < 200_000]
        except OSError:
            pass

    import re as _re

    def decode(raw: bytes) -> str | None:
        for enc in ("utf-8-sig", "utf-16", "utf-8", "latin-1"):
            try:
                text = raw.decode(enc)
                if "\x00" not in text:  # a bad decode of UTF-16 leaves NULs
                    return text
            except (UnicodeDecodeError, LookupError):
                continue
        return None

    tg_token = _re.compile(r"(?:bot)?(\d{6,12}:[A-Za-z0-9_-]{30,})")
    set_names: list[str] = []
    for p in candidates:   # read EVERY file that exists: Notepad often saves a new env.txt next to the old env
        try:
            if not p.is_file():
                continue
            text = decode(p.read_bytes())
        except OSError:
            continue
        if not text:
            continue
        for line in text.replace("\x00", "").splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            bare = tg_token.fullmatch(line.strip('"').strip("'"))
            if bare:   # just a Telegram bot token pasted on its own line
                key, val = "TELEGRAM_BOT_TOKEN", bare.group(1)
            elif "=" in line:
                key, _, val = line.partition("=")
            else:
                m = _re.fullmatch(r"([A-Za-z_][A-Za-z0-9_ ]*?)\s*:\s*(\S.*)", line)   # "NAME: value"
                if not m:
                    continue
                key, val = m.group(1), m.group(2)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            val = val.strip().strip('"').strip("'").strip()
            if "TELEGRAM" in key.upper() or key.upper() in ("BOT_TOKEN", "BOTFATHER_TOKEN"):
                m = tg_token.fullmatch(val)   # any Telegram-ish name (TELEGRAM_API_KEY, telegram token...) -> the real one
                if m:
                    key, val = "TELEGRAM_BOT_TOKEN", m.group(1)
            if key and val and key not in os.environ:
                os.environ[key] = val
                set_names.append(key)
    return set_names


def guess_key_name(value: str) -> str | None:
    """Which setting a pasted secret belongs to, from its shape (for when a key is typed where a NAME was expected)."""
    import re as _re
    v = (value or "").strip()
    if _re.fullmatch(r"(?:bot)?\d{6,12}:[A-Za-z0-9_-]{30,}", v):
        return "TELEGRAM_BOT_TOKEN"
    for prefix, name in (("gsk_", "GROQ_API_KEY"), ("sk-or-", "OPENROUTER_API_KEY"), ("AIza", "GEMINI_API_KEY"),
                         ("AQ.", "GEMINI_API_KEY"), ("hf_", "HF_TOKEN"), ("csk-", "CEREBRAS_API_KEY"), ("nvapi-", "NVIDIA_API_KEY"),
                         ("github_pat_", "GITHUB_TOKEN"), ("ghp_", "GITHUB_TOKEN")):
        if v.startswith(prefix) and len(v) >= 20:
            return name
    if _re.fullmatch(r"sk-[0-9a-f]{32}", v):      # DeepSeek: sk- and 32 small hex characters (OpenRouter's is sk-or-)
        return "DEEPSEEK_API_KEY"
    return None


SECRET_SHAPES = [   # (setting name, what the key looks like)
    ("TELEGRAM_BOT_TOKEN", r"\b\d{6,12}:[A-Za-z0-9_-]{30,}"),
    ("GROQ_API_KEY", r"\bgsk_[A-Za-z0-9]{30,}"),
    ("OPENROUTER_API_KEY", r"\bsk-or-[A-Za-z0-9_-]{30,}"),
    ("CEREBRAS_API_KEY", r"\bcsk-[A-Za-z0-9]{20,}"),
    ("HF_TOKEN", r"\bhf_[A-Za-z0-9]{25,}"),
    ("NVIDIA_API_KEY", r"\bnvapi-[A-Za-z0-9_-]{30,}"),
    ("DEEPSEEK_API_KEY", r"\bsk-[0-9a-f]{32}(?![A-Za-z0-9_-])"),
    ("GITHUB_TOKEN", r"\bgithub_pat_[A-Za-z0-9_]{40,}|\bghp_[A-Za-z0-9]{30,}"),
    ("GEMINI_API_KEY", r"\bAIza[A-Za-z0-9_-]{30,}|\bAQ\.[A-Za-z0-9_-]{30,}"),
    # Mistral keys have no prefix (32 letters/digits): only recognised next to the word "mistral"
    ("MISTRAL_API_KEY", r"(?i)\bmistral\b[^\n]{0,40}?(?<![A-Za-z0-9])([A-Za-z0-9]{32})(?![A-Za-z0-9])"),
    # a Gmail app password is 16 small letters ("abcd efgh ijkl mnop"): only recognised after the words "app password"
    ("JARVIS_EMAIL_PASSWORD", r"(?i)\bapp[\s-]?pass(?:word)?\b[^\n]{0,40}?(?<![A-Za-z0-9])"
                              r"((?-i:[a-z]{4} ?[a-z]{4} ?[a-z]{4} ?[a-z]{4}))(?![A-Za-z0-9])"),
]
SPACES_DROPPED = {"JARVIS_EMAIL_PASSWORD"}   # Google shows it in groups of four; the spaces aren't part of it


def find_secret(text: str) -> tuple[str, str] | None:
    """An API key/token of a known shape inside a chat message -> (setting name, key), else None."""
    import re as _re
    for name, pat in SECRET_SHAPES:
        m = _re.search(pat, text or "")
        if m:
            value = m.group(1) if m.re.groups else m.group(0)
            return name, (value.replace(" ", "") if name in SPACES_DROPPED else value)
    return None


def not_a_key(value: str) -> str | None:
    """Why a pasted value can't be a real secret (a command or sentence pasted by mistake), or None if it looks fine."""
    v = (value or "").strip()
    low = v.lower()
    if any(w in low for w in ("jarvis secret", "python.exe", ".venv", "jarvis set ", "-m jarvis")):
        return "that's the command itself, not the key"
    if "\\" in v or v.startswith(("http://", "https://", "C:", "c:")):
        return "that looks like a file path or web address, not a key"
    if len(v.split()) >= 4:
        return "that looks like a sentence, not a key"
    if v.upper() in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "HF_TOKEN", "CEREBRAS_API_KEY",
                     "MISTRAL_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "JARVIS_EMAIL_PASSWORD"):
        return "that's the name of the setting, not the key"
    return None


def env_file_path() -> Path:
    return Path("~/.jarvis/env").expanduser()


def set_env_value(name: str, value: str, path: str | Path | None = None) -> Path:
    """Add or replace NAME=value in ~/.jarvis/env (the secrets file), and set it for this process."""
    if not name.replace("_", "").isalnum() or "\n" in value:
        raise ValueError(f"bad env name/value for {name}")
    p = Path(path).expanduser() if path else env_file_path()
    lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if p.is_file() else []
    out, done = [], False
    for ln in lines:
        key = ln.split("=", 1)[0].strip().removeprefix("export ").strip()
        if key == name:
            if not done:
                out.append(f"{name}={value}")
                done = True
            continue
        out.append(ln)
    if not done:
        out.append(f"{name}={value}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    os.environ[name] = value
    return p


def remove_env_value(name: str, path: str | Path | None = None) -> bool:
    """Delete NAME from ~/.jarvis/env (and this process). -> whether it was there."""
    p = Path(path).expanduser() if path else env_file_path()
    os.environ.pop(name, None)
    if not p.is_file():
        return False
    lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    keep = [ln for ln in lines if ln.split("=", 1)[0].strip().removeprefix("export ").strip() != name]
    if len(keep) == len(lines):
        return False
    p.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    return True


def user_config_path() -> Path:
    """Personal settings, kept out of the code folder so `git pull` never conflicts with them."""
    return Path(os.environ.get("JARVIS_USER_CONFIG", "~/.jarvis/config.yaml")).expanduser()


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """The default config.yaml, with ~/.jarvis/config.yaml layered on top (unless an explicit path is given)."""
    p = Path(path).expanduser() if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if not path:
        up = user_config_path()
        if up.is_file():
            cfg = _merge(cfg, yaml.safe_load(up.read_text(encoding="utf-8")) or {})
    return cfg


def _parse_value(key: str, raw: str) -> Any:
    """'true' -> True, '20' -> 20, but IDs (blog/page ids are long numbers) stay strings."""
    try:
        v = yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw
    if isinstance(v, (int, float)) and not isinstance(v, bool) and "id" in key.rsplit(".", 1)[-1]:
        return raw
    return raw if v is None else v


def set_user_setting(dotted_key: str, raw_value: str) -> Any:
    """Write e.g. blog.blogger_blog_id=123 into ~/.jarvis/config.yaml. Returns the stored value."""
    parts = [p for p in dotted_key.split(".") if p]
    if not parts or not all(p.replace("_", "").isalnum() for p in parts):
        raise ValueError(f"'{dotted_key}' isn't a setting name (use letters, digits, _ and dots, e.g. blog.blogger_blog_id)")
    up = user_config_path()
    data = (yaml.safe_load(up.read_text(encoding="utf-8")) or {}) if up.is_file() else {}
    node = data
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    value = _parse_value(dotted_key, raw_value)
    node[parts[-1]] = value
    up.parent.mkdir(parents=True, exist_ok=True)
    up.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return value


def expand(path: str | None) -> Path:
    """'~/x' -> absolute path. None (what a bare `~` in YAML loads as) means the home folder."""
    return Path("~" if path is None else str(path)).expanduser().resolve()


def assistant_name(cfg: dict) -> str:
    return (cfg.get("assistant", {}) or {}).get("name") or "Jarvis"
