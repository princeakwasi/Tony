"""Switch Jarvis between online (cloud models) and offline (local Ollama) at runtime, by asking."""
from __future__ import annotations

from .base import Skill, SkillError


class SetModelMode(Skill):
    name = "set_model_mode"
    description = ("Switch which AI models Jarvis uses: 'offline' = only local Ollama models (private, no internet, slower), "
                   "'online' = cloud models (Groq/Gemini, faster and smarter), or 'status' to report the current mode. Use when "
                   "the user says switch to offline/local, go online, use the cloud, etc.")
    keywords = "offline online local cloud switch mode private internet ollama groq model use go back"
    always_offer = True
    parameters = {
        "type": "object",
        "properties": {"mode": {"type": "string", "enum": ["offline", "online", "status"]}},
        "required": ["mode"],
    }

    def run(self, mode: str) -> str:
        router = self.ctx.router
        if router is None or not hasattr(router, "set_mode"):
            raise SkillError("model switching isn't available here")
        available = router.available_modes()
        chat = router.describe().get("chat", [])
        if mode == "status":
            where = " → ".join(chat) or "(none)"
            others = ", ".join(m for m in available if m != router.mode)
            return f"Currently {router.mode}: chat uses {where}. I can switch to: {others or 'nothing else configured'}."
        if mode == router.mode:
            return f"Already in {mode} mode ({' → '.join(chat) or 'no models'})."
        if mode not in available:
            raise SkillError(f"'{mode}' isn't configured")
        if not available[mode]:
            if mode == "offline":
                raise SkillError("no local model configured for offline mode (set the `offline:` section in config.yaml, "
                                 "and make sure Ollama is installed)")
            raise SkillError("no cloud models available for online mode (set GROQ_API_KEY or GEMINI_API_KEY)")
        router.set_mode(mode)
        chat = router.describe().get("chat", [])
        note = ("" if mode == "online" else
                " Make sure Ollama is running (`ollama serve`); replies will be slower but stay on your machine.")
        return f"Switched to {mode} mode. Chat now uses {' → '.join(chat)}.{note}"
