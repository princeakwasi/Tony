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
    ("ffuf", "ffuf", "Web Application Analysis", "guided", "Fast web fuzzer for paths, params and vhosts.", "needs a FUZZ placeholder; run it yourself"),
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
    ("crunch", "crunch", "Password Auditing", "info", "Generates wordlists from patterns."),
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
    ("searchsploit", "exploitdb", "Exploitation Frameworks", "local", "Searches the local Exploit-DB archive offline for a keyword."),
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
    ("pipal", "pipal", "Reporting Tools", "info", "Analyses patterns in a password list you own."),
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
    # --- more well-known tools (verified tiers) ---
    ("impacket", "impacket-scripts", "Post-Exploitation", "guided", "Python scripts for network-protocol attacks (SMB/Kerberos/etc).", "lateral-movement/attack toolkit"),
    ("netexec", "netexec", "Post-Exploitation", "guided", "Network service exploitation across hosts (ex-CrackMapExec).", "mass credential/attack tool"),
    ("responder", "responder", "Sniffing & Spoofing", "guided", "LLMNR/NBT-NS poisoner to capture credentials.", "active spoofing"),
    ("nuclei", "nuclei", "Vulnerability Analysis", "guided", "Template-based vulnerability scanner.", "runs thousands of active checks; owned targets only"),
    ("wapiti", "wapiti", "Web Application Analysis", "guided", "Black-box web-application vulnerability scanner.", "active web attack scanner"),
    ("enum4linux", "enum4linux", "Information Gathering", "scan", "Enumerates SMB/Windows shares and users on a host."),
    ("sslscan", "sslscan", "Vulnerability Analysis", "scan", "Checks a server's SSL/TLS configuration and ciphers."),
    ("wafw00f", "wafw00f", "Web Application Analysis", "scan", "Detects which web-application firewall a site uses."),
    ("subfinder", "subfinder", "OSINT", "scan", "Passive subdomain discovery for a domain."),
    ("httpx", "httpx-toolkit", "Information Gathering", "scan", "Probes a host for live web servers and details."),
    ("dnsenum", "dnsenum", "Information Gathering", "scan", "Enumerates DNS info and subdomains of a domain."),
    ("exploitdb", "exploitdb", "Exploitation Frameworks", "info", "Local Exploit-DB archive; searchsploit looks it up offline."),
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


def search(query: str, pool: list[dict] | None = None) -> list[dict]:
    q = (query or "").lower().strip()
    if not q:
        return []
    words = [w for w in re.findall(r"[a-z0-9]+", q) if len(w) > 1]
    rows = []
    for t in (pool if pool is not None else catalog()):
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
    "port": ["nmap"], "service": ["nmap"], "ssl": ["sslscan"], "tls": ["sslscan"], "certificate": ["sslscan"],
    "firewall": ["wafw00f"], "waf": ["wafw00f"], "smb": ["enum4linux"], "share": ["enum4linux"],
    "dns": ["dnsrecon", "dnsenum"], "antivirus": ["clamav"], "virus": ["clamav"], "scan file": ["clamav", "yara"],
    "image": ["exiftool", "binwalk"], "firmware": ["binwalk"], "photo": ["exiftool"], "exif": ["exiftool"],
    "vulnerab": ["nikto", "nuclei", "lynis"], "web server": ["whatweb", "nikto", "httpx"], "directory": ["gobuster", "feroxbuster"],
    "brute": ["hydra", "gobuster"], "login": ["hydra"], "crack": ["hashcat", "john"],
    "database": ["sqlmap"], "mobile": ["mobsf"], "android": ["apktool", "jadx"], "bluetooth": ["btscanner"],
    "cloud audit": ["prowler", "scoutsuite"], "docker": ["trivy", "dockle"], "vulnerability scan": ["nikto", "nuclei", "lynis"],
    "reverse": ["ghidra", "radare2"], "binary": ["binwalk", "radare2"], "packet": ["tcpdump", "wireshark"],
    "capture": ["tcpdump", "wireshark"], "mitm": ["bettercap"], "sniff": ["tcpdump", "bettercap"],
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


def get(name: str, pool: list[dict] | None = None) -> dict | None:
    n = (name or "").lower().strip()
    return next((t for t in (pool if pool is not None else catalog()) if t["name"] == n or t["package"] == n), None)


def describe(name: str, inst: dict | None = None, pool: list[dict] | None = None) -> str:
    t = get(name, pool)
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
    "enum4linux": (lambda t: ["enum4linux", "-A", _host(t)], 240, False),
    "sslscan": (lambda t: ["sslscan", "--no-colour", t], 120, False),
    "wafw00f": (lambda t: ["wafw00f", t], 120, False),
    "subfinder": (lambda t: ["subfinder", "-silent", "-d", _host(t)], 240, False),
    "httpx": (lambda t: ["httpx", "-silent", "-u", t], 120, False),
    "dnsenum": (lambda t: ["dnsenum", "--nocolor", _host(t)], 240, False),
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


# ---- live discovery of the WHOLE Kali ecosystem from the machine's own package metadata --------------------------
# Kali's official tool list IS its `kali-tools-*` metapackages. Reading their dependencies (apt) enumerates every
# tool in each category, with the real description/version — the authoritative, self-updating source. On a real Kali
# box this yields the full ~600+ collection; elsewhere it yields little. A discovered tool that isn't curated is
# information-only until a person assigns it a tier: discovery never grants execution (your point 9/10).
METAPACKAGES = {
    "kali-tools-information-gathering": "Information Gathering", "kali-tools-vulnerability": "Vulnerability Analysis",
    "kali-tools-web": "Web Application Analysis", "kali-tools-database": "Database Assessment",
    "kali-tools-passwords": "Password Auditing", "kali-tools-wireless": "Wireless Security",
    "kali-tools-reverse-engineering": "Reverse Engineering", "kali-tools-exploitation": "Exploitation Frameworks",
    "kali-tools-sniffing-spoofing": "Sniffing & Spoofing", "kali-tools-post-exploitation": "Post-Exploitation",
    "kali-tools-forensics": "Digital Forensics", "kali-tools-reporting": "Reporting Tools",
    "kali-tools-social-engineering": "Social Engineering", "kali-tools-crypto-stego": "Cryptography",
    "kali-tools-fuzzing": "Vulnerability Analysis", "kali-tools-802-11": "Wireless Security",
    "kali-tools-bluetooth": "Bluetooth Security", "kali-tools-rfid": "Hardware & Embedded",
    "kali-tools-sdr": "Hardware & Embedded", "kali-tools-hardware": "Hardware & Embedded",
    "kali-tools-voip": "Network Utilities", "kali-tools-windows-resources": "Post-Exploitation",
    "kali-tools-detect": "System Security", "kali-tools-protect": "System Security",
}
DISCO_KEY = "kali:discovered"
DISCO_TTL = 7 * 86400


def discover_catalog(run=None, with_desc=False, desc_cap: int = 500) -> list[dict]:
    """Every tool Kali lists, from the `kali-tools-*` metapackages on this machine. Real on Kali, ~empty elsewhere."""
    seen, out = set(), []
    for meta, cat in METAPACKAGES.items():
        code, text = _run(["apt-cache", "depends", "--no-recommends", "--no-suggests", meta], runner=run, timeout=40)
        if code != 0:
            continue
        for line in text.splitlines():
            m = re.match(r"\s*(?:Depends|Recommends):\s*([a-z0-9][a-z0-9.+-]{1,})", line)
            if not m:
                continue
            pkg = m.group(1)
            if pkg in seen or pkg.startswith("kali-"):
                continue
            seen.add(pkg)
            out.append({"name": pkg, "package": pkg, "category": cat, "what": "", "tier": "info",
                        "sensitive": "", "source": "kali-repo"})
    if with_desc:
        for t in out[:desc_cap]:
            code, text = _run(["apt-cache", "show", t["package"]], runner=run, timeout=10)
            if code == 0:
                d = re.search(r"^Description(?:-\w+)?:\s*(.+)$", text, re.M)
                if d:
                    t["what"] = d.group(1).strip()[:200]
    return out


def save_discovered(memory, rows: list[dict]) -> None:
    if memory is not None:
        memory.kv_set(DISCO_KEY, json.dumps({"at": __import__("time").time(), "rows": rows}, ensure_ascii=False))


def load_discovered(memory) -> list[dict]:
    try:
        d = json.loads(memory.kv_get(DISCO_KEY, "") or "{}") if memory is not None else {}
        return d.get("rows", []) if isinstance(d, dict) else []
    except (ValueError, AttributeError):
        return []


def discovered_stale(memory) -> bool:
    try:
        d = json.loads(memory.kv_get(DISCO_KEY, "") or "{}")
        return __import__("time").time() - float(d.get("at", 0)) > DISCO_TTL
    except (ValueError, AttributeError):
        return True


def merged(memory) -> list[dict]:
    """Curated tools (authoritative tier) + any discovered-only tools (information-only)."""
    cur = catalog()
    have = {t["package"] for t in cur} | {t["name"] for t in cur}
    extra = [t for t in load_discovered(memory) if t["package"] not in have and t["name"] not in have]
    return cur + extra


# ---- the integration registry: what's discovered / catalogued / installed / executable --------------------------
INTEGRATION = {"local": "fully integrated", "scan": "supervised execution", "guided": "guided manual operation",
               "info": "information-only"}
ISOLATED = {"cuckoo"}                                   # must run in an isolated lab
ADAPTER_CANDIDATES = {"volatility3", "autopsy", "sleuthkit", "bulk-extractor", "mobsf", "foremost"}


def has_runner(name: str) -> bool:
    n = (name or "").lower()
    return n in LOCAL_RUNNERS or n in SCAN_RUNNERS


def integration_of(t: dict) -> tuple[str, bool]:
    """-> (integration level in words, is it executable by Tony?). Executable is strictly 'has a working runner'."""
    name, tier = t["name"], t.get("tier", "info")
    if tier in ("local", "scan"):
        if has_runner(name):
            return (INTEGRATION[tier], True)
        return ("guided manual operation", False)        # a tier without a runner: not executed, handed over instead
    if name in ISOLATED:
        return ("isolated-lab (guided)", False)
    if name in ADAPTER_CANDIDATES:
        return ("specialized adapter needed", False)     # a real candidate for a future dedicated runner
    return (INTEGRATION[tier], False)


def registry(memory=None, inst: dict | None = None) -> dict:
    """Every tool with its true status. Honest: 'catalogued' != 'executable'."""
    inst = inst if inst is not None else installed()
    rows, counts = [], {"fully integrated": 0, "supervised execution": 0, "guided manual operation": 0,
                        "information-only": 0, "isolated-lab (guided)": 0, "specialized adapter needed": 0}
    cur_names = {t["name"] for t in catalog()}
    for t in (merged(memory) if memory is not None else catalog()):
        level, execu = integration_of(t)
        counts[level] = counts.get(level, 0) + 1
        rows.append({"name": t["name"], "category": t["category"], "tier": t.get("tier", "info"),
                     "integration": level, "executable": execu, "installed": t["name"] in inst,
                     "catalogued": t["name"] in cur_names, "source": t.get("source", "curated")})
    discovered = len(rows)
    executable = sum(1 for r in rows if r["executable"])
    return {"rows": rows, "counts": {
        "discovered": discovered, "catalogued": sum(1 for r in rows if r["catalogued"]),
        "installed": sum(1 for r in rows if r["installed"]), "executable": executable,
        "fully_integrated": counts["fully integrated"], "supervised": counts["supervised execution"],
        "guided": counts["guided manual operation"] + counts["isolated-lab (guided)"],
        "information_only": counts["information-only"], "needs_adapter": counts["specialized adapter needed"],
        "categories": len(CATEGORIES)}}


def registry_report(memory=None, inst: dict | None = None) -> str:
    c = registry(memory, inst)["counts"]
    return ("Kali integration registry:\n"
            f"- Tools known (catalogue + discovered on this machine): {c['discovered']}\n"
            f"- In my curated catalogue (verified integration tier): {c['catalogued']}\n"
            f"- Installed on this machine: {c['installed']}\n"
            f"- Executable by Tony (have a working runner): {c['executable']}  "
            f"(fully integrated {c['fully_integrated']} + supervised {c['supervised']})\n"
            f"- Guided (you run them; offensive/manual): {c['guided']}\n"
            f"- Information-only: {c['information_only']}\n"
            f"- Would need a specialised adapter to run safely: {c['needs_adapter']}\n"
            f"- Categories: {c['categories']}")


# ---- expansion: a safe offline adapter, dependency/health checks, execution history, auto-sync -------------------
import os as _os
import time as _time


def _safe_terms(q: str) -> list[str]:
    return [w for w in re.findall(r"[\w.+-]{1,40}", q or "")][:6]


LOCAL_RUNNERS["searchsploit"] = (lambda q: ["searchsploit", "--colour", *(_safe_terms(q) or ["-h"])], 60, True)


def depends(name: str, run=None) -> list[str]:
    """A catalogue tool's apt dependencies (real on a Debian/Kali box)."""
    t = get(name)
    if t is None:
        return []
    code, text = _run(["apt-cache", "depends", "--no-recommends", "--no-suggests", t["package"]], runner=run, timeout=20)
    if code != 0:
        return []
    return [m.group(1) for line in text.splitlines() for m in [re.match(r"\s*Depends:\s*([a-z0-9][a-z0-9.+-]+)", line)] if m]


def health(which=None, exists=None) -> dict:
    """Integration health of every tool Tony is wired to run: is the binary installed, and are its concrete
    dependencies (a wordlist, Exploit-DB) present? -> {ok, not_installed, broken}. Runs on the real machine."""
    which = which or shutil.which
    exists = exists or _os.path.exists
    ok, not_installed, broken = [], [], []
    for t in catalog():
        n = t["name"]
        if not has_runner(n):
            continue
        if not (which(n) or which(t["package"])):
            not_installed.append(n)
            continue
        needs_wl = n in SCAN_RUNNERS and SCAN_RUNNERS[n][2]
        if needs_wl and not exists(WORDLIST):
            broken.append({"tool": n, "why": f"needs a wordlist at {WORDLIST} — sudo apt-get install wordlists"})
            continue
        if n == "searchsploit" and not (exists("/usr/share/exploitdb") or exists("/opt/exploitdb")):
            broken.append({"tool": n, "why": "the Exploit-DB archive isn't present — sudo apt-get install exploitdb"})
            continue
        ok.append(n)
    return {"ok": sorted(ok), "not_installed": sorted(not_installed), "broken": broken}


def health_report(which=None, exists=None) -> str:
    h = health(which, exists)
    lines = [f"Integration health: {len(h['ok'])} working, {len(h['not_installed'])} not installed, "
             f"{len(h['broken'])} broken."]
    if h["ok"]:
        lines.append("Working now: " + ", ".join(h["ok"]))
    if h["not_installed"]:
        lines.append("Wired but not installed (say 'install <tool>'): " + ", ".join(h["not_installed"]))
    for b in h["broken"]:
        lines.append(f"Broken — {b['tool']}: {b['why']}")
    return "\n".join(lines)


def verified_executable(which=None, exists=None) -> set[str]:
    """Tools that aren't just wired but actually WORK here (point 9: never call a tool executable unless it works)."""
    return set(health(which, exists)["ok"])


# ---- execution history -------------------------------------------------------------------------------------------
HIST_KEY = "kali:history"


def log_run(memory, tool: str, target: str, ok: bool, cmd: str = "", kind: str = "run") -> None:
    if memory is None:
        return
    try:
        rows = json.loads(memory.kv_get(HIST_KEY, "[]") or "[]")
    except (ValueError, AttributeError):
        rows = []
    rows = (rows + [{"at": _time.strftime("%d %b %H:%M"), "tool": tool, "target": target[:80], "ok": bool(ok),
                     "kind": kind}])[-60:]
    memory.kv_set(HIST_KEY, json.dumps(rows, ensure_ascii=False))


def history_text(memory, limit: int = 15) -> str:
    try:
        rows = json.loads(memory.kv_get(HIST_KEY, "[]") or "[]")
    except (ValueError, AttributeError):
        rows = []
    if not rows:
        return "I haven't run any security tools yet."
    mark = {True: "✓", False: "✗"}
    return "Recent security-tool runs:\n" + "\n".join(
        f"- [{r['at']}] {r['tool']} {r.get('target') or ''} {mark.get(r['ok'], '·')}".rstrip() for r in rows[-limit:][::-1])


# ---- automatic catalogue synchronisation -------------------------------------------------------------------------
def sync(app, say, now=None) -> bool:
    """Refresh the discovered catalogue from the Kali repos when it's stale, and mention genuinely new tools.
    Safe everywhere: on a non-Kali machine discovery returns nothing and this does nothing. -> did it refresh?"""
    cfg = (getattr(app, "cfg", {}) or {}).get("kali") or {}
    mem = getattr(app, "memory", None)
    if mem is None or not cfg.get("enabled", True) or not cfg.get("auto_sync", True):
        return False
    if load_discovered(mem) and not discovered_stale(mem):
        return False
    try:
        rows = discover_catalog(with_desc=False)
    except Exception:
        return False
    if not rows:
        return False
    before = {r["package"] for r in load_discovered(mem)}
    save_discovered(mem, rows)
    new = [r["name"] for r in rows if r["package"] not in before]
    if before and new:
        say(f"🧰 Kali catalogue synced: {len(new)} new tool(s) available — {', '.join(new[:15])}"
            + ("…" if len(new) > 15 else "") + ". I've added them as information-only.")
    return True


def verify_report(memory=None, which=None, exists=None) -> str:
    """The real verification, run ON the machine: discovery + registry + health together."""
    inst = installed(which=which) if which else installed()
    reg = registry_report(memory, inst)
    hea = health_report(which, exists)
    disc = load_discovered(memory) if memory is not None else []
    disc_line = (f"\nLive discovery cache: {len(disc)} tools from this machine's Kali repos"
                 + (" (run 'discover kali tools' to refresh)" if not disc else "")) if memory is not None else ""
    return reg + "\n\n" + hea + disc_line
