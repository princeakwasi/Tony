"""KaliToolManager: Tony's knowledge of the Kali Linux security-tool ecosystem, what's installed on this machine,
and which tools he may run himself versus only explain.

Every tool carries an INTEGRATION TIER that decides how far Tony goes with it:
  local  -- Tony can RUN it; passive, works on your own machine or files, no target (lynis, exiftool, clamscan...).
  scan   -- Tony can RUN it; active, but ONLY against a target you registered as yours (nmap, nikto, whatweb...).
  guided -- Tony does NOT run it; he gives you the exact command and the safety/authorisation notes to run yourself
            (sqlmap, hydra, aircrack-ng, metasploit, bettercap, the social-engineering and exploitation tools...).
  info   -- catalogue and explanation only.

Supporting a tool is not permission to execute it. Only `local` and `scan` tools are ever run by Tony, both behind
approval, both kept out of the unattended/autonomous path, both unreachable from untrusted content. Everything
offensive is guided or information. A package discovered on the machine that isn't in this catalogue is treated as
`info` until a person adds a real integration — so Kali growing never silently hands Tony a new weapon.

The catalogue is a curated knowledge base (correct tiers, descriptions, why a tool is sensitive); live `dpkg`/`which`
detection fills in what's actually installed and its version. It is not a claim to list every Kali package.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

CATEGORIES = [
    "Information Gathering", "Vulnerability Analysis", "Web Application Analysis", "Database Assessment",
    "Password Auditing", "Wireless Security", "Reverse Engineering", "Exploitation Frameworks",
    "Sniffing & Spoofing", "Post-Exploitation", "Digital Forensics", "Reporting Tools",
    "Social Engineering", "Hardware & Embedded", "Automotive Security", "Cloud Security", "Container Security",
    "Network Utilities", "System Security", "Cryptography", "Malware Analysis", "Incident Response", "OSINT",
    "Mobile Security", "Bluetooth Security",
]

# (name, package, category, tier, one-line what-it-is [, why sensitive])
_C: list[tuple] = [
    # Information Gathering
    ("nmap", "nmap", "Information Gathering", "scan", "Maps hosts, open ports and running services on a network."),
    ("masscan", "masscan", "Information Gathering", "guided", "Very fast internet-scale port scanner.", "raw-socket scanner, needs root and can flood a network"),
    ("arp-scan", "arp-scan", "Information Gathering", "guided", "Lists devices on the local network by ARP.", "needs root/raw sockets"),
    ("netdiscover", "netdiscover", "Information Gathering", "guided", "Finds live hosts on a LAN, passively or actively.", "needs root"),
    ("dnsrecon", "dnsrecon", "Information Gathering", "scan", "Enumerates DNS records and subdomains of a domain."),
    ("fierce", "fierce", "Information Gathering", "guided", "Locates non-contiguous IP space and hostnames for a domain."),
    ("dmitry", "dmitry", "Information Gathering", "scan", "Gathers host info: whois, subdomains, open ports."),
    # Vulnerability Analysis
    ("nikto", "nikto", "Vulnerability Analysis", "scan", "Scans a web server for known issues and misconfigurations."),
    ("lynis", "lynis", "Vulnerability Analysis", "local", "Audits THIS machine's security hardening and config."),
    ("wpscan", "wpscan", "Vulnerability Analysis", "guided", "Scans a WordPress site for vulnerable plugins/themes.", "active scanner; API token and authorisation needed"),
    ("legion", "legion", "Vulnerability Analysis", "info", "GUI framework that orchestrates many scanners."),
    # Web Application Analysis
    ("whatweb", "whatweb", "Web Application Analysis", "scan", "Identifies the technologies a website runs on."),
    ("gobuster", "gobuster", "Web Application Analysis", "scan", "Brute-forces hidden directories/files/subdomains."),
    ("feroxbuster", "feroxbuster", "Web Application Analysis", "scan", "Fast recursive content discovery on a web server."),
    ("dirb", "dirb", "Web Application Analysis", "scan", "Classic web content/directory scanner."),
    ("ffuf", "ffuf", "Web Application Analysis", "scan", "Fast web fuzzer for paths, params and vhosts."),
    ("sqlmap", "sqlmap", "Web Application Analysis", "guided", "Finds and EXPLOITS SQL-injection, dumps databases.", "active exploitation tool: dumps/modifies databases"),
    ("commix", "commix", "Web Application Analysis", "guided", "Automated command-injection exploitation.", "active exploitation"),
    ("zaproxy", "zaproxy", "Web Application Analysis", "guided", "OWASP ZAP: web proxy; passive and ACTIVE attack scans.", "active scan mode attacks the target"),
    ("burpsuite", "burpsuite", "Web Application Analysis", "info", "Web proxy/testing suite (interactive)."),
    ("wfuzz", "wfuzz", "Web Application Analysis", "guided", "Web fuzzer for brute-forcing parameters."),
    # Database Assessment
    ("sqlninja", "sqlninja", "Database Assessment", "guided", "Exploits SQL-injection on MS-SQL back-ends.", "active exploitation"),
    # Password Auditing
    ("john", "john", "Password Auditing", "guided", "John the Ripper: cracks password HASHES you supply.", "cracking tool; use only on hashes you own"),
    ("hashcat", "hashcat", "Password Auditing", "guided", "GPU password-hash cracker.", "cracking tool; use only on hashes you own"),
    ("hydra", "hydra", "Password Auditing", "guided", "Online login brute-forcer across many protocols.", "attacks live logins; authorised targets only"),
    ("medusa", "medusa", "Password Auditing", "guided", "Parallel network login brute-forcer.", "attacks live logins"),
    ("ncrack", "ncrack", "Password Auditing", "guided", "Network authentication cracker.", "attacks live logins"),
    ("hash-identifier", "hash-identifier", "Password Auditing", "info", "Tells you what type a hash is."),
    ("hashid", "hashid", "Password Auditing", "local", "Identifies hash types from a string or file."),
    ("cewl", "cewl", "Password Auditing", "scan", "Builds a wordlist from words on YOUR website."),
    ("crunch", "crunch", "Password Auditing", "local", "Generates wordlists from patterns."),
    # Wireless Security
    ("aircrack-ng", "aircrack-ng", "Wireless Security", "guided", "Cracks WEP/WPA Wi-Fi keys from captured handshakes.", "Wi-Fi attack suite; only your own network"),
    ("airodump-ng", "aircrack-ng", "Wireless Security", "guided", "Captures Wi-Fi traffic and handshakes.", "monitor-mode capture; only your own network"),
    ("reaver", "reaver", "Wireless Security", "guided", "Brute-forces Wi-Fi WPS PINs.", "pure Wi-Fi attack tool"),
    ("wifite", "wifite", "Wireless Security", "guided", "Automated Wi-Fi auditing/attacks.", "Wi-Fi attack automation"),
    ("kismet", "kismet", "Wireless Security", "guided", "Wireless network detector and sniffer.", "needs monitor mode/root"),
    ("bully", "bully", "Wireless Security", "guided", "WPS brute-force tool.", "Wi-Fi attack tool"),
    # Reverse Engineering
    ("ghidra", "ghidra", "Reverse Engineering", "info", "NSA's software reverse-engineering suite (GUI)."),
    ("radare2", "radare2", "Reverse Engineering", "info", "Command-line reverse-engineering framework."),
    ("gdb", "gdb", "Reverse Engineering", "info", "The GNU debugger."),
    ("apktool", "apktool", "Reverse Engineering", "info", "Decodes/rebuilds Android APK resources."),
    ("binwalk", "binwalk", "Reverse Engineering", "local", "Finds and extracts embedded files/firmware in a file you give."),
    # Exploitation Frameworks
    ("metasploit", "metasploit-framework", "Exploitation Frameworks", "guided", "The Metasploit exploitation framework.", "launches real exploits; authorised targets only"),
    ("searchsploit", "exploitdb", "Exploitation Frameworks", "local", "Searches the local Exploit-DB archive (offline lookup)."),
    ("beef-xss", "beef-xss", "Exploitation Frameworks", "guided", "Browser-exploitation framework.", "hooks and attacks browsers"),
    ("armitage", "armitage", "Exploitation Frameworks", "info", "GUI front-end for Metasploit."),
    # Sniffing & Spoofing
    ("wireshark", "wireshark", "Sniffing & Spoofing", "guided", "Captures and inspects network traffic (GUI).", "capture only your own traffic; needs root"),
    ("tshark", "tshark", "Sniffing & Spoofing", "guided", "Wireshark's command-line capture.", "needs root; your own traffic only"),
    ("tcpdump", "tcpdump", "Sniffing & Spoofing", "guided", "Command-line packet capture.", "needs root; your own traffic only"),
    ("ettercap", "ettercap-text-only", "Sniffing & Spoofing", "guided", "Man-in-the-middle attack suite.", "active MITM attack"),
    ("bettercap", "bettercap", "Sniffing & Spoofing", "guided", "Network attack/MITM/recon framework.", "active MITM and spoofing"),
    ("responder", "responder", "Sniffing & Spoofing", "guided", "LLMNR/NBT-NS poisoner to capture credentials.", "active spoofing/credential capture"),
    ("mitmproxy", "mitmproxy", "Sniffing & Spoofing", "guided", "Interactive HTTPS proxy for your own traffic."),
    # Post-Exploitation
    ("empire", "powershell-empire", "Post-Exploitation", "guided", "Post-exploitation C2 framework.", "command-and-control over compromised hosts"),
    ("weevely", "weevely", "Post-Exploitation", "guided", "Stealth PHP web-shell manager.", "post-compromise web shell"),
    ("mimikatz", "mimikatz", "Post-Exploitation", "info", "Extracts Windows credentials from memory."),
    # Digital Forensics
    ("autopsy", "autopsy", "Digital Forensics", "guided", "GUI digital-forensics platform over The Sleuth Kit."),
    ("sleuthkit", "sleuthkit", "Digital Forensics", "guided", "Command-line disk-image forensic tools."),
    ("volatility3", "volatility3", "Digital Forensics", "guided", "Analyses a memory dump of a machine."),
    ("foremost", "foremost", "Digital Forensics", "local", "Recovers files from a disk image by their signatures."),
    ("exiftool", "libimage-exiftool-perl", "Digital Forensics", "local", "Reads/writes metadata of a file you give."),
    ("bulk-extractor", "bulk-extractor", "Digital Forensics", "local", "Pulls emails, numbers, URLs from a disk image."),
    # Reporting Tools
    ("faraday", "faraday", "Reporting Tools", "info", "Collaborative pentest findings/reporting platform."),
    ("maltego", "maltego", "Reporting Tools", "info", "Link-analysis and OSINT mapping (GUI)."),
    ("pipal", "pipal", "Reporting Tools", "local", "Analyses patterns in a password list you own."),
    # Social Engineering
    ("set", "set", "Social Engineering", "guided", "Social-Engineer Toolkit: phishing/payload builder.", "builds phishing and attack payloads"),
    ("king-phisher", "king-phisher", "Social Engineering", "guided", "Phishing-campaign framework.", "runs phishing campaigns"),
    ("gophish", "gophish", "Social Engineering", "info", "Phishing-simulation framework for awareness training."),
    # Hardware & Embedded
    ("flashrom", "flashrom", "Hardware & Embedded", "info", "Reads/writes BIOS/firmware flash chips."),
    ("openocd", "openocd", "Hardware & Embedded", "info", "On-chip debugging for embedded hardware."),
    # Automotive Security
    ("can-utils", "can-utils", "Automotive Security", "info", "Linux CAN-bus utilities for vehicle networks."),
    ("caringcaribou", "caringcaribou", "Automotive Security", "info", "Listener/sender for automotive CAN security testing."),
    # Cloud Security
    ("scoutsuite", "scoutsuite", "Cloud Security", "guided", "Audits YOUR cloud account's security posture.", "needs your cloud credentials"),
    ("prowler", "prowler", "Cloud Security", "guided", "AWS/Azure/GCP security best-practice assessment.", "needs your cloud credentials"),
    ("pacu", "pacu", "Cloud Security", "guided", "AWS exploitation framework.", "active cloud exploitation"),
    # Container Security
    ("trivy", "trivy", "Container Security", "local", "Scans YOUR container images/filesystems for known vulns."),
    ("grype", "grype", "Container Security", "local", "Finds known vulnerabilities in a container image or dir you own."),
    ("dockle", "dockle", "Container Security", "local", "Checks a container image against best practices."),
    ("kube-bench", "kube-bench", "Container Security", "local", "Checks YOUR Kubernetes cluster against the CIS benchmark."),
    ("kube-hunter", "kube-hunter", "Container Security", "guided", "Hunts for weaknesses in a Kubernetes cluster.", "active scanning of a cluster"),
    # Network Utilities
    ("netcat", "netcat-traditional", "Network Utilities", "info", "Reads/writes raw TCP/UDP connections (dual-use)."),
    ("socat", "socat", "Network Utilities", "info", "Multipurpose relay for bidirectional data."),
    ("hping3", "hping3", "Network Utilities", "guided", "Crafts custom TCP/IP packets.", "can flood/spoof; needs root"),
    # System Security
    ("chkrootkit", "chkrootkit", "System Security", "local", "Checks THIS machine for signs of rootkits."),
    ("rkhunter", "rkhunter", "System Security", "local", "Rootkit Hunter: scans THIS machine for rootkits/backdoors."),
    ("clamav", "clamav", "System Security", "local", "ClamAV antivirus: scans your own files for malware."),
    ("aide", "aide", "System Security", "info", "File-integrity monitoring."),
    # Cryptography
    ("openssl", "openssl", "Cryptography", "info", "TLS/crypto toolkit."),
    ("gpg", "gnupg", "Cryptography", "info", "Encryption and signing."),
    # Malware Analysis
    ("yara", "yara", "Malware Analysis", "local", "Matches files against malware-detection rules you provide."),
    ("capa", "capa", "Malware Analysis", "local", "Describes what a suspicious program can do, from the file."),
    ("pefile", "pefile", "Malware Analysis", "info", "Parses Windows PE executables (library)."),
    ("cuckoo", "cuckoo", "Malware Analysis", "guided", "Sandbox that detonates malware in isolation.", "run only in an isolated lab"),
    # Incident Response
    ("plaso", "plaso", "Incident Response", "guided", "Builds a super-timeline from forensic artefacts."),
    ("velociraptor", "velociraptor", "Incident Response", "guided", "Endpoint hunting and incident response."),
    # OSINT
    ("theharvester", "theharvester", "OSINT", "scan", "Gathers public emails/subdomains/hosts for a domain."),
    ("amass", "amass", "OSINT", "scan", "Maps a domain's attack surface (subdomains)."),
    ("sublist3r", "sublist3r", "OSINT", "scan", "Enumerates subdomains of a domain from public sources."),
    ("spiderfoot", "spiderfoot", "OSINT", "guided", "Automated OSINT across many sources."),
    ("sherlock", "sherlock", "OSINT", "info", "Finds a username across social networks."),
    ("shodan", "shodan", "OSINT", "info", "Queries the Shodan device search engine (needs key)."),
    # Mobile Security
    ("mobsf", "mobsf", "Mobile Security", "guided", "Analyses YOUR mobile app (static/dynamic)."),
    ("jadx", "jadx", "Mobile Security", "info", "Decompiles Android APKs to Java."),
    ("frida", "frida", "Mobile Security", "guided", "Instruments apps at runtime.", "runtime hooking of apps"),
    # Bluetooth Security
    ("bluetoothctl", "bluez", "Bluetooth Security", "info", "Manages and inspects Bluetooth devices."),
    ("btscanner", "btscanner", "Bluetooth Security", "guided", "Scans for discoverable Bluetooth devices."),
    ("spooftooph", "spooftooph", "Bluetooth Security", "guided", "Clones/spoofs Bluetooth device info.", "Bluetooth spoofing"),
]

TIERS = {"local": "I can run it (on your own machine/files)", "scan": "I can run it against a target you own",
         "guided": "I give you the command to run yourself", "info": "I can explain it"}


def catalog() -> list[dict]:
    out = []
    for e in _C:
        name, pkg, cat, tier, what = e[0], e[1], e[2], e[3], e[4]
        out.append({"name": name, "package": pkg, "category": cat, "tier": tier, "what": what,
                    "sensitive": e[5] if len(e) > 5 else ""})
    return out


def _run(cmd: list[str], runner=None, timeout: float = 20) -> tuple[int, str]:
    if runner is not None:
        return runner(cmd)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def installed(which=None, version=None) -> dict[str, str]:
    """-> {tool name: version or ''} for catalogue tools present on this machine. `which`/`version` injectable."""
    which = which or shutil.which
    out = {}
    for t in catalog():
        exe = which(t["name"]) or which(t["package"])
        if not exe:
            continue
        v = ""
        if version is not None:
            v = version(t["package"])
        else:
            code, text = _run(["dpkg-query", "-W", "-f=${Version}", t["package"]])
            v = text.strip() if code == 0 else ""
        out[t["name"]] = v
    return out


def discover_extra(run=None, known: set[str] | None = None, limit: int = 60) -> list[str]:
    """Security-related packages INSTALLED on the machine that aren't in the catalogue. They are information-only:
    discovery never grants execution. Real on a Kali box; usually empty elsewhere. -> package names."""
    known = known or {t["package"] for t in catalog()}
    code, text = _run(["dpkg-query", "-W", "-f=${Package} ${Section}\n"], runner=run, timeout=25)
    if code != 0:
        return []
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and "/" in parts[1] and parts[1].split("/")[0] in ("kali", "metasploit") \
                and parts[0] not in known:
            out.append(parts[0])
    return sorted(set(out))[:limit]


def search(query: str) -> list[dict]:
    q = (query or "").lower().strip()
    if not q:
        return []
    words = [w for w in re.findall(r"[a-z0-9]+", q) if len(w) > 1]
    rows = []
    for t in catalog():
        hay = f"{t['name']} {t['category']} {t['what']}".lower()
        score = sum(2 if w in t["name"] else 1 for w in words if w in hay)
        if score:
            rows.append((score, t))
    rows.sort(key=lambda x: -x[0])
    return [t for _, t in rows]


RECOMMEND = {
    "network": ["nmap", "arp-scan", "netdiscover", "masscan"],
    "website": ["whatweb", "nikto", "gobuster", "feroxbuster"], "web": ["whatweb", "nikto", "gobuster"],
    "wireless": ["kismet", "aircrack-ng", "airodump-ng"], "wifi": ["kismet", "aircrack-ng"],
    "malware": ["yara", "clamav", "capa", "binwalk"], "suspicious file": ["binwalk", "exiftool", "yara", "capa"],
    "file": ["exiftool", "binwalk", "yara"], "metadata": ["exiftool"],
    "forensic": ["sleuthkit", "autopsy", "foremost", "volatility3"], "memory": ["volatility3"],
    "password": ["john", "hashcat", "hashid"], "hash": ["hashid", "john", "hashcat"],
    "system": ["lynis", "chkrootkit", "rkhunter", "clamav"], "harden": ["lynis"], "rootkit": ["chkrootkit", "rkhunter"],
    "container": ["trivy", "grype", "dockle"], "kubernetes": ["kube-bench", "kube-hunter"],
    "cloud": ["prowler", "scoutsuite"], "domain": ["amass", "sublist3r", "theharvester", "dnsrecon"],
    "osint": ["theharvester", "amass", "spiderfoot"], "subdomain": ["amass", "sublist3r"],
    "sql": ["sqlmap"], "exploit": ["searchsploit", "metasploit"], "wordpress": ["wpscan"],
}


def recommend(goal: str) -> list[dict]:
    g = (goal or "").lower()
    names: list[str] = []
    for key, tools in RECOMMEND.items():
        if key in g:
            names += tools
    by_name = {t["name"]: t for t in catalog()}
    seen, out = set(), []
    for n in names:
        if n in by_name and n not in seen:
            seen.add(n)
            out.append(by_name[n])
    return out


def get(name: str) -> dict | None:
    return next((t for t in catalog() if t["name"] == (name or "").lower().strip()), None)


def describe(name: str, inst: dict | None = None) -> str:
    t = get(name)
    if t is None:
        return f"“{name}” isn't in my Kali catalogue. Try “search kali tools {name}”."
    inst = inst or {}
    status = (f"installed (v{inst[t['name']]})" if inst.get(t["name"]) else "installed") if t["name"] in inst \
        else "not installed"
    lines = [f"{t['name']} — {t['category']}", t["what"], f"Package: {t['package']}  ·  {status}",
             f"How I handle it: {TIERS[t['tier']]}."]
    if t["sensitive"]:
        lines.append(f"Sensitive: {t['sensitive']}. I won't run this; I'll give you the command to run yourself.")
    if t["tier"] == "scan":
        lines.append("Active tool: I'll only run it against a target you've registered as yours.")
    return "\n".join(lines)


def install_command(name: str) -> list[str] | None:
    t = get(name)
    return ["apt-get", "install", "-y", t["package"]] if t else None


def guided_steps(name: str, target: str = "") -> str:
    """The command + authorisation reminder for a tool Tony won't run himself."""
    t = get(name)
    if t is None:
        return ""
    tmpl = {
        "sqlmap": f"sqlmap -u \"{target or 'https://YOUR-SITE/page?id=1'}\" --batch",
        "hydra": "hydra -L users.txt -P words.txt TARGET SERVICE",
        "john": "john --wordlist=/usr/share/wordlists/rockyou.txt your-hashes.txt",
        "hashcat": "hashcat -m <mode> your-hashes.txt /usr/share/wordlists/rockyou.txt",
        "aircrack-ng": "airmon-ng start wlan0; airodump-ng wlan0mon; aircrack-ng -w wordlist capture.cap",
        "reaver": "reaver -i wlan0mon -b <YOUR-AP-BSSID> -vv",
        "metasploit": "msfconsole   # then: use <module>; set RHOSTS <your-host>; run",
        "wireshark": "sudo wireshark   # capture on your own interface",
        "tcpdump": f"sudo tcpdump -i <iface> -w capture.pcap",
        "bettercap": "sudo bettercap -iface <iface>   # your own network only",
    }.get(t["name"], f"{t['name']} …   (see: man {t['name']})")
    note = (f"\nWhy I don't run this for you: {t['sensitive']}." if t["sensitive"] else "")
    return (f"{t['name']} is a guided tool — run it yourself, only against something you're authorised to test:\n"
            f"    {tmpl}{note}\nInstall it first with: sudo apt-get install -y {t['package']}")


def summary(inst: dict, extra: list[str] | None = None) -> dict:
    cat = catalog()
    tiers = {k: sum(1 for t in cat if t["tier"] == k) for k in TIERS}
    return {"catalogued": len(cat), "installed": len(inst), "runnable_by_tony": tiers["local"] + tiers["scan"],
            "guided": tiers["guided"], "information": tiers["info"], "discovered_extra": len(extra or []),
            "categories": len(CATEGORIES)}


# ---- running the tools Tony MAY run: local (own machine/files) and scan (a registered owned target) ---------------
# argv is always a list (never a shell string), so a target can't inject a command. A tool with no runner here is
# treated as guided, whatever its tier claims.
WORDLIST = "/usr/share/wordlists/dirb/common.txt"

SCAN_RUNNERS = {   # name -> (argv builder from a validated target, timeout seconds, needs a wordlist?)
    "nmap": (lambda t: ["nmap", "-sV", "-T4", "--top-ports", "200", _host(t)], 300, False),
    "whatweb": (lambda t: ["whatweb", "--color=never", "--no-errors", t], 120, False),
    "nikto": (lambda t: ["nikto", "-h", t, "-maxtime", "180s", "-ask", "no"], 300, False),
    "gobuster": (lambda t: ["gobuster", "dir", "-u", t, "-w", WORDLIST, "-q", "-t", "20"], 300, True),
    "feroxbuster": (lambda t: ["feroxbuster", "-u", t, "-w", WORDLIST, "--silent", "-t", "20"], 300, True),
    "dirb": (lambda t: ["dirb", t, WORDLIST, "-S"], 300, True),
    "dnsrecon": (lambda t: ["dnsrecon", "-d", _host(t)], 180, False),
    "theharvester": (lambda t: ["theHarvester", "-d", _host(t), "-b", "bing,duckduckgo,crtsh"], 240, False),
    "amass": (lambda t: ["amass", "enum", "-passive", "-d", _host(t)], 300, False),
    "sublist3r": (lambda t: ["sublist3r", "-d", _host(t)], 240, False),
    "cewl": (lambda t: ["cewl", "-d", "1", t], 120, False),
    "dmitry": (lambda t: ["dmitry", "-winse", _host(t)], 180, False),
}

LOCAL_RUNNERS = {   # name -> (argv builder from an optional file/dir path, timeout, path required?)
    "lynis": (lambda p: ["lynis", "audit", "system", "--quick", "--no-colors"], 600, False),
    "chkrootkit": (lambda p: ["chkrootkit", "-q"], 300, False),
    "rkhunter": (lambda p: ["rkhunter", "--check", "--sk", "--nocolors", "--rwo"], 600, False),
    "clamav": (lambda p: ["clamscan", "-r", "-i", p], 600, True),
    "yara": (lambda p: ["yara", "-r", p], 120, True),    # p = "rules.yar target" handled by caller
    "exiftool": (lambda p: ["exiftool", p], 60, True),
    "binwalk": (lambda p: ["binwalk", p], 120, True),
    "foremost": (lambda p: ["foremost", "-i", p, "-o", "/tmp/foremost-out"], 300, True),
    "capa": (lambda p: ["capa", p], 180, True),
    "hashid": (lambda p: ["hashid", p], 30, True),
    "trivy": (lambda p: ["trivy", "--quiet", "filesystem", "--scanners", "vuln", p], 600, True),
    "grype": (lambda p: ["grype", p], 600, True),
    "dockle": (lambda p: ["dockle", "--no-color", p], 300, True),
    "kube-bench": (lambda p: ["kube-bench"], 300, False),
}


def _host(target: str) -> str:
    return re.sub(r"^\w+://", "", (target or "")).split("/")[0].split(":")[0]


def runnable(name: str) -> str:
    """'' if Tony may run it; else why not (so the skill can offer the guided command)."""
    n = (name or "").lower().strip()
    if n in LOCAL_RUNNERS or n in SCAN_RUNNERS:
        return ""
    t = get(n)
    if t is None:
        return "not a tool I know"
    return "guided"     # a real tool, but offensive/manual: Tony won't run it


def run_tool(name: str, target: str, which=None, runner=None) -> dict:
    """Run a local/scan tool. Caller MUST have checked approval and (for scan tools) that the target is owned.
    -> {"ok", "output", "cmd"} or {"error"}. argv only; never a shell."""
    import shutil as _sh
    n = (name or "").lower().strip()
    which = which or _sh.which
    scan = n in SCAN_RUNNERS
    build, timeout, needs = (SCAN_RUNNERS if scan else LOCAL_RUNNERS)[n] if (scan or n in LOCAL_RUNNERS) else (None, 0, False)
    if build is None:
        return {"error": f"{name} isn't one I run."}
    t = get(n)
    exe = which(t["name"]) or which(t["package"]) or which(n)
    if not exe and runner is None:
        return {"error": f"{t['name']} isn't installed. Install it with: sudo apt-get install -y {t['package']}"}
    if needs and not (target or "").strip():
        return {"error": f"{t['name']} needs a {'target' if scan else 'file or folder'}."}
    try:
        argv = build(target.strip() if target else "")
    except Exception as e:
        return {"error": f"couldn't build the command: {e}"}
    code, out = _run(argv, runner=runner, timeout=timeout)
    out = out.strip()
    if len(out) > 6000:
        out = out[:6000] + "\n… (trimmed)"
    return {"ok": code == 0, "output": out or "(no output)", "cmd": " ".join(argv)}
