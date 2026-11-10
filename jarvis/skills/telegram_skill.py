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
