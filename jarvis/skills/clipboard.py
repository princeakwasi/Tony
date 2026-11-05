from __future__ import annotations

import secrets
import string

from .base import Skill, SkillError


def _clip():
    try:
        import pyperclip
    except ImportError as e:
        raise SkillError("pyperclip not installed") from e
    return pyperclip


def copy(text: str) -> None:
    try:
        _clip().copy(text)
    except Exception as e:  # pyperclip.PyperclipException: no clipboard mechanism (Linux needs xclip/xsel/wl-clipboard)
        raise SkillError(f"clipboard unavailable: {e}") from e


class ReadClipboard(Skill):
    name = "read_clipboard"
    description = "Read the text the user has copied to the clipboard, e.g. 'summarise what I copied', 'fix this text I copied'."
    keywords = "clipboard copied paste pasted"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        try:
            text = _clip().paste()
        except Exception as e:
            raise SkillError(f"clipboard unavailable: {e}") from e
        if not text:
            return "The clipboard is empty (or holds non-text content)."
        return text if len(text) <= 15000 else text[:15000] + f"\n... [truncated, {len(text)} chars]"


class CopyToClipboard(Skill):
    name = "copy_to_clipboard"
    description = "Put text on the user's clipboard so they can paste it somewhere."
    keywords = "copy clipboard paste"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def run(self, text: str) -> str:
        copy(text)
        return f"Copied {len(text)} characters to the clipboard."


class GeneratePassword(Skill):
    name = "generate_password"
    description = "Generate a strong random password and copy it to the clipboard. The password is never shown to you or stored."
    keywords = "password passphrase secure random strong credentials"
    parameters = {
        "type": "object",
        "properties": {
            "length": {"type": "integer", "minimum": 8, "maximum": 128, "default": 20},
            "symbols": {"type": "boolean", "default": True},
        },
    }

    def run(self, length: int = 20, symbols: bool = True) -> str:
        # Deliberately returns nothing secret: tool results go to the LLM provider and the conversation log.
        alphabet = string.ascii_letters + string.digits + ("!@#$%^&*-_=+?" if symbols else "")
        while True:
            pw = "".join(secrets.choice(alphabet) for _ in range(length))
            if (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
                    and (not symbols or any(not c.isalnum() for c in pw))):
                break
        copy(pw)
        return f"Generated a {length}-character password and copied it to the clipboard (not shown, for security)."
