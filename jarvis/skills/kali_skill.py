"""Tony's Kali Linux security-tool platform: browse and search the catalogue, see what's installed, install with
approval, run the tools he safely can (own machine / own registered target), and get the guided command for the rest.

Four hard gates keep this from becoming a weapon through Tony's own features:
  1. Only `local`/`scan` tools are ever run; offensive tools return a guided command, never execution.
  2. A `scan` tool runs only against a target the user registered as theirs (jarvis/scope.py).
  3. Running a tool always needs live approval and is excluded from the unattended/autonomous path.
  4. Running can't be reached from untrusted content: it needs the user's own direct message.
"""
from __future__ import annotations

from jarvis import kali, scope

from .base import Skill, SkillError


class KaliCatalog(Skill):
    name = "kali_tools"
    description = ("Tony's knowledge of the Kali Linux security tools (information only — this never runs anything). "
                   "action: 'list' (overview + counts), 'installed', 'missing', 'category' (with `query`), "
                   "'search' (with `query`), 'recommend' (best tools for a goal in `query`, e.g. 'analyse my network', "
                   "'investigate malware'), 'describe' (one tool in `query`). Use for 'what Kali tools do I have', "
                   "'which tool can audit my website', 'what's the best tool for X', 'is nmap installed'.")
    keywords = ("kali tools security pentest catalog catalogue installed available missing which tool best for "
                "network website malware wireless forensics scan audit nmap list what tools")
    triggers = (r"\bkali\b|\b(what|which|list).{0,30}\b(security|pentest|hacking|scanning) tools?\b|"
                r"\bwhich tool.{0,30}\b(analy[sz]e|audit|scan|investigate|inspect|test)\b|\bwhat tools are installed\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "installed", "missing", "category", "search", "recommend",
                                              "describe"], "default": "list"},
        "query": {"type": "string", "description": "the search text, category, goal or tool name for the action"}}}

    def _installed(self):
        try:
            return kali.installed()
        except Exception:
            return {}

    def run(self, action: str = "list", query: str = "") -> str:
        inst = self._installed()
        if action == "installed":
            if not inst:
                return "None of the catalogued Kali tools are installed on this machine yet."
            return "Installed security tools:\n" + "\n".join(
                f"- {n} ({kali.get(n)['category']}): {kali.TIERS[kali.get(n)['tier']]}" for n in sorted(inst))
        if action == "missing":
            miss = [t for t in kali.catalog() if t["name"] not in inst]
            return (f"{len(miss)} catalogued tools aren't installed. Say “install <tool>” for any you want. "
                    "Examples: " + ", ".join(t["name"] for t in miss[:20]) + ("…" if len(miss) > 20 else ""))
        if action == "category":
            cats = [c for c in kali.CATEGORIES if query.lower() in c.lower()] or kali.CATEGORIES
            out = []
            for c in cats[:3]:
                rows = [t for t in kali.catalog() if t["category"] == c]
                out.append(f"{c}:\n" + "\n".join(
                    f"- {t['name']}{' ✓' if t['name'] in inst else ''}: {t['what']}" for t in rows))
            return "\n\n".join(out)
        if action == "search":
            hits = kali.search(query)
            if not hits:
                return f"No Kali tool matches “{query}”."
            return f"Kali tools matching “{query}”:\n" + "\n".join(
                f"- {t['name']} ({t['category']}){' ✓installed' if t['name'] in inst else ''}: {t['what']}"
                for t in hits[:12])
        if action == "recommend":
            hits = kali.recommend(query)
            if not hits:
                return (f"I don't have a set recommendation for “{query}”. Try 'search kali tools {query}', or name "
                        "the area (network, website, malware, wireless, forensics, passwords, system, container).")
            lines = [f"For “{query}” I'd use:"]
            for t in hits[:6]:
                tag = "✓installed" if t["name"] in inst else "not installed"
                how = kali.TIERS[t["tier"]]
                lines.append(f"- {t['name']} ({tag}): {t['what']} — {how}.")
            return "\n".join(lines) + "\n(Tell the user this; don't run anything unless they ask.)"
        if action == "describe":
            return kali.describe(query, inst)
        # list
        extra = []
        try:
            extra = kali.discover_extra()
        except Exception:
            extra = []
        s = kali.summary(inst, extra)
        return (f"My Kali security toolkit: {s['catalogued']} tools I know across {s['categories']} categories; "
                f"{s['installed']} installed here. Of the catalogue, {s['runnable_by_tony']} I can run myself (on your "
                f"own machine or a target you register), {s['guided']} I give you the command for (offensive/manual "
                f"tools I won't run), {s['information']} I just explain"
                + (f"; {s['discovered_extra']} more security packages are installed that I treat as information-only "
                   "until a real integration is added" if extra else "")
                + ".\nAsk 'which tool for <goal>', 'search kali tools <x>', 'what's installed', or 'describe <tool>'. "
                "To run one: 'scan <my target> with <tool>'. (Tell the user this overview.)")


class KaliInstall(Skill):
    name = "install_security_tool"
    description = ("Install a Kali security tool from the catalogue (apt-get, needs approval and admin rights). "
                   "Installing a tool is not running it. Use for 'install nmap', 'install the wireshark tool'.")
    keywords = "install kali security tool apt get add nmap nikto wireshark setup"
    triggers = r"\binstall\b.{0,30}\b(kali|security|pentest|nmap|nikto|nmap|wireshark|sqlmap|hydra|metasploit|aircrack)\b"
    parameters = {"type": "object", "properties": {"tool": {"type": "string", "description": "the tool's name"}},
                  "required": ["tool"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        t = kali.get(args.get("tool", ""))
        return f"install {t['package'] if t else args.get('tool')} (apt-get, as administrator)"

    def run(self, tool: str) -> str:
        t = kali.get(tool)
        if t is None:
            return f"“{tool}” isn't in my catalogue. Say 'search kali tools {tool}' to find the right name."
        from jarvis.integrations.control import run_as_admin, run_command, is_admin
        cmd = f"apt-get install -y {t['package']}"
        code, out = (run_as_admin if not is_admin() else run_command)(cmd if is_admin() else f"bash -c '{cmd}'")
        if code == 0:
            return f"Installed {t['name']} ({t['package']}). " + (
                f"It's a {t['tier']} tool — " + kali.TIERS[t["tier"]] + ".")
        return f"Couldn't install {t['package']}: {out[:300]}"


class SecurityScan(Skill):
    name = "run_security_tool"
    description = ("RUN a security tool Tony is allowed to run: a local check of your own machine/files (lynis, "
                   "clamav, exiftool, binwalk, chkrootkit...), or an active scan of a target you've REGISTERED as "
                   "yours (nmap, nikto, whatweb, gobuster...). Always asks approval. For an offensive/manual tool it "
                   "gives you the command instead of running it. Use for 'scan my network 192.168.1.0/24 with nmap', "
                   "'check my site example.com with nikto', 'audit this machine with lynis', 'check this file for "
                   "malware'.")
    keywords = ("scan run security tool nmap nikto whatweb lynis clamav audit check my network website machine file "
                "malware for vulnerabilities")
    triggers = (r"\b(scan|audit|check|run)\b.{0,40}\b(with|using|for)\b.{0,20}\b(nmap|nikto|whatweb|gobuster|"
                r"feroxbuster|lynis|clamav|chkrootkit|rkhunter|binwalk|exiftool|trivy|yara|amass|sublist3r)\b|"
                r"\b(nmap|nikto|whatweb|lynis|clamav)\b.{0,30}\b(my|this|the)\b")
    parameters = {"type": "object", "properties": {
        "tool": {"type": "string", "description": "the tool to run (e.g. nmap, nikto, lynis)"},
        "target": {"type": "string", "description": "for a scan tool: the target you own (IP/range/URL/domain); for a "
                                                    "local tool: the file or folder to check (if it needs one)"}},
        "required": ["tool"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"run {args.get('tool')} against {args.get('target') or 'this machine'}"

    def precheck(self, args: dict):
        from jarvis import jobs
        if jobs.CURRENT.get() is not None:
            return ("I don't run security tools from a background task — they need you to start them directly. Ask me "
                    "in the chat.")
        return None

    def run(self, tool: str, target: str = "") -> str:
        t = kali.get(tool)
        if t is None:
            return f"“{tool}” isn't a tool I know. Say 'search kali tools {tool}'."
        why = kali.runnable(t["name"])
        if why:                                    # offensive/manual: hand over the command, never run it
            return (f"I don't run {t['name']} myself. {kali.guided_steps(t['name'], target)}\n"
                    "(Give the user this guided command; do not run it.)")
        is_scan = t["tier"] == "scan"
        if is_scan:
            if not target.strip():
                return f"{t['name']} needs a target you own. " + scope.describe(self.ctx.memory)
            if not scope.safe_target(target):
                return "That target has characters I won't pass to a scanner. Give a plain IP, range, domain or URL."
            if not scope.in_scope(self.ctx.memory, target):
                return (f"“{target}” isn't registered as yours, so I won't scan it — I only scan your own things. "
                        + scope.describe(self.ctx.memory)
                        + "\nRegister it with 'my network is …' / 'my domain is …' if it's yours.")
        try:
            res = kali.run_tool(t["name"], target)
        except Exception as e:
            raise SkillError(f"couldn't run {t['name']}: {e}") from e
        if res.get("error"):
            return res["error"]
        head = f"Ran: {res['cmd']}\n\n"
        body = res["output"]
        return head + body + "\n\n(Give the user the findings from this output as they are; don't invent any.)"


class MyScope(Skill):
    name = "my_targets"
    description = ("The networks and domains the user has registered as THEIRS, which is the only thing Tony will run "
                   "an active security scan against. action='list', 'add' (with `target`: 'my network is "
                   "192.168.1.0/24', 'my domain is example.com'), 'remove'. Use when they say what they own, or ask "
                   "what they've registered.")
    keywords = "my network my domain my site my target own register scope authorised targets what can you scan"
    triggers = (r"\bmy (network|domain|site|website|subnet|server|ip) (is|are)\b|\b(register|add|remove).{0,20}"
                r"(target|scope|network|domain)\b|\bwhat (targets|networks|domains) (are mine|can you scan)\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "add", "remove"], "default": "list"},
        "target": {"type": "string", "description": "a network range/IP or a domain"}}}

    def run(self, action: str = "list", target: str = "") -> str:
        mem = self.ctx.memory
        if action == "add":
            got = scope.add(mem, target)
            if not got:
                raise SkillError("give a network range/IP (like 192.168.1.0/24) or a domain (like example.com)")
            return (f"Registered your {got[0]} “{got[1]}”. I'll now run an active scan against it when you ask "
                    "(always with your approval). " + scope.describe(mem))
        if action == "remove":
            return ("Removed it. " + scope.describe(mem)) if scope.remove(mem, target) else \
                   ("That wasn't in your list. " + scope.describe(mem))
        return scope.describe(mem) + "\n(Tell the user this as it is.)"
