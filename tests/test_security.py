import hashlib

import httpx
import pytest

from jarvis import security
from jarvis.skills import SkillContext, SkillError
from jarvis.skills.security_skills import PasswordStrength


def test_charset_and_entropy():
    assert security.charset_size("abc123")[1] == ["lowercase", "digits"]
    assert security.charset_size("Ab9!")[0] == 26 + 26 + 10 + 33
    assert security.entropy_bits("aaaa") == pytest.approx(4 * 4.7004, abs=0.1)  # log2(26)*4
    assert security.entropy_bits("") == 0.0


def test_common_password_is_very_weak():
    a = security.audit_password("password", check_breaches=False)
    assert a.in_common_list and a.verdict == "VERY WEAK" and "under a second" in " ".join(a.notes)


def test_strong_passphrase():
    a = security.audit_password("Tro4bador&Horse-Battery!Staple", check_breaches=False)
    assert a.verdict in ("STRONG", "VERY STRONG") and a.entropy_bits > 80


def test_hibp_k_anonymity_sends_only_prefix_never_password(monkeypatch):
    pw = "hunter2"
    full = hashlib.sha1(pw.encode()).hexdigest().upper()
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        # the server returns suffixes (not the prefix); include ours with a count
        body = f"{full[5:]}:4211\nFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF:1"
        return httpx.Response(200, text=body)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    count = security.hibp_breach_count(pw, http=client)
    assert count == 4211
    assert captured["url"] == security.HIBP_RANGE + full[:5]        # only the 5-char prefix in the URL
    assert pw not in captured["url"] and full[5:] not in captured["url"]  # password and full hash never sent


def test_hibp_not_found_and_unreachable(monkeypatch):
    ok = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="ABC:3")))
    assert security.hibp_breach_count("x", http=ok) == 0
    down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert security.hibp_breach_count("x", http=down) is None


def test_breached_password_flagged(monkeypatch):
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=f"{hashlib.sha1(b'Summer2024!').hexdigest().upper()[5:]}:52")))
    a = security.audit_password("Summer2024!", http=client)
    assert a.breach_count == 52 and a.verdict == "VERY WEAK" and "every cracker's wordlist" in " ".join(a.notes)


@pytest.mark.parametrize("secs,text", [(0.5, "instantly"), (5, "5 seconds"), (3600, "1.0 hour"),
                                       (86400 * 3, "3.0 days"), (31557600 * 5, "5.0 years"), (1e20, "effectively forever")])
def test_human_time(secs, text):
    assert security.human_time(secs) == text


def test_format_includes_scenarios():
    out = security.format_audit(security.audit_password("Xq7!mza9Lp2#", check_breaches=False))
    assert "WiFi (WPA2 handshake)" in out and "bcrypt" in out and "time to crack" in out


def test_skill_does_not_echo_password_and_points_to_cli(monkeypatch):
    monkeypatch.setattr(security, "hibp_breach_count", lambda pw, http=None: 0)
    out = PasswordStrength(SkillContext()).run(password="CorrectHorse42!")
    assert "CorrectHorse42!" not in out and "jarvis audit-password" in out and "Verdict:" in out
    with pytest.raises(SkillError):
        PasswordStrength(SkillContext()).run(password="")
