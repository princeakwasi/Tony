"""The agent loop: retrieve memory -> select skills -> (model -> tools)* -> answer -> learn."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable

from jarvis import spill
from jarvis.llm.client import AssistantMessage
from jarvis.memory.extractor import extract_memory, summarise
from jarvis.memory.store import MemoryStore
from jarvis.skills.base import SkillError, take_reports
from jarvis.skills.registry import SkillRegistry
from jarvis.skills.system import now_string

from .parsing import StreamGate, coerce_args, parse_arguments, parse_text_tool_calls
from .prompts import SYSTEM_PROMPT, address_line, memory_block, topic_rules

log = logging.getLogger(__name__)
activity = logging.getLogger("jarvis.activity")

MAX_TOOL_RESULT = 8000
Confirm = Callable[[str], bool]
EventSink = Callable[[str, dict[str, Any]], None]


SCHEDULE_ASK = re.compile(
    r"\b(shifts?|rota|roster|dienstplan|work ?(schedule|days|hours|plan|page|site)|when (do |am |will )?i (have )?work"
    r"|have work|days? i (have )?(to )?work|am i working|do i work|my schedule)\b", re.I)
_WEEKDAY = r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?"


def _time_pattern(h: int, m: str) -> str:
    h12, ap = (h % 12 or 12), ("p" if h >= 12 else "a")
    return rf"(?<!\d)0?{h}[:.]{m}(?!\d)|(?<!\d){h12}(?:[:.]{m})?\s*{ap}\.?m\b"


def ungrounded_shifts(answer: str, evidence: str) -> list[str]:
    """Lines of a reply that state a day/time (a shift) not found in what the tools returned this turn."""
    lines = [ln.strip(" -*•\t") for ln in (answer or "").splitlines()]
    if len(lines) == 1:      # one-paragraph answer: check each sentence
        lines = re.split(r"(?<=[.;])\s+", lines[0])
    ev_lines = [ln for ln in (evidence or "").splitlines() if ln.strip()]
    another_day = re.compile(rf"\b{_WEEKDAY}\b|\d{{4}}-\d{{2}}-\d{{2}}|\b\d{{1,2}}[./]\d{{1,2}}\b", re.I)
    # a day's time is on its own line, or on the next line if that line doesn't start another day
    windows = [ln + (" " + ev_lines[i + 1] if i + 1 < len(ev_lines) and not another_day.search(ev_lines[i + 1]) else "")
               for i, ln in enumerate(ev_lines)] or [""]
    bad = []
    for ln in lines:
        times = re.findall(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)", ln)
        times += [(str((int(h) % 12) + (12 if ap.lower().startswith("p") else 0)), "00")
                  for h, ap in re.findall(r"(?<![\d:])(\d{1,2})\s*([ap])\.?m\b", ln, re.I)]
        day = re.search(rf"\b{_WEEKDAY}\s*(?:the\s*)?(\d{{1,2}})(?!\d|[:.]\d)", ln, re.I) or \
            re.search(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\.?\s*(?:of\s*)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", ln, re.I)
        if not times:
            continue
        h, m = times[0]
        tp = re.compile(_time_pattern(int(h), m), re.I)
        dp = re.compile(rf"(?<!\d)0?{int(day.group(2) if day.re.groups == 2 and day.group(1).isalpha() else day.group(1))}(?!\d)") if day else None
        if not any(tp.search(w) and (dp is None or dp.search(w)) for w in windows):
            bad.append(ln[:120])
    return bad


BROWSER_TOOLS = ("browser_tabs", "browser_switch_tab", "browser_read", "browser_look", "browse_web", "open_edge_window")
_CRED_ASK = re.compile(
    r"session[ _-]?(cookie|id|token)s?\b|\bsessionid\b|\bcookie (value|string|header)s?\b"
    r"|\b(paste|share|send|give|copy|provide)\b[^.?!\n]{0,40}\bcookies?\b"
    r"|\b(give|send|paste|tell|share|provide)\b( me)? (your|the) (password|login|username and password|credentials|"
    r"login details|sign[- ]?in details)\b", re.I)
_NEGATED = re.compile(r"\b(never|don'?t|do not|no need to|won'?t|not)\b[^.?!\n]{0,30}$", re.I)


def asks_for_credentials(text: str) -> bool:
    """True if a reply asks the user to hand over a website cookie / session / password (not a warning against it)."""
    for m in _CRED_ASK.finditer(text or ""):
        if not _NEGATED.search(text[max(0, m.start() - 60):m.start()]):
            return True
    return False


_CANT = re.compile(
    r"\bI(?:'m| am)? (?:can'?t|cannot|can not|unable to|not able to)\b(?! (?:find|see|locate) (?:any|a|the)| wait| believe| help (?:but|feeling)| stress| emphasi[sz]e| tell| say for sure| "
    r"guarantee| promise| recommend| be sure| confirm that| thank)"
    r"|\bI (?:don'?t|do not) have (?:the )?(?:ability|access|a (?:tool|way|function|skill)|any (?:tool|way)|tools?|"
    r"permission|the capability|the means)\b"
    r"|\b(?:as an ai|i'?m (?:just )?an ai|i'?m a (?:text-based|language model))\b"
    r"|\b(?:beyond|outside(?: of)?) my (?:capabilities|abilities|scope)\b"
    r"|\bnot (?:something|a feature|a capability) I (?:can|support|have)\b"
    r"|\bI (?:don'?t|do not) (?:currently )?support\b"
    r"|\byou(?:'ll| will)? (?:need|have) to do (?:that|this|it) (?:yourself|manually)\b", re.I)
_PROMISE = re.compile(
    r"^(?:(?:ok(?:ay)?|sure|certainly|of course|alright|right away|will do|on it|got it|yes)[,!. ]+(?:sir[,!. ]+)?)?"
    r"(?:I'?ll|I will|I'm going to|I am going to|let me|I'm (?:now )?(?:setting|creating|opening|adding|sending|"
    r"saving|checking|starting|doing|working))\b(?! know\b)", re.I)


_FACT_QUESTION = re.compile(
    r"^\W*(how (many|much)\b.*\b(have|has|had|did|were|was|is|are)\b|what (is|are|was|were) (the|your) "
    r"(total|number|count|views|status)\b|when did\b)", re.I)
_PREFERENCE = re.compile(r"\b(want|like|need|prefer|should|would|wish)\b", re.I)


def asks_user_for_facts(question: str) -> bool:
    """'How many posts have you published this week?': the kind of thing Tony must check himself, not ask."""
    q = question or ""
    return bool(_FACT_QUESTION.search(q)) and not _PREFERENCE.search(q)


def keep_own_words(text: str) -> str:
    """The model's reply minus anything that just re-tells a report (links, 'published', 'shared', 'posted')."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    keep = [p for p in parts if p.strip() and not re.search(r"https?://|\b(publish|published|shared|posted|blogger|"
                                                             r"facebook|twitter)\b|^\W*x\b", p, re.I)
            and not re.search(r"^\W*(all )?(done|finished|completed)\b|^\W*here (it is|you go)|anything else|"
                              r"what (would you like|next|else)|let me know|next instruction", p, re.I)]
    return " ".join(keep).strip()


CHROME_LINE = ("\n\nTony's browser window is now GOOGLE CHROME, not Edge (Edge kept failing, or the user chose "
               "Chrome): wherever these instructions say 'Edge window', it means his Chrome window. Say Chrome to the "
               "user. Sign-ins aren't shared between the two, so a site may need signing in to once in Chrome.")


def _chrome_line(skills) -> str:
    """When Tony works in Chrome instead of Edge, the instructions (which say 'Edge window') must say so."""
    for s in skills:
        cfg = getattr(getattr(s, "ctx", None), "config", None)
        if isinstance(cfg, dict):
            bc = cfg.get("browser") or {}
            on_chrome = bc.get("mode") == "edge" and str(bc.get("app") or "").strip().lower() == "chrome"
            return CHROME_LINE if on_chrome else ""
    return ""


def says_cant(text: str) -> bool:
    """The reply refuses on grounds of ability ("I can't", "I don't have access", "as an AI")."""
    return bool(_CANT.search(text or ""))


_NO_TOOL = re.compile(
    r"\b(?:I (?:don'?t|do not) have|I have no|there(?:'s| is) no|without) (?:a |an |any |the )?(?:\w+ )?"
    r"(?:tool|skill|function|capability|ability)\b"
    r"|\bno (?:\w+ )?(?:tool|skill|function) (?:for|to|that)\b"
    r"|\b(?:isn'?t|is not|aren'?t|are not) (?:available|offered) (?:to me )?in this session\b"
    r"|\bI(?:'m| am)? (?:can'?t|cannot|unable to|not able to) (?:save|sync|upload|write|create|put|send|move|copy|"
    r"export|import|add)\b", re.I)


def lacks_tool(text: str) -> bool:
    """'I did the news search, but I don't have a tool for the saving part': part done, the rest refused for want of
    a tool (usually it just wasn't among the few offered)."""
    return bool(_NO_TOOL.search(text or ""))


def promises_without_doing(text: str) -> bool:
    """The reply only announces doing it ("Sure, I'll set that reminder.") and is short: an empty promise."""
    t = (text or "").strip()
    return len(t) < 400 and bool(_PROMISE.search(t))


_WHEN = r"(from now on|going forward|moving forward|in (the )?future|next time|each time|every time)"
_FUTURE = re.compile(
    rf"\bI(?:'ll| will| am going to|'m going to)\b[^.!?\n]{{0,90}}\b{_WHEN}\b"
    rf"|\b{_WHEN}\b,?\s+I(?:'ll| will)\b"
    r"|\bI(?:'ll| will) (make sure|be sure|always|never|remember to|stick to)\b", re.I)


def promises_future(text: str) -> bool:
    """'I'll make sure to keep each article focused from now on': a promise about how Tony will work, which nothing
    keeps unless it's saved (remember) or changed in a tool."""
    return len(text or "") < 1500 and bool(_FUTURE.search(text or ""))


_RETRY = re.compile(r"\b(try (it )?(again|one more time)|another (attempt|try)|bear with me|give me a (moment|minute|"
                    r"second)|i'?ll get back to you|let me (try|have another go))\b", re.I)


def promises_retry(text: str) -> bool:
    """'I'll try one more time, bear with me': nothing happens after a reply is sent."""
    return bool(_RETRY.search(text or ""))


_DONE = re.compile(r"\bI(?:'ve| have)\s+(?:now |already |just |also |successfully )?(?:set up|scheduled|set|created|"
                   r"saved|added|arranged|turned on|enabled|configured|booked|put (?:it|that|them) (?:in|on))\b", re.I)
_WATCH = re.compile(r"\bI(?:'ll| will)\s+(?:keep an eye on|keep track of|monitor|watch (?:the|for)|prompt you|ping you|"
                    r"remind you|nudge you|alert you|check back|come back to you|message you when|let you know when)\b",
                    re.I)


SELF_CHANGE = (r"\b(disabled|turned off|switched off|removed|fixed|patched|changed|modified|adjusted|reconfigured|"
               r"tweaked|rewr(?:ote|itten)|stopped|blocked)\b[^.\n]{0,40}\b(step|process|sync(?:ing)?|feature|"
               r"behaviou?r|code|logic|routine|mechanism|placeholder|pipeline|workflow|bug|glitch)s?\b")
SELF_CHANGE_TOOLS = {"my_rules", "my_autonomy", "set_model_mode", "fix_problems", "undo", "update_yourself",
                     "stop_task", "watch_page", "remove_custom_skill", "create_skill", "remember", "write_file",
                     "run_shell", "build_project", "build_app", "kill_process", "close_app"}

CLAIMS = [   # a past-tense claim in the reply -> tools that can actually have done it
    (r"(synced|synchroni[sz]ed|uploaded|pushed|imported|sent|saved|copied|added)\b[^.\n]{0,50}\b(to|into|in) "
     r"(your |the )?(blogger|blog)\b", {"blog_sync_drafts", "blog_files", "blog_draft_post", "blog_draft_batch",
                                         "blog_publish", "blog_fix_drafts"}),
    (r"\b(published|posted)\b(?![^.\n]{0,20}\b(?:by you|yourself)\b)",
     {"blog_publish", "share_blog_post", "share_to_facebook_page", "share_to_x"}),
    (r"\bshared\b[^.\n]{0,40}\b(facebook|x|twitter)\b", {"blog_publish", "share_blog_post", "share_to_facebook_page",
                                                            "share_to_x"}),
    (r"\b(moved|renamed|deleted|removed|created|copied|organi[sz]ed)\b[^.\n]{0,40}\b(files?|folders?|documents?)\b",
     {"move_file", "delete_file", "create_folder", "write_file", "copy_file", "rename_file", "organize_folder",
      "run_shell", "build_project", "blog_export_drafts"}),
    (r"\b(sent|emailed)\b[^.\n]{0,30}\b(email|e-mail|mail|message)\b", {"send_email", "reply_email"}),
    (r"\b(installed|uninstalled)\b", {"install_app", "uninstall_app", "run_shell", "app_tools"}),
    (r"\b(sent|placed|made|started|initiated|triggered)\b[^.\n]{0,25}\bcall(s| request)?\b|\bcalled you\b|"
     r"\b(calling|ringing) you\b", {"call_me"}),
    # 'I've now disabled that placeholder step': a change to how Tony himself works. Only these tools change that;
    # cleaning up the results (deleting drafts, files) changes nothing about what made them.
    (SELF_CHANGE, SELF_CHANGE_TOOLS),
]
_CLAIMER = re.compile(r"\b(I|I've|I'd|we|we've|have been|has been|were|was|are now|is now|all|both)\b", re.I)


def unbacked_claims(text: str, ok_tools: set[str]) -> list[str]:
    """Things the reply says were done ('I've synced 15 files to Blogger', 'Synced them to Blogger.') that no
    successful tool in this reply could have done. -> the claims, as written."""
    out = []
    t = text or ""
    for pat, tools in CLAIMS:
        for m in re.finditer(pat, t, re.I):
            sentence = re.split(r"[.!?\n]", t[:m.start()])[-1]
            if re.search(r"\b(not|n't|never|no|haven't|didn't|wasn't|weren't|can|could|will|would|should|to)\b",
                         sentence, re.I):
                continue                                     # "I haven't synced", "I can sync", "to publish"
            if re.search(r"\balready\s*$", sentence, re.I):
                continue                                     # "they're already published": a status Tony read, not an act
            if sentence.strip() and not _CLAIMER.search(sentence):
                continue                                     # someone/something else did it
            around = sentence + t[m.end():m.end() + 40].split(".")[0]
            if re.search(r"\b(earlier|yesterday|last (time|week|night|month)|previously|on (mon|tues|wednes|thurs|fri|"
                         r"satur|sun)day|ago)\b", around, re.I):
                continue                                     # about an earlier day, not this reply
            if not (ok_tools & tools):
                out.append(m.group(0).strip())
    return list(dict.fromkeys(out))


def claims_done(text: str) -> bool:
    """'I have set up the schedule...' / 'I'll keep an eye on the time and prompt you': with no tool called, nothing
    was saved and nothing will run later, so the user is told something false."""
    t = text or ""
    return len(t) < 1500 and bool(_DONE.search(t) or _WATCH.search(t))


_HAND_BACK = re.compile(
    r"\bplease (re-?)?open\b|\blet me know when (it'?s|it is|that'?s) (ready|open|done|loaded)\b"
    r"|\b(click|tap|press|select|scroll|open|type)\b[^.?!\n]{0,40}\byourself\b"
    r"|\b(could|can|would|will) you (please )?(click|tap|press|select|scroll|open|go to)\b"
    r"|\b(check|look at|read|open|view) (it|them|that|this|the [\w ]{1,25}?) (yourself|for me)\b"
    r"|\b(could|can|would|will) you (please )?(check|look at|read|look up|copy|paste|send me|type out|tell me|"
    r"let me know)\b[^.?!\n]{0,80}\b(schedule|shifts?|rota|roster|dates?|page|window|tab|site|screen|what (they|it) "
    r"(are|is|says?))\b"
    r"|\b(just )?(let me know|tell me) what (they|it|the [\w ]{1,20}) (are|is|says?|shows?)\b"
    r"|\b(let me know|tell me) how (you['’]?d|you would) like (me )?to proceed\b|\bhow would you like (me )?to proceed\b",
    re.I)


def hands_back(text: str) -> bool:
    """'Could you please check the schedule yourself and let me know what the shifts are?': Tony giving the user the
    job his browser tools do."""
    return bool(_HAND_BACK.search(text or ""))


_WHICH_FIRST = re.compile(
    r"\b(which|what)( one| ones)?( of (these|them|those|the \w+))?( issues?| problems?| items?| tasks?| fix(es)?)? "
    r"(should|shall|do you want|would you like|you'?d like)( me| i)?( to)?\b[^.?!\n]{0,30}"
    r"\b(first|tackle|prioriti[sz]e|start (with|on))\b"
    r"|\b(let me know|tell me) (which|what)\b[^.?!\n]{0,40}\b(you'?d like|you would like|you want) me to "
    r"(tackle|fix|handle|address|start|work on|prioriti[sz]e)\b"
    r"|\bwhere (would you like|do you want) me to (start|begin)\b|\b(should|shall) i (start|begin) with\b",
    re.I)


def asks_which_first(text: str) -> bool:
    """'Let me know which one you'd like me to tackle first': a list of problems handed back for the user to pick
    an order, when Tony's tools can simply do them all."""
    return bool(_WHICH_FIRST.search(text or ""))


_ASKS_FOR_CODE = re.compile(
    r"\b(need|provide|send|give|share|paste|supply|have)\b[^.?!\n]{0,40}\b(code snippets?|snippets? of (the )?code|"
    r"(sample|example|source|starter|working|proper) code|(dart|flutter|python|javascript|java|kotlin|html|css) code)\b"
    r"|\b(need|provide|send|give|share|supply|have)\b[^.?!\n]{0,40}\b(clearer|more detailed|more specific|better|"
    r"proper|fuller|complete|detailed) spec(ification)?s?\b", re.I)


def asks_for_code(text: str) -> bool:
    """'I'll need a proper code snippet or a clearer specification to continue': the user asked to write the code
    they asked Tony to write (a failed build_app/build_project is Tony's to restart, not the user's to code)."""
    return bool(_ASKS_FOR_CODE.search(text or ""))


_OFFER = re.compile(r"\b(if you'?d like|would you like me to|shall i|do you want me to|want me to|just (let me know|say "
                    r"the word|tell me)|let me know (if|and|when)|i can (do|set|run|save) (that|it|this) (now|for you))\b",
                    re.I)


def offers_tool_instead(text: str, tools: set[str]) -> str | None:
    """'If you'd like me to set that up, just let me know and I'll run the blog_publish_plan command': the reply
    names one of the tools it has and offers instead of calling it. -> that tool's name."""
    t = text or ""
    if not _OFFER.search(t):
        return None
    low = t.lower()
    for name in sorted(tools, key=len, reverse=True):
        if "_" in name and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", low):   # its real (internal) name
            return name
    return None


CAN_DO = [   # what a refusal talks about -> the tools that do exactly that
    (r"\b(click|tap|press|button|link|scroll|mouse)\b", ["click_on_screen", "keyboard_input", "send_screenshot"]),
    (r"\b(type|typing|keyboard|key ?press|shortcut)\b", ["keyboard_input"]),
    (r"\b(install|uninstall|software|program)\b", ["install_app", "uninstall_app"]),
    (r"\b(powershell|command prompt|cmd|terminal|command line|run (a|the|this) command)\b", ["run_shell"]),
    (r"\b(screen ?shot|screen|monitor|display)\b", ["send_screenshot", "look_at_screen"]),
    (r"\b(window|minimi[sz]e|maximi[sz]e)\b", ["control_window"]),
    (r"\b(open|launch|close|quit)\b.{0,20}\b(app|application|program)\b", ["open_app", "close_app"]),
    (r"\b(restart|shut ?down|lock|sleep|volume|brightness)\b", ["computer_power", "sound_and_screen"]),
    (r"\b(tab|tabs)\b", ["browser_switch_tab", "browser_tabs"]),
    (r"\b(keep an eye|keep (watching|checking)|monitor|watch|let me know when|tell me when|notify me|alert me)\b",
     ["watch_page"]),
    (r"\b(fix|repair) (it|them|that|yourself|the (problem|issue|error)s?)\b", ["fix_problems"]),
]

WATCH_ASK = re.compile(
    r"\b(keep an eye|keep (watching|checking)|monitor|watch)\b.{0,80}\b(let me know|tell me|notify|alert|message|call|"
    r"inform)\b|\b(let me know|tell me|notify me|alert me|message me|call me|inform me)\b.{0,20}\b(when|once|as soon as|"
    r"the moment)\b.{0,80}\b(approv\w*|appears?|changes?|shows?|reviewed|accepted|rejected|out|posted|available)\b", re.I)


def refused_tools(text: str) -> list[str]:
    """The tools that do what a refusal says can't be done ('I can't click...' -> click_on_screen ...)."""
    out: list[str] = []
    for pat, names in CAN_DO:
        if re.search(pat, text or "", re.I):
            out += [n for n in names if n not in out]
    return out


def nudge_note(answer: str, more: list[str]) -> str:
    if promises_retry(answer):
        return ("(System note, not from the user: you said you'd try again or asked them to wait, but nothing happens "
                "after you reply. Either call the tool again NOW (another subject or settings), or tell the user "
                "plainly what failed and what they can do. Don't promise a later attempt.)")
    if not (answer or "").strip():
        return ("(System note, not from the user: your reply was EMPTY, so the user got nothing. Do what they asked "
                "now with the right tool" + (f" (more are offered now: {', '.join(more)})" if more else "")
                + ", then answer in words. Never reply with nothing.)")
    if claims_done(answer) and not promises_future(answer) and not says_cant(answer):
        return ("(System note, not from the user: your reply says something was set up/scheduled/saved, or that you'll "
                "watch the time and come back to them, but you called no tool in this reply. Nothing is saved and "
                "nothing runs after you reply unless a tool does it (blog_publish_plan for publishing schedules, "
                "add_reminder / schedule_followup for reminders, remember for rules)"
                + (f"; more tools are offered now: {', '.join(more)}" if more else "") + ". If the user asked for it "
                "now, call the tool NOW and report what it returned. If it's about something from earlier, check with "
                "the tool that shows it (don't redo things like sending or publishing); if it isn't there, say plainly "
                "it was never saved, and set it up now if they agreed to it. Never claim it's done without a tool.)")
    if promises_future(answer) and not says_cant(answer):
        return ("(System note, not from the user: you promised to work differently from now on, but a promise alone "
                "changes nothing: you forget it. Call remember NOW with the rule as one short sentence starting 'User "
                "wants...' (e.g. 'User wants each blog post to cover one story only, no unrelated news'). If a tool can "
                "do what they asked right now (fix a draft, redo something), do that too. Then say in one sentence what "
                "you saved and did.)")
    what = ("You said you can't, but you CAN: you control the user's computer (clicking, typing, installing, "
            "commands, windows, screenshots); the tools for it are offered now" if says_cant(answer)
            else "You said you'd do it but called no tool, so nothing happened")
    return (f"(System note, not from the user: {what}" + (f" (new: {', '.join(more)})" if more else "") + ". "
            "Do the user's request NOW by calling the right tool, then say in one sentence what you did. Only if no tool "
            "can do it at all: say exactly which ability is missing and offer to add it with create_skill. Don't "
            "apologise, don't explain what AIs can't do, don't send the user off to do it themselves.)")


class Agent:
    def __init__(
        self,
        router,
        registry: SkillRegistry,
        memory: MemoryStore,
        confirm: Confirm,
        *,
        max_steps: int = 6,
        top_k_skills: int = 5,
        history_char_budget: int = 12000,
        facts_per_turn: int = 5,
        learn: bool = True,
        on_event: EventSink | None = None,
        context_provider: Callable[[], str] | None = None,
    ):
        self.router = router
        self.registry = registry
        self.memory = memory
        self.confirm = confirm
        self.max_steps = max_steps
        self.top_k = top_k_skills
        self.budget = history_char_budget
        self.facts_per_turn = facts_per_turn
        self.learn = learn
        self.on_event = on_event or (lambda kind, data: None)
        self.context_provider = context_provider
        from jarvis.approval import ApprovalPolicy
        self.approval = ApprovalPolicy()  # default: confirm risky actions; from_config overrides from `approval:`
        self.stop_flag = threading.Event()  # set by 'stop' while a turn is running: no further step is taken
        from collections import deque
        self.timings: deque = deque(maxlen=20)   # where the time went in recent replies (speed_report)
        self._inbox: list[str] = []          # messages Jarvis said on its own (greeting, alerts, follow-ups)
        self._inbox_lock = threading.Lock()
        self._bg: list[threading.Thread] = []
        # lighter settings used while the router is in offline mode (a small local model on a CPU
        # is slow and has a short context window): e.g. {"top_k_skills": 3, "history_char_budget": 3000, "learn": False}
        self.offline_overrides: dict[str, Any] = {}
        self.reset()

    @classmethod
    def from_config(cls, cfg: dict[str, Any], router, registry, memory, confirm, **kw) -> "Agent":
        a = cfg.get("agent", {})
        from jarvis.approval import ApprovalPolicy
        from jarvis.config import assistant_name
        agent = cls(
            router, registry, memory, confirm,
            max_steps=a.get("max_steps", 6), top_k_skills=a.get("top_k_skills", 5),
            history_char_budget=a.get("history_char_budget", 12000), facts_per_turn=a.get("facts_per_turn", 5), **kw,
        )
        agent.name = assistant_name(cfg)
        agent.smart_routing = bool(a.get("smart_routing", True))
        agent.smart_tools = bool(a.get("smart_tools", False))
        agent.obey_check = bool(a.get("obey_check", False))
        agent.quick_lane = bool(a.get("quick_lane", False))
        agent.fresh_facts = bool(a.get("fresh_facts", True))
        agent.ask_when_unsure = bool(a.get("ask_when_unsure", False))
        agent.browse_max_steps = int(a.get("browse_max_steps", 15))
        agent.long_job_rounds = int(a.get("long_job_rounds", 4))
        agent.tool_note_after = float(a.get("tool_note_after", 120))
        agent.tool_give_up_after = float(a.get("tool_give_up_after", 480))
        ss = cfg.get("selfstudy") or {}
        agent.use_learned = bool(ss.get("enabled", True) and ss.get("use_in_answers", True))
        agent.resume_recent(hours=float(a.get("resume_hours", 12)), max_chars=int(a.get("resume_chars", 3000)),
                            summary_days=float(a.get("resume_summary_days", 30)))
        agent.address_as = str((cfg.get("user") or {}).get("address_as") or "").strip()
        agent.approval = ApprovalPolicy.from_config(cfg)
        agent.cfg = cfg                                  # live settings (e.g. autonomy, changed while running)
        agent.offline_overrides = dict(cfg.get("offline_agent") or {})
        return agent

    def reset(self) -> None:
        if getattr(self, "session_id", None):
            self._background(self.end_current_session, self.session_id, self.summary)
        self.session_id = self.memory.new_session()
        self.history: list[dict[str, Any]] = []
        self.summary = ""
        self.recent_skills: list[str] = []

    def resume_recent(self, hours: float = 12, max_chars: int = 3000, summary_days: float = 30) -> int:
        """After a restart (Tony restarts himself to update), carry on the conversation instead of starting blank:
        load the last few exchanges from the previous session, plus its summary. Returns how many messages came back."""
        if (hours <= 0 and summary_days <= 0) or self.history:
            return 0
        try:
            msgs = self.memory.recent_messages(limit=12, max_age_hours=hours, exclude_session=self.session_id) if hours > 0 else []
        except Exception:
            log.exception("couldn't resume the previous conversation")
            return 0
        kept: list[dict[str, Any]] = []
        used = 0
        for m in reversed(msgs):                       # newest first, within the size budget
            text = (m["content"] or "")[:1200]
            if used + len(text) > max_chars:
                break
            kept.insert(0, {"role": m["role"], "content": text})
            used += len(text)
        while kept and kept[0]["role"] != "user":      # a conversation must start with the user
            kept.pop(0)
        self.history = kept
        try:   # the summary of the last conversation comes back however old it is (up to `summary_days`):
            #    it ends with what was still open, so unfinished business isn't lost after a day or a week
            import datetime as dt
            last = self.memory.recent_summaries(limit=1, exclude=self.session_id)
            if last and last[0].get("summary"):
                started = dt.datetime.fromisoformat(last[0]["started"]).astimezone()
                age = dt.datetime.now().astimezone() - started
                if age <= dt.timedelta(days=summary_days):
                    when = "earlier today" if age < dt.timedelta(hours=18) else f"{started:%A %d %B}"
                    self.summary = f"(Your last conversation, {when}) " + last[0]["summary"][:900]
        except Exception:
            pass
        return len(kept)

    def end_current_session(self, session_id: str | None = None, prior: str = "") -> None:
        """Summarise a finished session so it's recallable later, then mark it ended. Safe to call at shutdown."""
        sid = session_id or self.session_id
        transcript = self.memory.session_transcript(sid)
        if len(transcript) >= 2:
            summary = summarise(self.router, prior or self.summary, transcript)
            if summary:
                self.memory.set_summary(sid, summary)
        self.memory.end_session(sid)

    def inject_assistant(self, text: str) -> None:
        """Record something Jarvis said proactively so the user's next reply is understood in context."""
        with self._inbox_lock:
            self._inbox.append(text)
        self.memory.add_message(self.session_id, "assistant", text)

    # ------------------------------------------------------------------------
    progress: Callable[[str], None] | None = None   # set per turn by the dashboard/Telegram: "searching the web for ..."

    def run(self, user_text: str, stream: Callable[[str], None] | None = None,
            progress: Callable[[str], None] | None = None) -> str:
        """One turn. With the 'first message of the day' brief on, the day's first message gets the brief first.
        `progress` hears what Tony is doing at each step, so the user isn't left in silence."""
        self.progress = progress
        from jarvis import channels as _channels
        _channels.set_progress(progress)
        try:
            return self._run_with_brief(user_text, stream)
        finally:
            self.progress = None
            _channels.set_progress(None)
            from .leases import DESKTOP                  # the screen is free for other tasks again
            DESKTOP.release(self)

    def _run_with_brief(self, user_text: str, stream: Callable[[str], None] | None = None) -> str:
        brief = self._first_brief_of_day(user_text)
        if brief and stream:
            stream(brief + "\n\n")
        answer = self._run(user_text, stream)
        return (brief + "\n\n" + answer) if brief else answer

    first_brief = None   # set by build_app when briefing.time is "first": a callable returning the brief text

    use_learned = False   # set by from_config when selfstudy.use_in_answers is on

    def _learned(self, user_text: str) -> str:
        if not self.use_learned or len((user_text or "").split()) < 3:
            return ""
        try:
            from jarvis.selfstudy import relevant_notes
            return relevant_notes(self.memory, user_text)
        except Exception:
            return ""

    def _first_brief_of_day(self, user_text: str) -> str:
        import datetime as dt
        import re as _re

        from jarvis.config import find_secret
        if self.first_brief is None or find_secret(user_text) or _re.search(r"\bEAA[A-Za-z0-9]{40,}", user_text or ""):
            return ""
        day = (dt.datetime.now().astimezone() - dt.timedelta(hours=4)).date().isoformat()   # a 'day' starts at 04:00
        if self.memory.kv_get("brief:first_day") == day:
            return ""
        self.memory.kv_set("brief:first_day", day)
        for s in getattr(self.registry, "skills", {}).values():   # they asked for the brief itself: give it once
            pat = getattr(s, "direct", "")
            if s.name == "daily_briefing" and pat and _re.search(pat, user_text, _re.I):
                return ""
        try:
            return self.first_brief() or ""
        except Exception:
            log.exception("first-message brief failed")
            return ""

    def _run(self, user_text: str, stream: Callable[[str], None] | None = None) -> str:
        t_start = time.monotonic()
        wait0, fail0 = getattr(self.router, "waited_total", 0.0), getattr(self.router, "failovers", 0)
        shared = getattr(next(iter(getattr(self.registry, "skills", {}).values()), None), "ctx", None)
        if shared is not None:
            shared.user_text = user_text            # tools can check what the user actually asked (e.g. to close)
        t_llm = t_tools = 0.0
        llm_calls = 0
        self.went_ahead = []                             # actions done because no approval answer came in time
        saved = self._intercept_secret(user_text)
        if saved is not None:   # a key was pasted: it's saved and NOT remembered, logged or sent to any AI model
            if stream:
                stream(saved)
            return saved
        with self._inbox_lock:
            for said in self._inbox:
                self.history.append({"role": "assistant", "content": said})
            self._inbox.clear()
        self.memory.add_message(self.session_id, "user", user_text)
        direct = self._direct_answer(user_text)
        if direct is not None:   # a question one of Tony's own status tools answers exactly: no model in between
            if stream:
                stream(direct)
            self.memory.add_message(self.session_id, "assistant", direct)
            self.history += [{"role": "user", "content": user_text}, {"role": "assistant", "content": direct}]
            return direct
        local_only = getattr(self.router, "mode", "online") == "offline"
        try:   # all online models out for now: the small local model answers, so send it the small prompt too
            local_only = local_only or bool(self.router.only_local_left("chat"))
        except Exception:
            pass
        lean = self.offline_overrides if local_only else {}
        facts = self.memory.relevant_facts(user_text, k=lean.get("facts_per_turn", self.facts_per_turn))
        skills = self.registry.select(user_text, lean.get("top_k_skills", self.top_k), sticky=self.recent_skills)
        from jarvis import rules as standing
        from . import task as tasks
        understood: dict = {"tools": [], "steps": [], "dont": [], "relates": "", "rule": "", "meaning": {}, "unclear": {}}
        track = getattr(self, "track_task", True)        # a background task doesn't replace the conversation's task
        active = tasks.load(self.memory) if track else None   # what they last told Tony to do (kept across restarts)
        quick = False                                    # a short plain question: ONE model call (see quick.py)
        if getattr(self, "quick_lane", False):
            from .quick import is_quick
            said = next((m.get("content") or "" for m in reversed(self.history) if m.get("role") == "assistant"), None)
            busy = bool(active) and time.time() - float(active.get("at", 0) or 0) <= tasks.INFER_AGE
            quick = is_quick(user_text, task_in_progress=busy) and tasks.relation(
                user_text, active, "new", " ".join(said.split()) if said is not None else None) == "new"
            if quick:
                activity.info("turn: quick question: no tool picker, no instruction check")
        if getattr(self, "smart_tools", False) and not local_only and not quick:
            # word matching misses tools whose description uses other words than the user: a fast model reads the
            # whole tool list and names what this request needs. Only ever ADDS tools; any failure changes nothing.
            from .picker import understand
            t_pick = time.monotonic()
            last_reply = next((m.get("content") or "" for m in reversed(self.history) if m.get("role") == "assistant"), "")
            have = {s.name for s in skills}
            added = []
            from jarvis import dictionary as _words
            understood = understand(self.router, self.registry, user_text, recent=last_reply,
                                    active=tasks.describe(active) if active else "",
                                    words=_words.used_in(self.memory, user_text))
            for name in understood["tools"]:
                sk = self.registry.get(name)
                if sk is None or name in have or getattr(sk, "trigger_only", False):
                    continue
                if getattr(sk, "avoid", "") and re.search(sk.avoid, user_text, re.I):
                    continue
                skills.append(sk)
                have.add(name)
                added.append(name)
            if added:
                activity.info("turn: tool picker added %s (%.1fs)", added, time.monotonic() - t_pick)
        # 'continue', 'try again', 'that isn't what I wanted': about the ACTIVE task, not a fresh request
        said_last = next((m.get("content") or "" for m in reversed(self.history) if m.get("role") == "assistant"), None)
        relation = tasks.relation(user_text, active, understood["relates"],
                                  " ".join(said_last.split()) if said_last is not None else None)
        task_text = user_text
        if relation != "new":
            task_text = tasks.full_text(active, user_text)
            if not understood["steps"]:
                understood["steps"] = list((active.get("missing") if relation == "continue" else None)
                                           or active.get("steps") or [])
            for name in active.get("tools", []):         # the same tools as when the task was given
                sk = self.registry.get(name)
                if sk is not None and sk not in skills:
                    skills.append(sk)
            activity.info("turn: this message %ss the active task “%s”", relation, active["asked"][:80])
        from jarvis import lessons as learned
        taught = learned.relevant(self.memory, user_text) if relation == "new" else []
        for row in taught:                               # what did it right last time is offered again
            for name in row.get("tools", []):
                sk = self.registry.get(name)
                if sk is not None and sk not in skills and not getattr(sk, "trigger_only", False):
                    skills.append(sk)
        if taught:
            activity.info("turn: %d lesson(s) from earlier corrections apply", len(taught))
        if shared is not None:
            shared.task_text = task_text                 # builders and sub-jobs get the user's own words
        from jarvis import dictionary as words
        their_words = words.used_in(self.memory, user_text)   # 'the dashboard' = Blogger's stats page...
        # two clearly different readings, and the wrong one would cost real work: ONE short question first
        clarified = self._clarify(user_text, understood, relation, bool(taught or their_words))
        if clarified:
            task_text = f"{task_text}\n(They were asked “{clarified['question']}” and {clarified['how']}: {clarified['answer']})"
            if shared is not None:
                shared.task_text = task_text
        new_rule = standing.capture(self.memory, user_text, understood["rule"])
        if not new_rule:                                 # 'make it a rule': the rule Tony offered after repeated corrections
            agreed = learned.accept_proposal(self.memory, user_text)
            if agreed:
                new_rule = standing.add(self.memory, agreed)
        if new_rule:
            activity.info("turn: saved a standing rule: %s", new_rule)
        tools = [s.schema() for s in skills]
        known = {s.name for s in skills}
        self.on_event("context", {"facts": facts, "skills": sorted(known)})

        extra = ""
        if self.context_provider:
            try:
                extra = self.context_provider() or ""
            except Exception:
                log.exception("context provider failed")
        system = SYSTEM_PROMPT.format(name=getattr(self, "name", "Jarvis"), now=now_string(),
                                      address=address_line(getattr(self, "address_as", "")),
                                      memory_block=memory_block(facts, self.summary) + self._learned(user_text),
                                      schedule_block=extra)
        system += topic_rules(known, user_text)
        system += _chrome_line(skills)
        system += standing.block(self.memory)            # their standing rules: in view on EVERY request
        if relation != "new":
            system += tasks.block(active, relation)
        system += learned.block(taught)                  # their earlier corrections of requests like this one
        system += words.block(their_words)               # what THEY mean by the phrases in this request
        if clarified:
            system += (f"\n\nBefore starting you asked them: “{clarified['question']}” They {clarified['how']}: "
                       f"“{clarified['answer']}”. Do the request with exactly that meaning."
                       + ("" if clarified["answered"] else " Start your reply by saying which meaning you assumed."))
        if understood["steps"] or understood["dont"]:    # the instruction as a checklist, in the user's own words
            from .picker import brief
            system += brief(understood["steps"], understood["dont"])
        if new_rule:
            system += (f"\n\nThey just gave you a standing rule; it is saved: “{new_rule}”. Say in one short sentence "
                       "that you'll follow it from now on, and follow it in this reply too.")
        history = self._history_tail(lean["history_char_budget"]) if "history_char_budget" in lean else self.history
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, *history, {"role": "user", "content": user_text}]
        seen_calls: dict[str, str] = {}
        used: list[str] = []
        pointed: list[str] = []      # tools a tool result says to call next ("if they say yes, call install_app")
        answer: str | None = None
        t_prep = time.monotonic() - t_start

        role = "chat"   # hard requests get the strongest models (reasoning chain); small talk stays fast and cheap
        if getattr(self, "smart_routing", True) and not local_only and getattr(self.router, "chains", {}).get("reasoning"):
            from .difficulty import assess
            hard, why = assess(user_text)
            if hard:
                role = "reasoning"
                activity.info("turn: hard request (%s): using the reasoning models", why)
        self.last_role = role

        step, limit = 0, self.max_steps
        corrected = nudged = False
        hunted = False                                   # looked once for the tools a part-refusal said were missing
        checks_left = 2 if len(understood["steps"]) >= 3 else 1   # long instructions may need a second send-back
        verdict: dict | None = None
        sent_back: dict | None = None                    # his own check caught a mistake in this turn
        done_log: list[tuple[str, str, str]] = []        # every tool call of this request and what it returned
        ok_used: set[str] = set()
        reports: list[str] = []
        gate = None
        recent_users = [m.get("content") or "" for m in self.history[-6:] if m.get("role") == "user"]
        schedule_turn = bool(SCHEDULE_ASK.search(user_text) or any(SCHEDULE_ASK.search(t) for t in recent_users))
        grounding_left = 2
        stop = getattr(self, "stop_flag", None)
        if stop is not None:
            stop.clear()
        # a long job (40 drafts to fix, 10 posts to share): when the steps run out while he's still working and
        # getting somewhere, he carries on in another round instead of stopping halfway and handing it back
        rounds_left = 0 if (local_only or quick) else max(0, int(getattr(self, "long_job_rounds", 0) or 0))
        rounds_done = 0
        round_ok = 0                                     # tool calls that worked in this round
        msg = None
        while step < limit:
            if stop is not None and stop.is_set():       # the user said stop: no further step
                activity.info("turn: stopped by the user after %d step(s)", step)
                answer = "Stopped, as you asked." + (f" I had done: {', '.join(dict.fromkeys(used))}." if used else "")
                break
            if any(u.startswith("browse") or u.startswith("browser_") for u in used):
                limit = max(limit, int(getattr(self, "browse_max_steps", 15)))   # browsing takes many small steps
            gate = StreamGate(stream) if stream else None
            t0 = time.monotonic()
            msg = self.router.chat(role, messages, tools=tools, stream_cb=gate)
            t_llm += time.monotonic() - t0
            llm_calls += 1
            self.on_event("llm", {"provider": msg.provider, "model": msg.model, "step": step})

            calls = msg.tool_calls or parse_text_tool_calls(msg.content, known)
            if not calls:
                answer = msg.content.strip()
                if schedule_turn and grounding_left:
                    evidence = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "tool")
                    bad = ungrounded_shifts(answer, evidence)
                    if bad:
                        grounding_left -= 1
                        if grounding_left == 1:     # first time: make it go and read the page
                            activity.info("turn: shift answer not backed by any tool result (%s); re-reading", bad[:3])
                            for name in BROWSER_TOOLS:
                                sk = self.registry.get(name)
                                if sk is not None and name not in known:
                                    tools.append(sk.schema())
                                    known.add(name)
                            messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                                "(System note, not from the user: these lines of your reply aren't in anything a tool "
                                "returned for THIS request: " + " | ".join(bad[:6]) + ". Never answer the user's shifts "
                                "from memory, earlier answers or guesses. Read the page now: browser_tabs, "
                                "browser_switch_tab to their work page, then browser_read and browser_look. List only "
                                "the shifts the page shows, exactly as written. If it shows none, or a pop-up or sign-in "
                                "blocks it, say exactly that.)")}]
                            if gate and gate.emitted:
                                stream("\n\n(Hold on, I haven't confirmed that on the page. Checking it properly…)\n\n")
                            answer = None
                            step += 1
                            continue
                        answer += ("\n\n⚠️ I couldn't find these on the page itself, so don't rely on them: "
                                   + "; ".join(bad[:6]))
                if not corrected and asks_for_credentials(answer):
                    # the model wants the user's cookie/password for a website: never acceptable, and never needed
                    # (Tony reads signed-in pages through his Edge window). Make it redo the task the right way.
                    corrected = True
                    activity.info("turn: reply asked for a cookie/password; redoing it with the browser")
                    for name in BROWSER_TOOLS:
                        sk = self.registry.get(name)
                        if sk is not None and name not in known:
                            tools.append(sk.schema())
                            known.add(name)
                    messages += [{"role": "assistant", "content": answer},
                                 {"role": "user", "content": self._credential_note()}]
                    if gate and gate.emitted:
                        stream("\n\n(Correction, ignore that: I don't need any cookie or password. Trying properly…)\n\n")
                    answer = None
                    step += 1
                    continue
                false = [] if nudged else unbacked_claims(answer, ok_used)
                if false:
                    nudged = True
                    activity.info("turn: reply claimed %s without a tool that does it; sent back", false)
                    for name in sorted({n for pat, ts in CLAIMS for n in ts if any(re.search(pat, c, re.I) for c in false)}):
                        sk = self.registry.get(name)
                        if sk is not None and name not in known:
                            tools.append(sk.schema())
                            known.add(name)
                    self_change = any(re.search(SELF_CHANGE, c, re.I) for c in false)
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: your reply says " + "; ".join(f"“{c}”" for c in false[:4])
                        + ", but no tool that does that succeeded in this reply, so it isn't true. Don't claim it. "
                        "Either do it now with the right tool (they're offered), or tell the user plainly what you did "
                        "and did NOT do. Never describe files, syncs or posts you haven't checked with a tool."
                        + (" You can't change your own steps or code by saying so, and cleaning up a result (deleting "
                           "drafts or files) doesn't change what made it. Don't explain a cause no tool showed you: "
                           "say what you actually did, that the cause isn't known yet, and what would find it "
                           "(fix_problems, or a problem report for the developer)." if self_change else "") + ")")}]
                    if gate and gate.emitted:
                        stream("\n\n(Correction: let me check that properly…)\n\n")
                    answer = None
                    step += 1
                    continue
                if (not nudged and "watch_page" not in ok_used and self.registry.get("watch_page")
                        and WATCH_ASK.search(user_text)):
                    # 'keep an eye on X and tell me when Y': looking once (or promising to) isn't watching
                    nudged = True
                    if "watch_page" not in known:
                        tools.append(self.registry.get("watch_page").schema())
                        known.add("watch_page")
                    activity.info("turn: user asked to be told when something happens; making it start a watch")
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: they asked you to KEEP watching and tell them when something "
                        "happens. Looking once isn't that, and saying you'll keep an eye on it saves nothing. Call "
                        "watch_page now (page = what they named, until = what they're waiting for, in their words), "
                        "then tell them what it returned. Never ask them how to proceed.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…setting that up properly.\n\n")
                    answer = None
                    step += 1
                    continue
                browsing = any(u in BROWSER_TOOLS or u.startswith("browser_") for u in used)
                if not nudged and (browsing or schedule_turn or used) and hands_back(answer):
                    nudged = True
                    activity.info("turn: reply handed the page back to the user; retrying with the browser")
                    for name in BROWSER_TOOLS + ("click_on_screen", "keyboard_input", "send_screenshot"):
                        sk = self.registry.get(name)
                        if sk is not None and name not in known:
                            tools.append(sk.schema())
                            known.add(name)
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: don't ask the user to click, open or read anything for you: "
                        "you can click in ANY window with click_on_screen (and type with keyboard_input), and work on "
                        "web pages in your own browser with browse_web + browser_click. The "
                        "browser now reconnects by itself, and reopens Tony's Edge window (same sign-ins, last page) "
                        "if it was closed. Try again now: browser_tabs, then browser_switch_tab to their page (or "
                        "browse_web to its address), then browser_read / browser_look. Only if it still fails: tell "
                        "them the exact error and the one fix, in plain words; don't ask them to read it to you.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…let me try the page again myself.\n\n")
                    answer = None
                    step += 1
                    continue
                if not nudged and asks_which_first(answer):
                    # the problems are listed and the user is asked to pick: they want them DONE, every one
                    nudged = True
                    extra = [sk for sk in self.registry.select(f"{user_text}\n{answer}", 12 if lean else 18)
                             if sk.name not in known]
                    fixer = self.registry.get("fix_problems")
                    if fixer is not None and "fix_problems" not in known:
                        extra.insert(0, fixer)
                    for sk in extra:
                        tools.append(sk.schema())
                        known.add(sk.name)
                    activity.info("turn: reply asked the user which problem to do first; making it do them all")
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: don't make the user choose which one to do first. Do EVERY "
                        "item you listed that a tool can do, now, one after the other (fix_problems action='fix' "
                        "repairs your own problems; the other tools are offered; risky ones ask for approval "
                        "themselves). Then report each item in one line: done, failed (the exact error), or needs "
                        "the user (exactly what, and why no tool can). Never ask which first.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…I'll do them all now instead.\n\n")
                    answer = None
                    step += 1
                    limit = max(limit, step + 6)              # several items: room to do each
                    continue
                if not nudged and asks_for_code(answer):
                    nudged = True
                    for name in ("build_app", "build_project", "my_projects"):
                        sk = self.registry.get(name)
                        if sk is not None and name not in known:
                            tools.append(sk.schema())
                            known.add(name)
                    activity.info("turn: reply asked the user for code or a better spec; writing code is Tony's job")
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: don't ask the user for code, a code snippet or a clearer "
                        "specification: writing the code is YOUR job. build_app and build_project write, check and "
                        "repair the code themselves, asking several AI models in turn, and when no model can write it "
                        "they try again by themselves later. If a build failed: say in plain words what failed (the "
                        "exact error) and what you're doing about it; if it isn't already being retried, start it "
                        "again now with the same name (description left empty carries on). Don't invent a cause the "
                        "error doesn't show.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…that's my job, not yours. Sorting it out.\n\n")
                    answer = None
                    step += 1
                    continue
                if used and not hunted and lacks_tool(answer):
                    # part of the request done, the rest refused for want of a tool: it just wasn't offered. Offer many
                    # more (picked by the request AND what the reply says is missing) and finish it, once.
                    hunted = True
                    extra = [sk for sk in self.registry.select(f"{user_text}\n{answer}", 12 if lean else 18)
                             if sk.name not in known]
                    for sk in extra:
                        tools.append(sk.schema())
                        known.add(sk.name)
                    activity.info("turn: reply did part and said a tool was missing; retrying with %d more tools",
                                  len(extra))
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        "(System note, not from the user: you did part of the request, then said you have no tool for "
                        "the rest. More tools are offered now" + (f" ({', '.join(sk.name for sk in extra)})" if extra
                                                                   else "") + ". Do the REST of what they asked NOW "
                        "with them, using what the earlier tools returned (don't redo finished steps), then say in "
                        "plain words what is done. Only if none of the offered tools can do it: say exactly which "
                        "ability is missing and offer to add it with create_skill. Never send the user off to do it.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…finishing the rest now.\n\n")
                    answer = None
                    step += 1
                    limit = max(limit, step + 3)             # room to finish, however many steps the first part took
                    continue
                if not nudged and (promises_retry(answer) or not used and not new_rule and (
                        not answer.strip() or says_cant(answer) or promises_without_doing(answer)
                        or promises_future(answer) or claims_done(answer))):
                    # "I can't do that" / "I'll do that" with no tool called: usually the right tool just wasn't among
                    # the few offered. Offer many more and make it act, once.
                    nudged = True
                    extra = [sk for sk in self.registry.select(user_text, 12 if lean else 18) if sk.name not in known]
                    for name in reversed(refused_tools(f"{user_text}\n{answer}")):   # the ability it denied, first
                        sk = self.registry.get(name)
                        if sk is not None and name not in known:
                            extra = [sk] + [e for e in extra if e.name != name]
                    if self.registry.get("remember") and "remember" not in known and promises_future(answer):
                        extra.insert(0, self.registry.get("remember"))
                    for sk in extra:
                        tools.append(sk.schema())
                        known.add(sk.name)
                    activity.info("turn: reply refused or only promised (no tool used); retrying with %d more tools",
                                  len(extra))
                    messages += [{"role": "assistant", "content": answer},
                                 {"role": "user", "content": nudge_note(answer, [sk.name for sk in extra])}]
                    if gate and gate.emitted:
                        stream("\n\n…one moment, doing it properly.\n\n")
                    answer = None
                    step += 1
                    continue
                offered = None if (nudged or used) else offers_tool_instead(answer, known)
                if offered:
                    nudged = True
                    activity.info("turn: reply offered %s instead of calling it; making it act", offered)
                    messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                        f"(System note, not from the user: you named the {offered} tool and offered to use it instead "
                        "of using it. The user has already asked; don't make them ask again. Call it NOW with what "
                        "they told you (or what they agreed earlier), then say in one sentence what it returned. Only "
                        "if a detail is truly missing and there's no sensible default, ask for that one detail.)")}]
                    if gate and gate.emitted:
                        stream("\n\n…doing it now.\n\n")
                    answer = None
                    step += 1
                    continue
                if not nudged and not used and not local_only and getattr(self, "fresh_facts", True):
                    from .quick import fresh
                    if fresh(user_text):
                        # a current fact answered from the model's memory (months old): look it up first, like
                        # Jarvis's "grounded" requests, then answer only from what the tool returned
                        nudged = True
                        for name in ("web_search", "fetch_page"):
                            sk = self.registry.get(name)
                            if sk is not None and name not in known:
                                tools.append(sk.schema())
                                known.add(name)
                        activity.info("turn: a current fact answered without looking it up; sent back to look it up")
                        messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                            "(System note, not from the user: this asks about something that changes over time, and "
                            "you answered without a tool. Your memory of it is months old. Look it up NOW: the user's "
                            "own tool for it if one is offered (their blog, email, calendar, weather...), otherwise "
                            "web_search. Then answer only from what it returns (with the Sources list for a web "
                            "search). If nothing comes back, say you couldn't check it rather than guessing.)")}]
                        if gate and gate.emitted:
                            stream("\n\n…let me check the latest on that.\n\n")
                        answer = None
                        step += 1
                        continue
                if (checks_left > 0 and getattr(self, "obey_check", False) and not local_only and not quick
                        and (understood["steps"] or used)):
                    # an independent look: is this what they told Tony to do? Sent back ONCE if a part is missing or
                    # he did something else. A failing checker answers 'done', so it can never block a reply.
                    checks_left -= 1
                    from .picker import check as obey
                    t0 = time.monotonic()
                    v = verdict = obey(self.router, task_text, understood["steps"], done_log, answer,
                                       rules=standing.lines(self.memory))
                    t_llm += time.monotonic() - t0
                    activity.info("turn: instruction check: %s%s%s", v["verdict"],
                                  f", missing {v['missing']}" if v["missing"] else "",
                                  f", not asked for {v['extra']}" if v["extra"] else "")
                    if v["verdict"] in ("missing", "different"):
                        sent_back = {"missing": list(v["missing"]), "at": len(done_log)}
                        want = " ".join(v["missing"]) or user_text
                        more = [sk for sk in self.registry.select(want, 8) if sk.name not in known]
                        for sk in more:
                            tools.append(sk.schema())
                            known.add(sk.name)
                        messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                            "(System note, not from the user: a check of your work against the user's message found it "
                            "is NOT what they told you to do. They said: “" + task_text[:800] + "”. "
                            + ("Not done yet: " + "; ".join(v["missing"]) + ". " if v["missing"] else
                               "You did something else than what they asked. ")
                            + ("Not asked for: " + "; ".join(v["extra"]) + ". " if v["extra"] else "")
                            + "Do exactly the missing part NOW with the tools"
                            + (f" (more are offered: {', '.join(sk.name for sk in more)})" if more else "")
                            + ". Don't repeat anything that already succeeded, and do nothing they didn't ask. If a "
                            "part truly can't be done, say which part and quote the tool's exact error. If a tool "
                            "result above already shows it done, say what that result was.)")}]
                        if gate and gate.emitted:
                            stream("\n\n…that wasn't everything you asked for. Doing the rest now.\n\n")
                        if checks_left == 0:             # no later check: don't carry 'missing' into the next message
                            verdict = {"verdict": "sent back", "missing": []}
                        answer = None
                        step += 1
                        limit = max(limit, step + 3)
                        continue
                if gate and not gate.emitted and answer:
                    stream(answer)
                break
            if not msg.tool_calls:  # recovered from text: normalise into a structured call
                msg = AssistantMessage(content="", tool_calls=calls, provider=msg.provider, model=msg.model)
            messages.append(msg.to_dict())
            for call in calls:
                used.append(call.name)
                t0 = time.monotonic()
                result = self._execute(call.name, call.arguments, seen_calls)
                if not str(result).startswith("ERROR"):
                    ok_used.add(call.name)
                    if call.name == "create_skill":              # the skill he just wrote: usable in this turn
                        made = self.registry.get(str((parse_arguments(call.arguments)[0] or {}).get("name", "")))
                        if made is not None and made.name not in known:
                            tools.append(made.schema())
                            known.add(made.name)
                elif "call fix_problems" in str(result) and "fix_problems" not in known:
                    tools.append(self.registry.get("fix_problems").schema())     # so he can repair it right now
                    known.add("fix_problems")
                if "read_more" not in known and spill.NOTE.search(str(result)) and self.registry.get("read_more"):
                    tools.append(self.registry.get("read_more").schema())        # a long result: he can read on
                    known.add("read_more")
                result, reps = take_reports(result)
                if reps:
                    reports += [r for r in reps if r not in reports]
                    result += ("\n(The user gets this summary word for word at the top of your reply: don't repeat "
                               "it. Add at most one short line of your own, or nothing.)")
                t_tools += time.monotonic() - t0
                done_log.append((call.name, str(call.arguments), " ".join(str(result).split())))
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
                pointed += [n for n in re.findall(r"\bcall ([a-z]+_[a-z_]+)\b", str(result))
                            if n in self.registry.skills and n != call.name]
                if not str(result).startswith("ERROR"):
                    round_ok += 1
            step += 1
            if step >= limit and rounds_left > 0 and not (stop is not None and stop.is_set()):
                last_ok = any(not str(m.get("content") or "").startswith("ERROR")
                              for m in messages[-len(calls):] if m.get("role") == "tool")
                if round_ok >= 2 and last_ok and self._cloud_left(role, msg):   # getting somewhere: another round
                    rounds_left -= 1
                    rounds_done += 1
                    more = self.max_steps
                    if any(u.startswith("browse") or u.startswith("browser_") for u in used):
                        more = max(more, int(getattr(self, "browse_max_steps", 15)))
                    limit += more
                    activity.info("turn: long job: round %d (%d steps so far)", rounds_done + 1, step)
                    try:
                        from jarvis import channels as _ch
                        _ch.tell(f"⏳ Still on it ({len(used)} steps done so far); carrying on with the rest.")
                    except Exception:
                        pass
                    messages.append({"role": "user", "content": (
                        "(System note, not from the user: you've used this round's steps but the job isn't finished. "
                        f"You have {more} more steps. Carry on with what's LEFT: don't redo anything that already "
                        "succeeded, and do nothing the user didn't ask. When everything is done, answer with a short "
                        "summary of what you did. If you're stuck or blocked, stop and say plainly what's in the way.)")})
                else:
                    activity.info("turn: steps ran out and the last round made no headway: not carrying on")
                    rounds_left = 0
                round_ok = 0

        if answer is None:  # out of steps: force a final answer without tools
            messages.append({"role": "user", "content": (
                "Stop using tools. Answer now with what you have. If a tool kept returning an ERROR, tell me plainly "
                "what you were trying to do and quote the error, instead of saying you lack the tool.")})
            gate = StreamGate(stream) if stream else None
            t0 = time.monotonic()
            msg = self.router.chat(role, messages, stream_cb=gate)
            t_llm += time.monotonic() - t0
            llm_calls += 1
            answer = msg.content.strip()
            if gate and not gate.emitted and answer:
                stream(answer)

        if not (answer or "").strip() and not reports:
            answer = self._empty_fallback(messages)
        if not reports:
            answer = self._local_fallback_note(answer or "", msg, ok_used, stream, gate)
        if self.went_ahead:                              # the user must know what was done without their yes
            note = ("⏰ You didn't answer, so I went ahead (as you allowed) with: " + "; ".join(self.went_ahead)
                    + ". Say “always wait for me” if you'd rather I didn't.")
            answer = note + "\n\n" + (answer or "")
            if stream:
                stream("\n\n" + note)
        if reports:   # what a tool says must reach the user word for word ("published and shared on ...")
            head = "\n\n".join(reports)
            own = keep_own_words(answer or "")
            if stream and gate is not None and getattr(gate, "emitted", False):
                stream("\n\n" + head)
            answer = head + (f"\n\n{own}" if own else "")
        activity.info("turn: model %s, %d call(s), tools used %s, offered %s", getattr(self.router, "last_used", {}).get(role, "?"),
                      llm_calls, used or "none", sorted(known))
        self.timings.append({"total": round(time.monotonic() - t_start, 1), "prep": round(t_prep, 1), "llm": round(t_llm, 1),
                             "llm_calls": llm_calls, "tools": round(t_tools, 1), "tool_names": list(used),
                             "model": getattr(self.router, "last_used", {}).get(role, ""), "role": role,
                             "at": time.strftime("%H:%M"),
                             "waited": round(getattr(self.router, "waited_total", 0.0) - wait0, 1),
                             "failovers": getattr(self.router, "failovers", 0) - fail0,
                             "prompt_tokens": len(system) // 4 + sum(len(str(m.get("content") or "")) for m in messages[1:]) // 4,
                             "tools_offered": len(known), "quick": quick})
        try:
            from jarvis.speed import save_timing
            save_timing(self.memory, self.timings[-1])
        except Exception:
            log.debug("couldn't save the timing", exc_info=True)
        notes: list[str] = []
        fine = (verdict or {}).get("verdict") not in ("missing", "different")
        if clarified and clarified["answered"] and ok_used and fine:    # their answer is kept: not asked twice
            kept = learned.add(self.memory, user_text, f"By this I mean: {clarified['answer']}",
                               [u for u in used if u in ok_used])
            if kept:
                notes.append(f"(Noted: next time you ask this, I'll take it to mean “{clarified['answer']}” without asking. "
                             f"Say “forget lesson {kept['id']}” if that's wrong.)")
        if relation == "correct" and ok_used and answer and fine:
            # they corrected Tony and the second attempt did something: keep it, so it isn't needed twice
            lesson = learned.add(self.memory, active["asked"], user_text, [u for u in used if u in ok_used])
            if lesson:
                activity.info("turn: saved a lesson from this correction (#%s, needed %s time(s))", lesson["id"],
                              lesson.get("count", 1))
                notes.append(learned.noted(lesson))
                offer = learned.propose_rule(self.memory, lesson)      # the same correction again and again
                if offer:
                    notes.append(offer)
        try:
            if track and getattr(self, "learn_from_mistakes", True):
                if sent_back is not None:                # his own check caught it, and the second go did more
                    after = [n for n, _, r in done_log[sent_back["at"]:] if not str(r).startswith("ERROR")]
                    if after:
                        row = learned.from_own_check(self.memory, task_text if relation != "new" else user_text,
                                                     sent_back["missing"], after)
                        if row:
                            activity.info("turn: saved a lesson from my own caught mistake (#%s)", row["id"])
                if fine and any(str(r).startswith("ERROR") for _, _, r in done_log):
                    row = learned.from_failed_attempt(self.memory, user_text, done_log)   # failed, then what worked
                    if row:
                        activity.info("turn: saved what worked after a failed attempt (#%s)", row["id"])
            # the user explained one of their own phrases ('when I say X I mean Y', or inside a correction)
            entry = words.learn(self.memory, user_text, correcting=relation == "correct",
                                suggested=understood.get("meaning"))
            if entry:
                activity.info("turn: learned the user's word “%s”", entry[0])
                notes = [n for n in notes if not n.startswith("(Noted for next time")]   # one note says it all
                notes.insert(0, words.noted(entry))
        except Exception:
            log.debug("couldn't save a lesson", exc_info=True)
        if notes and answer is not None:
            answer = answer.rstrip() + "\n\n" + "\n".join(notes)
            if stream:
                stream("\n\n" + "\n".join(notes))
        if track and tasks.should_track(new_rule, understood["steps"], relation, used, user_text):
            tasks.save(self.memory, tasks.record(active, relation, user_text, understood["steps"], understood["dont"],
                                                 verdict, used, reply=answer or ""))
        try:
            from jarvis.diagnostics import record_turn
            record_turn(self.memory, user_text, answer or "", self.timings[-1].get("model", ""), list(used),
                        self.timings[-1].get("total", 0.0))
        except Exception:
            log.debug("couldn't record the turn", exc_info=True)
        self.on_event("timing", {"total": time.monotonic() - t_start, "prep": t_prep, "llm": t_llm,
                                 "llm_calls": llm_calls, "tools": t_tools, "tool_names": used,
                                 "model": getattr(self.router, "last_used", {}).get(role, ""), "role": role})
        # what was used, plus a tool a result pointed to next: the user's bare "yes" next turn finds it offered
        self.recent_skills = list(dict.fromkeys(used))[-4:] + [n for n in dict.fromkeys(pointed) if n not in used][:2]
        self.memory.add_message(self.session_id, "assistant", answer)
        self.history += [{"role": "user", "content": user_text}, {"role": "assistant", "content": answer}]
        self._compact_history()
        if lean.get("learn", self.learn):
            self._background(self._learn, user_text, answer)
        return answer

    @staticmethod
    def _empty_fallback(messages: list) -> str:
        """The model said nothing at all: pass on what the last tool returned, or say plainly that nothing came."""
        last = next((m.get("content") or "" for m in reversed(messages) if m.get("role") == "tool"), "")
        last = re.sub(r"\n\(The user gets this summary.*", "", last, flags=re.S).strip()
        if last and not last.startswith("ERROR"):
            return "Here's what I got:\n" + last[:1500]
        if last:
            return "That didn't work: " + last[len("ERROR: "):][:600]
        return "Sorry, I didn't manage to answer that. Could you say it again, maybe a bit differently?"

    def _credential_note(self) -> str:
        sk = self.registry.get("browse_web")
        mode = str(((getattr(getattr(sk, "ctx", None), "config", None) or {}).get("browser") or {}).get("mode", "private"))
        how = ("call browser_tabs, then browser_switch_tab to the user's page in Tony's Edge window, then browser_read and "
               "browser_look to read it" if mode == "edge" else
               "call open_edge_window (it opens Tony's Edge window), then tell the user to sign in to the site in that "
               "window once and say 'done'; after that you read it with browser_tabs / browser_switch_tab")
        return ("(System note, not from the user: your reply asked the user for a cookie, session ID, password or login. "
                "Never do that: it's unsafe and you can't use them anyway. To read a page they're signed in to, " + how
                + ". Do that now. If it fails, tell them the one step they need to take, in plain words.)")

    def _intercept_secret(self, user_text: str) -> str | None:
        """If the message contains an API key of a known shape, save it to the private keys file and start using it,
        without the key ever entering the conversation memory, the logs or a request to an AI provider."""
        import re as _re

        from jarvis.config import find_secret, set_env_value
        from jarvis.integrations.google_auth import looks_like_redirect
        if looks_like_redirect(user_text):   # the address Google ended on (one-time sign-in code): finish it here
            from jarvis.skills.google_connect import finish_from_chat
            cfg = getattr(next(iter(self.registry.skills.values()), None), "ctx", None)
            reply = finish_from_chat(getattr(cfg, "config", None) or {}, user_text)
            if reply is not None:
                self.memory.add_message(self.session_id, "user", "(sent the Google sign-in address; code not stored)")
                self.memory.add_message(self.session_id, "assistant", reply)
                self.history += [{"role": "user", "content": "(sent the Google sign-in address)"},
                                 {"role": "assistant", "content": reply}]
                activity.info("finished a Google sign-in from chat (code not logged)")
                return reply
        if _re.search(r"\bEAA[A-Za-z0-9]{40,}", user_text or ""):   # a Facebook token: never into memory or a model
            self.memory.add_message(self.session_id, "user", "(pasted a Facebook token; not stored)")
            activity.info("blocked a pasted Facebook token (value not logged)")
            return ("I didn't keep that: a Facebook token must not go through chat, and the one you copy from Facebook "
                    "expires within hours. Link Facebook with this instead (it turns it into a permanent Page token and "
                    "saves it safely):  .venv\\Scripts\\python.exe -m jarvis facebook-setup   (it asks for the App ID, the "
                    "App Secret and that token). Then run  jarvis doctor  to check.")
        found = find_secret(user_text)
        if not found:
            return self._email_address_reply(user_text)
        name, value = found
        try:
            path = set_env_value(name, value)
        except Exception as e:
            return f"That looks like a key for {name}, but I couldn't save it: {e}"
        activity.info("saved a pasted secret as %s (value not logged)", name)
        note = "I haven't kept your message in my memory or sent it to any AI model."
        self.memory.add_message(self.session_id, "user", f"(pasted a key for {name}; value not stored)")
        if name == "JARVIS_EMAIL_PASSWORD":
            return self._email_ready(user_text, f"Saved your Gmail app password in {path}. {note}")
        try:   # start using it now: rebuild the model chains with the new key
            app = getattr(next(iter(self.registry.skills.values())).ctx, "app", None)
            if app is not None and not name.startswith(("TELEGRAM", "HF_")):
                from jarvis.llm.router import build_router
                fresh = build_router(app.cfg, offline=getattr(self.router, "mode", "online") == "offline")
                self.router.chains, self.router._modes = fresh.chains, fresh._modes
                return (f"Saved your {name} in {path} and I'm using it from now on. {note} "
                        "Run  jarvis doctor  if you want to check it works.")
        except Exception:
            log.exception("couldn't reload models after saving a key")
        return f"Saved your {name} in {path}. {note} Restart me to start using it."

    _EMAIL = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})(?![\w-])")

    def _skill_config(self) -> dict:
        ctx = getattr(next(iter(self.registry.skills.values()), None), "ctx", None)
        cfg = getattr(ctx, "config", None)
        return cfg if isinstance(cfg, dict) else {}

    def _email_ready(self, user_text: str, said: str) -> str:
        """After the app password is saved: take the Gmail address from the same message (or ask for it next), then
        check that Gmail lets me in, so a wrong password shows up now rather than the next time email is wanted."""
        import json as _json

        from jarvis.config import set_user_setting
        cfg = self._skill_config()
        email_cfg = cfg.setdefault("email", {}) if cfg else {}
        m = self._EMAIL.search(user_text or "")
        if m:
            email_cfg["address"] = m.group(1)
            try:
                set_user_setting("email.address", _json.dumps(m.group(1)))
            except Exception as e:
                return f"{said} I couldn't save the address {m.group(1)}: {e}"
            said += f" Your email address is set to {m.group(1)}."
        if not email_cfg.get("address"):
            self._awaiting_email_address = time.time()
            return said + " Now send me the Gmail address it belongs to (just the address) and email will work."
        self._awaiting_email_address = 0
        skill = self.registry.get("check_email")
        if skill is None or not hasattr(skill, "imap"):
            return said
        try:
            conn = skill.imap()
            try:
                conn.logout()
            except Exception:
                pass
        except Exception as e:
            reason = str(e)
            for secret in filter(None, (os.environ.get(email_cfg.get("password_env", "JARVIS_EMAIL_PASSWORD")),)):
                reason = reason.replace(secret, "[hidden]")
            return (f"{said} But Gmail didn't let me in ({reason[:200]}). Check the address is right, and that the app "
                    "password was made for that same Google account at myaccount.google.com/apppasswords (it needs "
                    "2-Step Verification switched on), then paste a new one.")
        return said + " I've checked: I can open your inbox now."

    def _email_address_reply(self, user_text: str) -> str | None:
        """The Gmail address sent right after I asked for it (once the app password was saved)."""
        asked = getattr(self, "_awaiting_email_address", 0)
        if not asked or time.time() - asked > 1800:
            return None
        m = self._EMAIL.search(user_text or "")
        if not m or len((user_text or "").split()) > 12:
            return None
        self.memory.add_message(self.session_id, "user", user_text)
        reply = self._email_ready(user_text, "Thanks.")
        self.memory.add_message(self.session_id, "assistant", reply)
        self.history += [{"role": "user", "content": user_text}, {"role": "assistant", "content": reply}]
        return reply

    def _direct_answer(self, user_text: str) -> str | None:
        """Skills with a `direct` pattern (no arguments, not risky) answer matching requests themselves, so a small
        model can't skip the tool or answer from an earlier failed attempt in the conversation."""
        import re
        for s in getattr(self.registry, "skills", {}).values():
            pat = getattr(s, "direct", "")
            if not pat or s.is_risky({}) or not re.search(pat, user_text, re.I):
                continue
            try:
                out = re.sub(r"\n*\(Relay this[^)]*\)\s*$", "", s.run())   # notes meant for the model, not the user
                out = take_reports(out)[0]                                  # a word-for-word report: just its words
            except Exception as e:
                out = f"I tried to check that but hit a problem: {e}"
            activity.info("turn: answered directly by %s", s.name)
            self.on_event("timing", {"total": 0.0, "prep": 0.0, "llm": 0.0, "llm_calls": 0, "tools": 0.0,
                                     "tool_names": [s.name], "model": "(direct)"})
            return out
        return None

    def _history_tail(self, budget: int) -> list[dict[str, Any]]:
        """The most recent messages that fit in `budget` characters, starting at a user turn."""
        out: list[dict[str, Any]] = []
        used = 0
        for m in reversed(self.history):
            size = len(m.get("content") or "")
            if used + size > budget:
                break
            out.insert(0, m)
            used += size
        while out and out[0].get("role") != "user":
            out.pop(0)
        return out

    # ------------------------------------------------------------------------
    CLARIFY_WAIT = 180            # seconds to wait for the answer to a clarifying question
    CLARIFY_GAP = 120             # never two clarifying questions within this many seconds

    def _clarify(self, user_text: str, understood: dict, relation: str, already_known: bool) -> dict | None:
        """Ask ONE short question when the request has two clearly different readings and the wrong one would cost
        real work. Not when a lesson or the user's own words already settle it, not for follow-ups, not twice in a
        row, not when there's nobody to ask. No answer in 3 minutes: the first (likeliest) reading, said openly."""
        from jarvis import channels
        u = understood.get("unclear") or {}
        if (not getattr(self, "ask_when_unsure", False) or not u or relation != "new" or already_known
                or not understood.get("steps") or channels.current() is None):
            return None
        try:
            last = float(self.memory.kv_get("clarify:last", "0") or 0)
        except (ValueError, AttributeError):
            last = 0.0
        if time.time() - last < self.CLARIFY_GAP:
            return None
        self.memory.kv_set("clarify:last", str(time.time()))
        activity.info("turn: the request could mean two things; asking: %s %s", u["question"], u["options"])
        got = channels.ask_timed(u["question"], u["options"], self.CLARIFY_WAIT)
        got = " ".join(str(got or "").split())[:200]
        if got:
            m = re.fullmatch(r"\W*(\d)\W*", got)                       # '1' / '2' typed instead of tapping
            if m and 1 <= int(m.group(1)) <= len(u["options"]):
                got = u["options"][int(m.group(1)) - 1]
            return {"question": u["question"], "answer": got, "answered": True, "how": "answered"}
        return {"question": u["question"], "answer": u["options"][0], "answered": False,
                "how": "didn't answer in 3 minutes, so take the likeliest meaning"}

    def _approve(self, name: str, args: dict, desc: str) -> bool:
        """Ask the user. With their 'go ahead when I don't answer' setting, an ordinary action that gets NO answer
        within the set time goes ahead (and the reply says so); anything on the never-list waits for a real yes."""
        from jarvis import autonomy, channels
        cfg = getattr(self, "cfg", None)
        if cfg is None or self.confirm is not channels.confirm:     # tests and other front ends: as before
            return bool(self.confirm(desc))
        s = autonomy.settings(cfg)
        ok, _ = autonomy.may_proceed(s, name, desc, args)
        if not ok:
            return bool(self.confirm(desc))
        mins = s["minutes"]
        ans = channels.confirm_timed(f"{desc}\n(No answer within {mins:g} min = I go ahead, as you set.)", mins * 60,
                                     ring=False)
        if ans is None:
            activity.info("tool %s: no answer in %g min; going ahead (autonomy setting)", name, mins)
            self.went_ahead.append(desc.splitlines()[0][:160])
            return True
        return bool(ans)

    went_ahead: list = []

    def _execute(self, name: str, raw_args: str, seen: dict[str, str]) -> str:
        result = self._execute_tool(name, raw_args, seen)
        if str(result).startswith("ERROR"):          # kept word for word for 'send me a problem report'
            try:
                from jarvis.diagnostics import record_error
                skill = self.registry.get(name)
                args, _ = parse_arguments(raw_args)
                record_error(self.memory, name, args, result, getattr(getattr(skill, "ctx", None), "user_text", ""))
            except Exception:
                log.debug("couldn't record the tool error", exc_info=True)
            if name != "fix_problems" and self.registry.get("fix_problems") is not None:
                from jarvis.repair import hint               # a kind he can repair himself: fix it, don't just report
                result = str(result) + hint(str(result))
        return result

    def _execute_tool(self, name: str, raw_args: str, seen: dict[str, str]) -> str:
        skill = self.registry.get(name)
        if skill is None:
            activity.info("tool %s: unknown tool (not offered or doesn't exist)", name)
            like = self._tools_like(name)
            return (f"ERROR: there is no tool called '{name}'." + (
                f" Real tools that may do it: {', '.join(like)}. Call one of those (with its own arguments)"
                if like else " Use one of the tools you were given") + ", or tell the user plainly you can't do it. "
                "Never call a tool name you made up.")
        args, err = parse_arguments(raw_args)
        if err:
            activity.info("tool %s: unreadable arguments: %s", name, err)
            return f"ERROR: {err}. Call {name} again with a valid JSON object."
        props = ((skill.parameters or {}).get("properties") or {}) if isinstance(skill.parameters, dict) else {}
        extra = [k for k in args if k not in props] if props or skill.parameters else []
        if extra:   # small models invent arguments ("precision", "units"...): drop them instead of crashing the tool
            activity.info("tool %s: ignored unknown argument(s) %s", name, extra)
            args = {k: v for k, v in args.items() if k in props}
        args = coerce_args(props, args)
        problems = self.registry.validate(name, args)
        if problems:
            activity.info("tool %s: invalid arguments: %s", name, "; ".join(problems)[:300])
            if extra:   # a wrong argument name, not a missing value: say which names it does take
                ask = f" It has no argument {', '.join(map(repr, extra))}; its arguments are: {', '.join(props) or 'none'}."
            elif any("required property" in p for p in problems):
                ask = (" If you don't know a required value (a place, a date, a name...), ask the user for it with "
                       "ask_user instead of guessing.")
            else:
                ask = ""
            return f"ERROR: invalid arguments for {name}: {'; '.join(problems)}. Fix them and call again.{ask}"

        if name == "ask_user" and asks_user_for_facts(str(args.get("question", ""))):
            activity.info("tool ask_user: blocked a question about facts a tool can check: %s", args.get("question"))
            return ("ERROR: don't ask the user for facts you can look up (counts, stats, statuses, dates). Check with "
                    "the right tool (e.g. blog_stats, blog_queue_status, calendar_events, list_tasks) and answer from "
                    "what it returns. If the user disputes a number, re-check with that tool and say what it shows.")

        key = f"{name}:{json.dumps(args, sort_keys=True)}"
        if key in seen:
            return "ERROR: you already made this exact call; its result is above. Use it or try something different."

        try:
            blocked = skill.precheck(args)
        except Exception as e:
            blocked = f"couldn't check this call first: {e}"
        if blocked:
            activity.info("tool %s: stopped before asking approval: %s", name, blocked[:300])
            seen[key] = f"ERROR: {blocked}"
            return f"ERROR: {blocked}"

        desc = skill.describe_call(args)
        if self.approval.needs(name, skill, args) and not self._approve(name, args, desc):
            self.on_event("denied", {"tool": name, "desc": desc})
            activity.info("tool %s: declined by the user (or the approval box wasn't answered)", name)
            seen[key] = "denied"
            return "The user declined this action. Do not retry it; ask what they want instead."

        from .leases import DESKTOP, DESKTOP_TOOLS
        if name in DESKTOP_TOOLS:                        # one task at a time on the screen, mouse and keyboard
            def waiting(who: str) -> None:
                if self.progress:
                    self.progress(f"waiting for the screen ({who or 'another task'} is using it)")
            if not DESKTOP.acquire(self, getattr(self, "task_label", "") or "our conversation", on_wait=waiting):
                return (f"ERROR: the screen, mouse and keyboard are still in use by {DESKTOP.busy_with() or 'another task'}"
                        " after 15 minutes of waiting. Tell the user; try again when it has finished.")

        self.on_event("tool_start", {"tool": name, "desc": desc})
        if self.progress:
            try:
                from .progress import describe
                self.progress(describe(name, args))
            except Exception:
                pass
        try:
            result = str(self._run_skill(skill, name, args))
            ok = True
        except SkillError as e:
            result, ok = f"ERROR: {e}", False
        except Exception as e:
            log.exception("skill %s crashed", name)
            result, ok = f"ERROR: {name} failed unexpectedly: {type(e).__name__}: {e}", False
            # a SELF-WRITTEN skill that crashes with a structural error (hallucinated API, bad import) would fail on
            # every call: move it aside so it stops, and say so, instead of returning the same error forever.
            cfile = getattr(skill, "_custom_file", "")
            at = ""
            if cfile:                                    # which line broke (read now, before the file is moved)
                from jarvis.skills.custom import where_it_failed
                at = where_it_failed(e, cfile)
                result += at
            called_wrong = bool(cfile and isinstance(e, TypeError) and not at and re.search(   # run() itself was
                r"\brun\(\) (got an unexpected keyword|missing \d+ required|takes \d+ positional)", str(e)))  # called wrong
            if cfile and not (isinstance(e, (AttributeError, ImportError, ModuleNotFoundError, NameError))
                              or called_wrong):
                result += (". This is one of my self-written skills: tell the user what went wrong and offer to fix "
                           "it (create_skill with the same name and replace=true)")
            if cfile and (isinstance(e, (AttributeError, ImportError, ModuleNotFoundError, NameError)) or called_wrong):
                try:
                    from jarvis.skills.custom import quarantine
                    where = quarantine(cfile, f"{type(e).__name__}: {e}")
                    self.registry.remove(name)
                    result = (f"ERROR: the self-written skill '{name}' is broken ({type(e).__name__}: {e}"
                              f"{at}) and would "
                              "fail every time, so I've disabled it" + (f" (moved to {where})" if where else "")
                              + ". Tell the user plainly that this tool of mine was faulty and I've removed it; do the "
                              "task with my built-in tools instead, or offer to write a correct replacement.")
                except Exception:
                    log.debug("couldn't quarantine %s", name, exc_info=True)
        if not ok:
            result = self._failed_again(key, result)
        try:                                       # e.g. Tony switched from Edge to Chrome by himself just now
            from jarvis.integrations.browser import take_notice
            note = take_notice()
        except Exception:
            note = ""
        if note:
            result += f"\n\nTELL THE USER: {note}"
        if len(result) > MAX_TOOL_RESULT:      # kept whole: the start and the end now, the rest through read_more
            result = spill.clip(result, MAX_TOOL_RESULT - 500, tail=1500)
        seen[key] = result
        activity.info("tool %s: %s", name, "ok" if ok else " ".join(result.split())[:400])
        self.on_event("tool_end", {"tool": name, "ok": ok, "preview": result[:200]})
        return result

    def _cloud_left(self, role: str, msg) -> bool:
        """An online model is still answering this turn (a long job's extra rounds would otherwise go to the small
        laptop model, or use up the last of the free allowance)."""
        if getattr(msg, "provider", "") == "ollama" or getattr(self.router, "mode", "online") == "offline":
            return False
        try:
            return not self.router.only_local_left(role)
        except Exception:
            return True

    def _local_fallback_note(self, answer: str, msg, ok_used: set, stream, gate) -> str:
        """Every online model was out, so the small laptop model answered (Tony wasn't switched to offline mode):
        say so and why, instead of letting it claim Tony 'can't run tools'. A refusal is replaced outright."""
        if getattr(msg, "provider", "") != "ollama" or getattr(self.router, "mode", "online") == "offline":
            return answer
        try:
            why = self.router.why_unavailable("chat")
        except Exception:
            why = ""
        why = why.replace("All my AI models are unavailable right now. ", "")
        if why.startswith("None of my AI models"):
            why = ""
        refused = says_cant(answer) or lacks_tool(answer) or re.search(
            r"\b(?:can'?t|cannot|unable to|not able to) (?:run|use|call|access) (?:any |my |the )?tools?\b", answer, re.I)
        activity.info("turn: answered by the laptop model because the online models are out%s",
                      " (its refusal replaced)" if refused else "")
        if refused or not ok_used:
            head = ("⚠️ My online AI models are all out right now, so only my small laptop model was left, and it "
                    "can't use my tools properly. " + (f"{why} " if why else "")
                    + "Nothing is broken: ask me again once one is back"
                    + (", or add another free key (jarvis secret MISTRAL_API_KEY or NVIDIA_API_KEY) so I have more "
                       "to fall back on." if "Mistral" not in why and "Nvidia" not in why else "."))
            if refused:
                if stream and gate is not None and getattr(gate, "emitted", False):
                    stream("\n\n" + head)
                return head
            if stream and gate is not None and getattr(gate, "emitted", False):
                stream("\n\n" + head)
            return head + ("\n\n" + answer if answer else "")
        return answer

    tool_note_after: float = 0          # seconds; set from config (agent.tool_note_after / tool_give_up_after)
    tool_give_up_after: float = 0       # 0 = no watchdog (the default for an Agent built without a config)

    def _run_skill(self, skill, name: str, args: dict) -> Any:
        """Run one tool, watched for hanging (see watchdog.py) when the watchdog is on."""
        if not (self.tool_note_after or self.tool_give_up_after):
            return skill.run(**args)
        from .watchdog import NO_TIME_LIMIT, run_watched
        try:
            risky = bool(skill.is_risky(args))
        except Exception:
            risky = True
        try:
            from .progress import describe
            what = describe(name, args)
        except Exception:
            what = name
        direct = Agent._thread_shy                       # tools seen breaking in their own thread
        if name in direct:
            return skill.run(**args)
        try:
            return run_watched(lambda: skill.run(**args), name, note_after=self.tool_note_after,
                               give_up_after=self.tool_give_up_after,
                               may_give_up=not risky and name not in NO_TIME_LIMIT
                               and getattr(skill, "time_limit", None) != 0,
                               progress=self.progress, stop=getattr(self, "stop_flag", None), what=what)
        except Exception as e:
            from .watchdog import Stuck, thread_trouble
            if isinstance(e, Stuck) or not thread_trouble(e):
                raise
            log.warning("tool %s can't run in its own thread (%s): running it directly from now on", name, e)
            direct.add(name)
            return skill.run(**args)

    _thread_shy: set = set()

    def _tools_like(self, name: str, n: int = 3) -> list[str]:
        """Real tools whose name or description is closest to a tool name the model made up."""
        import difflib
        try:
            names = list(self.registry.skills)
            like = difflib.get_close_matches(name, names, n=n, cutoff=0.55)
            words = name.replace("_", " ").replace("-", " ")
            scored = sorted(((self.registry.lexical_score(words, s), s.name) for s in self.registry.skills.values()),
                            reverse=True)
            like += [nm for sc, nm in scored[:n + 2] if sc > 0 and nm not in like]
            return like[:n]
        except Exception:
            return []

    def _failed_again(self, key: str, result: str, window: float = 1800) -> str:
        """The same call failing the same way again (in a later message too): say so, so the model stops retrying
        blindly and tells the user what's needed. It still ran: what was wrong may have been fixed meanwhile."""
        past = getattr(self, "_recent_failures", None)
        if past is None:
            past = self._recent_failures = {}
        now = time.time()
        sig = re.sub(r"\d+", "#", " ".join(result.split()))[:160]
        before = past.get(key)
        past[key] = (sig, now)
        if len(past) > 60:
            for k in sorted(past, key=lambda k: past[k][1])[:len(past) - 60]:
                del past[k]
        if before and before[0] == sig and now - before[1] < window:
            mins = max(1, round((now - before[1]) / 60))
            return (result + f"\n(This exact call already failed the same way {mins} min ago. Running it again "
                    "unchanged won't help: don't retry it. Tell the user plainly what's wrong and what would fix it, "
                    "or do it another way.)")
        return result

    def _compact_history(self) -> None:
        if sum(len(m["content"]) for m in self.history) <= self.budget:
            return
        cut = max(2, (len(self.history) // 2) // 2 * 2)  # oldest half, whole user/assistant pairs
        old = self.history[:cut]
        new = summarise(self.router, self.summary, old)
        if new == self.summary and sum(len(m["content"] or "") for m in self.history) <= 2 * self.budget:
            return              # no model could summarise: keep those turns and try again next time
        self.history = self.history[cut:]
        self.summary = new
        self.memory.set_summary(self.session_id, self.summary)

    def _learn(self, user_text: str, answer: str) -> None:
        mem = extract_memory(self.router, user_text, answer)
        if mem["facts"]:
            from jarvis.memory.reconcile import reconcile_facts
            for r in reconcile_facts(self.memory, self.router, mem["facts"]):
                self.on_event("learned", r)
        if mem["schedule"] or mem["followups"]:
            from jarvis.learning import capture_schedule
            for kind, data in capture_schedule(self.memory, mem):
                self.on_event(kind, data)

    def _background(self, fn, *args) -> None:
        self._bg = [t for t in self._bg if t.is_alive()]
        t = threading.Thread(target=fn, args=args, daemon=True)
        t.start()
        self._bg.append(t)

    def wait_background(self, timeout: float | None = None) -> None:
        for t in self._bg:
            t.join(timeout)
