"""Tony's own Telegram link: is it on, what's the bot called, and the pairing code to link a phone."""
from __future__ import annotations

import os

from .base import Skill, SkillError

SETUP = ("Telegram isn't set up yet. 1) In Telegram, message @BotFather, send /newbot and follow it; it gives a token. "
         "2) On this computer run:  jarvis secret TELEGRAM_BOT_TOKEN  and paste the token (never into this chat). "
         "3) Ask me for the pairing code again.")


class TelegramStatus(Skill):
    name = "telegram_status"
    description = ("Tony's Telegram link: tells whether Telegram is on, the bot's @username, how many phones are linked, "
                   "and the PAIRING CODE to link a phone (the user sends '/pair CODE' to THEIR OWN bot, not to BotFather). "
                   "Starts Telegram if the token is saved but it isn't running. Use for any question about Telegram "
                   "pairing, codes, linking a phone, or why Telegram isn't working.")
    keywords = "telegram pair pairing code link phone bot botfather connect status not working token"
    triggers = r"\btelegram\b|\bpair(ing)?\b.*\bcode\b"
    direct = (r"\bpair\w*\s*code\b|\bcode\b.*\b(telegram|pair\w*)\b|\btelegram\b.*\b(code|pair\w*|link|status|connect\w*|working|set ?up)\b"
              r"|\b(pair\w*|link|connect\w*|set ?up)\b.*\btelegram\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.integrations import telegram as tg
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            return SETUP
        bot, note = tg.CURRENT, ""
        if bot is None or not bot._running:
            st = tg.read_state()
            pid = int(st.get("pid") or 0)
            other = False
            if pid and pid != os.getpid():
                try:
                    import psutil
                    other = psutil.pid_exists(pid)
                except Exception:
                    other = False
            if other and st.get("pair_code"):   # another Tony window owns the bot (only one may listen at a time)
                who = f"@{st['username']}" if st.get("username") else "your bot"
                return (f"Telegram is on in Tony's other window. Linked phones: {len(st.get('paired') or [])}. "
                        f"Pairing code: {st['pair_code']}. In Telegram open {who} (your own bot, not BotFather), press "
                        f"Start and send:  /pair {st['pair_code']}")
            app = getattr(self.ctx, "app", None)
            if app is None:
                raise SkillError("Telegram isn't running here; start Tony with the Tony icon (the dashboard starts it)")
            try:
                bot = tg.from_env(app)
            except RuntimeError as e:
                raise SkillError(str(e)) from e
            rt = getattr(app, "runtime", None)
            if rt is not None and bot not in rt.outputs:
                rt.outputs.append(bot)
            bot.start()
            note = "I've just switched Telegram on. "
        st = bot.status()
        if st["error"]:
            low = st["error"].lower()
            if "unauthorized" in low or "not found" in low:
                return ("Telegram rejected the bot token. Copy the token again from @BotFather (send /mybots, choose the "
                        "bot, API Token), run  jarvis secret TELEGRAM_BOT_TOKEN , then restart Tony.")
            if "conflict" in low:
                return ("Another program is already using this bot (another Tony window?). Close the other one; the "
                        f"pairing code is {st['pair_code']}.")
            return f"Telegram isn't reachable right now ({st['error'][:150]}). Check the internet and try again."
        who = f"@{st['username']}" if st["username"] else "your bot"
        return (f"{note}Telegram is on as {who}. Linked phones: {st['paired']}. Pairing code: {st['pair_code']}. "
                f"To link a phone: in Telegram open {who} (your own bot, NOT BotFather), press Start, and send:  "
                f"/pair {st['pair_code']}")


class CallMe(Skill):
    name = "call_me"
    description = ("Ring the user on Telegram (a real voice call that reads a message aloud): action=now calls with a "
                   "message, test makes a test call, setup saves their Telegram @username (and optionally after how "
                   "many seconds an unanswered approval rings them). Reminders ring them when set with "
                   "set_reminder call=true.")
    keywords = "call me phone ring telegram call voice call wake me approval waiting setup calls test call"
    triggers = (r"\b(call|ring|phone)\b.{0,20}\b(me|my phone)\b|\bset ?up (telegram )?calls?\b|\btest call\b"
                r"|\bcall(s|ing)? (status|not working|isn't working|doesn't work)\b|\b(can't|cannot|not able to|unable "
                r"to) call\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["now", "test", "setup", "status"], "default": "now",
                   "description": "status = why calls don't work: settings, CallMeBot's last exact reply, checklist"},
        "message": {"type": "string", "description": "now: what to say on the call"},
        "username": {"type": "string", "description": "setup: their Telegram @username, or phone number with country code"},
        "approval_after_seconds": {"type": "integer", "minimum": 0, "maximum": 3600,
                                   "description": "setup: ring if an approval waits this long (0 = never)"}}}

    def run(self, action: str = "now", message: str = "", username: str = "", approval_after_seconds: int | None = None) -> str:
        from jarvis.integrations import phone_call
        cfg = self.ctx.config if self.ctx.config is not None else {}
        if action == "setup":
            from jarvis.config import set_user_setting
            call = cfg.setdefault("telegram", {}).setdefault("call", {})
            if username:
                u = phone_call.normalise_user(username)
                if not u:
                    raise SkillError(f"'{username}' looks like a local number: give it with the country code, e.g. "
                                     "+233 24 123 4567, or give the Telegram @username")
                set_user_setting("telegram.call.username", u)
                call["username"] = u
            if approval_after_seconds is not None:
                set_user_setting("telegram.call.approval_after_seconds", str(int(approval_after_seconds)))
                call["approval_after_seconds"] = int(approval_after_seconds)
            s = phone_call.settings(cfg)
            if not s["username"]:
                raise SkillError("I need their Telegram @username (Telegram > Settings > Username) to call them")
            return (f"Calls are set up for {s['username']}. One step for the user, once: open "
                    f"{phone_call.AUTH_LINK} in Telegram and press Start (it lets the free CallMeBot service call "
                    f"them). Unanswered approvals ring them after {s['approval_after']} s. Say 'test call' to try it.")
        if action == "status":
            return phone_call.status_text(cfg)
        if not phone_call.ready(cfg):
            raise SkillError("calls aren't set up yet: ask the user for their Telegram @username, then call_me "
                             "action=setup")
        text = message.strip() if action == "now" and message.strip() else (
            f"Hello, this is {getattr(getattr(self.ctx, 'app', None), 'name', None) or 'Tony'}. This is a test call.")
        ok, detail = phone_call.call(cfg, text)
        if ok:
            return "Calling you on Telegram now."
        if detail.startswith("busy"):                    # one call a minute: ring again by myself shortly
            rt = getattr(getattr(self.ctx, "app", None), "runtime", None)

            def done(msg: str) -> None:
                if rt is None:
                    return
                if msg.startswith("called"):
                    rt.say(f"📞 {msg[0].upper()}{msg[1:]}.", alert=False, remember=True)
                elif not msg.startswith("couldn't call"):
                    rt.say(msg, alert=True, remember=False)
            new, wait = phone_call.schedule_retry(cfg, text, max(phone_call.busy_seconds(detail),
                                                                 phone_call.seconds_until_free()), done)
            if not new:
                return (f"NO new call was made: one is already scheduled in about {wait} seconds, and adding another "
                        "would collide with it. Please wait for it.")
            return (f"NO call was made yet ({detail}). I'll call you again by myself in about {wait} seconds and tell "
                    "you here how it went. If it keeps saying busy, say 'call status' and send me what it shows.")
        raise SkillError(f"NO call was made: {detail}. {phone_call.CHECKLIST}")
