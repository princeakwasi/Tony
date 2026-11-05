"""Password strength auditing: judge how crackable a password is WITHOUT attacking anything.

This answers "is my WiFi/account password weak?" by analysing the password you already know:
character-set size and length -> entropy, presence on public cracker wordlists, appearance in known
breaches (via Have I Been Pwned's k-anonymity range API: only the first 5 chars of the SHA-1 hash are sent,
never the password), and estimated crack time on real hardware.

The password is never stored, never logged, and never sent to any language model. The breach check is the
only network call and it cannot reveal the password.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field

import httpx

# A tiny built-in slice of the passwords that lead every public cracking wordlist (rockyou etc.).
# Not exhaustive -- the breach check below covers the real breadth; this catches the obvious instantly, offline.
COMMON = {
    "password", "123456", "123456789", "12345678", "12345", "qwerty", "abc123", "password1", "111111", "123123",
    "admin", "letmein", "welcome", "monkey", "dragon", "football", "iloveyou", "master", "login", "princess",
    "qwerty123", "000000", "1234567890", "superman", "sunshine", "password123", "qwertyuiop", "trustno1",
    "changeme", "whatever", "zaq12wsx", "passw0rd", "1q2w3e4r", "qazwsx", "google", "starwars",
}
# Guess rates (attempts/second) for an attacker with a strong GPU rig, by what's being attacked.
SCENARIOS = {
    "a leaked fast-hash database (MD5/SHA1)": 1e11,
    "your WiFi (WPA2 handshake)": 1e6,
    "a well-hashed login (bcrypt)": 1e4,
}
HIBP_RANGE = "https://api.pwnedpasswords.com/range/"


@dataclass
class Audit:
    length: int
    classes: list[str]
    charset: int
    entropy_bits: float
    in_common_list: bool
    breach_count: int | None = None          # None = not checked / unavailable
    notes: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        if self.in_common_list or (self.breach_count and self.breach_count > 10):
            return "VERY WEAK"
        if self.breach_count:
            return "WEAK (seen in breaches)"
        if self.entropy_bits < 40:
            return "WEAK"
        if self.entropy_bits < 60:
            return "FAIR"
        if self.entropy_bits < 80:
            return "STRONG"
        return "VERY STRONG"


def charset_size(pw: str) -> tuple[int, list[str]]:
    classes, size = [], 0
    if re.search(r"[a-z]", pw):
        classes.append("lowercase")
        size += 26
    if re.search(r"[A-Z]", pw):
        classes.append("uppercase")
        size += 26
    if re.search(r"\d", pw):
        classes.append("digits")
        size += 10
    if re.search(r"[^a-zA-Z\d]", pw):
        classes.append("symbols")
        size += 33
    return size, classes


def entropy_bits(pw: str) -> float:
    size, _ = charset_size(pw)
    return round(len(pw) * math.log2(size), 1) if size else 0.0


def human_time(seconds: float) -> str:
    if seconds < 1:
        return "instantly"
    for unit, n in (("year", 31557600), ("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= n:
            v = seconds / n
            if unit == "year" and v > 1000:
                return "effectively forever" if v > 1e9 else f"{v:,.0f} years"
            return f"{v:,.1f} {unit}{'s' if v >= 2 else ''}"
    return f"{seconds:.0f} seconds"


def hibp_breach_count(pw: str, http: httpx.Client | None = None) -> int | None:
    """k-anonymity: send only the first 5 hex chars of the SHA-1; match the suffix locally.
    The full password and full hash never leave this machine. Returns times-seen, or None if unreachable."""
    digest = hashlib.sha1(pw.encode("utf-8")).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    client = http or httpx.Client(timeout=15)
    try:
        r = client.get(HIBP_RANGE + prefix, headers={"Add-Padding": "true", "User-Agent": "Jarvis-PasswordAudit"})
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    finally:
        if http is None:
            client.close()
    for line in r.text.splitlines():
        suf, _, count = line.strip().partition(":")
        if suf == suffix:
            try:
                return int(count)
            except ValueError:
                return None
    return 0


def audit_password(pw: str, check_breaches: bool = True, http: httpx.Client | None = None) -> Audit:
    size, classes = charset_size(pw)
    a = Audit(length=len(pw), classes=classes, charset=size, entropy_bits=entropy_bits(pw),
              in_common_list=pw.lower() in COMMON)
    if a.in_common_list:
        a.notes.append("This is one of the first passwords any cracker tries; it falls in well under a second.")
    if len(pw) < 12:
        a.notes.append("Under 12 characters: too short for a network password. Aim for 16+ or a passphrase.")
    if size and size <= 10:
        a.notes.append("Digits only: trivially brute-forced. Mix in letters and symbols, or use words.")
    if re.fullmatch(r".*\d{1,4}", pw) and pw[:-1].isalpha():
        a.notes.append("The 'word + number' pattern is the first thing wordlist rules try.")
    if check_breaches:
        a.breach_count = hibp_breach_count(pw, http)
        if a.breach_count:
            a.notes.append(f"Seen {a.breach_count:,} times in public breach dumps: it's already in every cracker's wordlist. "
                           "Change it everywhere you used it.")
        elif a.breach_count == 0:
            a.notes.append("Not found in known breach dumps.")
    return a


def format_audit(a: Audit) -> str:
    lines = [f"Verdict: {a.verdict}",
             f"Length {a.length}, {'+'.join(a.classes) or 'none'} ({a.charset}-char set), ~{a.entropy_bits} bits of entropy."]
    if a.entropy_bits and not a.in_common_list:
        guesses = 2 ** a.entropy_bits / 2  # expected guesses = half the keyspace
        lines.append("Estimated time to crack by brute force:")
        for scenario, rate in SCENARIOS.items():
            lines.append(f"  - against {scenario}: {human_time(guesses / rate)}")
    lines += a.notes
    return "\n".join(lines)


def run_cli(check_breaches: bool = True) -> int:
    """`jarvis audit-password`: enter a password at a hidden prompt; it never reaches a model or any log."""
    import getpass

    print("Password strength audit. Nothing you type is stored, logged, or sent to any AI model.")
    print("The only network call sends the first 5 characters of a hash (k-anonymity), never the password.\n")
    try:
        pw = getpass.getpass("Password to test (hidden): ")
    except (EOFError, KeyboardInterrupt):
        return 1
    if not pw:
        print("No password entered.")
        return 1
    print("\n" + format_audit(audit_password(pw, check_breaches=check_breaches)))
    del pw
    return 0
