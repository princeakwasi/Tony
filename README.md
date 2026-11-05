# Jarvis

A local-first personal assistant: an agent loop with pluggable skills, long-term memory, and a swappable LLM backend.
Runs on free cloud tiers (Groq, Gemini, OpenRouter) or fully offline via Ollama.

## Setup (laptop, 12GB RAM)

```bash
# 1. Python 3.10+
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e '.[dev]'

# 2. Local models (https://ollama.com)
ollama pull qwen2.5:3b-instruct     # background jobs: memory extraction, summaries (~2GB)
ollama pull qwen2.5:7b-instruct     # offline brain (~4.7GB, slow on CPU but usable)
ollama pull nomic-embed-text        # embeddings for memory + skill selection

# 3. Free cloud brain (recommended -- much smarter and faster than 7B on CPU)
export GROQ_API_KEY=...             # https://console.groq.com/keys
export GEMINI_API_KEY=...           # https://aistudio.google.com/apikey  (fallback)

# 4. Run
jarvis                  # interactive
jarvis --offline        # local models only
jarvis "what's 17% of 2340"   # one-shot
```

### Optional integrations

| Feature | Setup |
|---|---|
| Vision | Uses `GEMINI_API_KEY`, or offline: `ollama pull qwen2.5vl:3b`. Screenshots go to whichever model is first in `roles.vision`; Jarvis names it when asking permission. |
| Email (Gmail) | Enable 2-Step Verification, create an [App Password](https://myaccount.google.com/apppasswords), `export JARVIS_EMAIL_PASSWORD=...`, set `email.address` in `config.yaml`. Other providers: change the IMAP/SMTP hosts. Reading never marks mail as read. |
| Calendar | Google Calendar → Settings → your calendar → *Secret address in iCal format*. `export JARVIS_ICS_URLS=<url>` (comma-separate several). Read-only. |
| Media keys (Linux) | `sudo apt install playerctl` |
| Clipboard (Linux) | `sudo apt install xclip` (X11) or `wl-clipboard` (Wayland) |

Providers whose key is missing are skipped automatically. If the cloud is down or rate-limited, Jarvis falls back
down the chain in `config.yaml` to local Ollama.

## How it works

```
user text
  ├─ memory.relevant_facts()  → top facts about you injected into the system prompt
  ├─ registry.select()        → only the top-k relevant skills are offered (small models choke on many tools)
  └─ loop (max_steps):
       model → tool call → validate args (JSON schema) → confirm if risky → run → feed result back
       (errors are returned to the model so it can repair its call; identical repeat calls are blocked;
        tool calls emitted as plain-text JSON by small models are recovered)
  → answer streamed
  → background: utility model extracts durable facts → deduplicated into long-term memory
  → history beyond the budget is rolled into a running summary
```

| Path | Purpose |
|---|---|
| `jarvis/llm/` | OpenAI-compatible client, role-based router with fallback, embeddings |
| `jarvis/agent/` | agent loop, prompts, tool-call parsing/repair |
| `jarvis/skills/` | one file per skill group; auto-discovered |
| `jarvis/memory/` | SQLite store (messages + FTS, facts + vectors, notes), fact extraction |
| `evals/` | tool-selection benchmark per model |

## Skills

92 skills. Only ~6 relevant ones (plus `web_search` and whatever was used last turn) are offered to the model per
request, chosen by hybrid semantic + IDF-weighted keyword retrieval.

| Area | Skills |
|---|---|
| Reasoning & research | `deep_research` (multi-query search, reads pages, cited report), `summarize_document` (map-reduce, any length), `web_search`, `fetch_page`, `news`, `wikipedia`, `arxiv_search`, `read_rss`, `youtube_transcript`, `dictionary` |
| Personal knowledge (RAG) | `index_documents`, `search_knowledge`, `list_knowledge` |
| Learning | `save_procedure`, `run_procedure`, `list_procedures`, `delete_procedure`* (teach named routines in plain language), `remember`, `recall`, `list_memories`, `forget_memory`* |
| Daily life | `daily_briefing`, `weather`, `calendar_events`, `public_holidays`, `world_clock`, `date_calc` |
| Tasks & reminders | `add_task`, `list_tasks`, `complete_task`, `update_task`, `delete_task`*, `set_reminder`, `list_reminders`, `cancel_reminder`, `add_note`, `search_notes`, `delete_note`* |
| People | `save_contact`, `find_contact`, `upcoming_birthdays` |
| Email | `check_email`, `read_email`, `send_email`* |
| Money | `log_expense`, `expense_report`, `currency_convert`, `stock_quote`, `crypto_price` |
| Maths | `calculator`, `solve_math` (symbolic: solve, differentiate, integrate...), `unit_convert`, `random_pick` |
| Vision | `look_at_screen`*, `describe_image` |
| Files | `read_file`, `read_document`, `list_dir`, `search_files`, `find_large_files`, `write_file`*, `move_file`*, `delete_file`* (to trash), `create_folder`, `organize_folder` (*when applying), `zip_files`, `extract_archive`, `download_file` |
| Computer | `open_app`, `open_url`, `system_status`, `top_processes`, `kill_process`*, `media_control`, `network_status`, `run_shell`*, `run_python`* |
| Earning | `find_remote_jobs` (Remotive, RemoteOK, Arbeitnow; filtered to jobs open to your location), `scam_check`, `find_pain_points` (Reddit + HN complaints -> product ideas), `validate_idea` (blunt scorecard + 7-day test), `write_proposal` (uses only your real experience), `create_landing_page`, `content_plan`, `pricing_calculator`, `log_income`, `income_report` (net + goal progress) |
| Utilities | `read_clipboard`, `copy_to_clipboard`, `generate_password`, `qr_code`, `http_request` (*for non-GET) |

\* asks for confirmation before running (the code/command is shown). File skills are sandboxed to `files.allowed_dirs`.
`run_python` is not a security sandbox; the confirmation is the guard. All external APIs used are free and keyless
(Open-Meteo, open.er-api.com, Wikipedia, DuckDuckGo).

### Adding a skill

Drop a file in `jarvis/skills/`:

```python
from .base import Skill, SkillError

class Weather(Skill):
    name = "weather"
    description = "Current weather for a city."   # the model and the skill selector both read this
    parameters = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    risky = False
    keywords = "forecast rain temperature hot cold"   # optional: retrieval synonyms, not shown to the model

    def run(self, city: str) -> str:
        ...  # return text; raise SkillError("reason") for expected failures
```

Write the description for retrieval: say what it does and the words a user would use to ask for it.
Then add a few cases to `evals/cases.yaml`.

### Earning workflow

Set `user.profile` (your real skills), `user.country_name`, `money.currency` and `money.monthly_income_goal` in
`config.yaml`, then for example:

- *"Find remote React jobs open to me"* → *"write a proposal for the second one"* → paste it, fill the `[ADD: ...]` gaps
- *"Find pain points for small clinics"* → *"validate the appointment-reminder idea"* → *"build a landing page for it"*
- *"Teach yourself: when I say 'hustle check', show my income report, find 5 new remote Python jobs and list my open tasks"*

## Commands

`/model [role provider/model]`, `/skills`, `/memory`, `/forget <id>`, `/notes`, `/reminders`, `/reset`, `/debug`, `/help`, `/exit`.

## Measuring smartness

```bash
python evals/run_evals.py            # every backend in the chat chain
python evals/run_evals.py --offline
python evals/run_evals.py --selection-only   # retrieval only, no LLM calls
```

Reports skill-selection recall and per-model tool-choice accuracy. Use it before changing prompts, models or
skill descriptions instead of judging by feel.

## Tests

```bash
pytest
```

## Data

Everything is stored locally in `~/.jarvis/jarvis.db`. Delete it to wipe memory.
