"""Which targets the user has told Tony they OWN, so an active scan can only ever point at their own things.

A scan tool (nmap on a network, nikto on a website) is allowed only against a target registered here as the user's
own. 'It's my network' isn't checkable by code, so the user registers their LAN ranges and domains once, in words,
and anything outside them is refused. This is one of the hard gates on the security tools: discovery and advice are
free, but running an active tool needs the target to be in this list.
"""
from __future__ import annotations

import ipaddress
import json
import re

KEY = "scope:owned"


def _norm_host(h: str) -> str:
    h = (h or "").strip().lower()
    h = re.sub(r"^\w+://", "", h).split("/")[0].split(":")[0]     # strip scheme, path, port
    return h.strip(". ")


def load(memory) -> dict:
    try:
        d = json.loads(memory.kv_get(KEY, "") or "{}") if memory is not None else {}
    except (ValueError, AttributeError):
        d = {}
    d.setdefault("nets", [])         # CIDR ranges / single IPs the user owns
    d.setdefault("domains", [])      # domains the user owns (covers their subdomains)
    return d


def _save(memory, d: dict) -> None:
    memory.kv_set(KEY, json.dumps({"nets": d["nets"][:40], "domains": d["domains"][:40]}, ensure_ascii=False))


def add(memory, target: str) -> tuple[str, str] | None:
    """Register a network range/IP or a domain as the user's own. -> (kind, value) or None."""
    t = (target or "").strip()
    if not t or memory is None:
        return None
    d = load(memory)
    try:
        net = ipaddress.ip_network(t, strict=False)
        v = str(net)
        if v not in d["nets"]:
            d["nets"].append(v)
            _save(memory, d)
        return ("network", v)
    except ValueError:
        pass
    host = _norm_host(t)
    if re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,252}\.[a-z]{2,24}", host):
        if host not in d["domains"]:
            d["domains"].append(host)
            _save(memory, d)
        return ("domain", host)
    return None


def remove(memory, target: str) -> bool:
    d = load(memory)
    t = (target or "").strip().lower()
    host = _norm_host(t)
    before = (d["nets"], d["domains"])
    d["nets"] = [n for n in d["nets"] if n.lower() != t and n.lower() != host]
    d["domains"] = [dm for dm in d["domains"] if dm != host and dm != t]
    if (d["nets"], d["domains"]) == before:
        try:
            net = str(ipaddress.ip_network(t, strict=False))
            d["nets"] = [n for n in d["nets"] if n != net]
        except ValueError:
            return False
    _save(memory, d)
    return True


def in_scope(memory, target: str) -> bool:
    """Is this target inside something the user registered as theirs? Host/IP/URL/CIDR all accepted."""
    d = load(memory)
    t = (target or "").strip()
    if not t:
        return False
    # an IP or range: must sit inside a registered network
    try:
        asked = ipaddress.ip_network(t, strict=False)
        for n in d["nets"]:
            try:
                if asked.subnet_of(ipaddress.ip_network(n, strict=False)):
                    return True
            except (ValueError, TypeError):
                continue
    except ValueError:
        pass
    host = _norm_host(t)
    # a bare IP as a host string
    try:
        ip = ipaddress.ip_address(host)
        return any(ip in ipaddress.ip_network(n, strict=False) for n in d["nets"])
    except ValueError:
        pass
    # a domain: itself or a subdomain of a registered one
    return any(host == dm or host.endswith("." + dm) for dm in d["domains"])


SAFE = re.compile(r"^(?:\w+://)?[A-Za-z0-9._:\-/]{1,255}$")


def safe_target(target: str) -> bool:
    """No shell metacharacters or spaces (scans pass args as a list, but this is a second wall)."""
    return bool(SAFE.fullmatch((target or "").strip()))


def describe(memory) -> str:
    d = load(memory)
    if not d["nets"] and not d["domains"]:
        return ("You haven't registered any targets as your own yet. I only run an active scan against something you "
                "own: tell me “my network is 192.168.1.0/24” or “my domain is example.com”.")
    out = ["Targets you've registered as yours (I'll only scan these):"]
    if d["nets"]:
        out.append("Networks: " + ", ".join(d["nets"]))
    if d["domains"]:
        out.append("Domains: " + ", ".join(d["domains"]))
    return "\n".join(out)
