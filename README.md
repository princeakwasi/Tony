# Tony

A local-first personal assistant: an agent loop with pluggable skills, long-term memory, and a swappable LLM backend.
Runs on free cloud tiers (Groq, Gemini, OpenRouter) or fully offline via Ollama.


## Quick start — just double-click

The first double-click sets everything up (a private Python environment, Tony and its dependencies, and it offers to
save a free API key); every double-click after that just starts Tony.

- **Windows:** double-click **`setup.bat`**.
- **macOS:** double-click **`setup.command`**. The first time, macOS may say "unidentified developer" — right-click it,
  choose **Open**, then **Open** again. If you unzipped a download (rather than `git clone`), the executable bit can be
  lost — open Terminal in this folder and run `chmod +x setup.command` once. Note: macOS's built-in Python is usually
  3.9, which is too old; if the launcher asks, install Python 3.10+ from python.org or `brew install python`, then
  double-click again.
- **Linux:** make it runnable once (`chmod +x setup.sh`), then double-click **`setup.sh`** and choose *Run in Terminal*
  (or run `./setup.sh`).

You need Python 3.10+ installed first (the launcher links you to the download if it's missing). On first run it asks for
a free Groq API key (from https://console.groq.com/keys) — paste it and Tony works; leave it blank to use a local
Ollama model instead. To have it also answer on your phone, edit the last line to `-m jarvis --telegram`.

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

**Changing settings:** wherever this README says "set `x.y` in `config.yaml`", put it in your personal settings instead:
`jarvis set x.y value` (or edit `~/.jarvis/config.yaml`). The `config.yaml` in Tony's folder is replaced by updates;
if you did edit it, Tony moves those settings to `~/.jarvis/config.yaml` himself at the next update.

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

119 skills. Only ~6 relevant ones (plus `web_search` and whatever was used last turn) are offered to the model per
request, chosen by hybrid semantic + IDF-weighted keyword retrieval. `ask_user` is always available too.

| Area | Skills |
|---|---|
| Reasoning & research | `deep_research` (multi-query search, reads pages, cited report), `summarize_document` (map-reduce, any length), `web_search`, `fetch_page`, `news`, `wikipedia`, `arxiv_search`, `read_rss`, `youtube_transcript`, `dictionary` |
| Personal knowledge (RAG) | `index_documents`, `search_knowledge`, `list_knowledge` |
| Learning | `save_procedure`, `run_procedure`, `list_procedures`, `delete_procedure`* (teach named routines in plain language), `remember`, `recall`, `list_memories`, `forget_memory`*, `review_memory`, `replace_memory` |
| Daily life | `daily_briefing`, `weather`, `calendar_events`, `public_holidays`, `world_clock`, `date_calc` |
| Schedule & deadlines | `add_schedule_item` (deadlines, exams, classes, shifts, appointments; repeating; clash detection), `list_schedule` (one agenda: schedule + tasks + reminders + calendar), `list_deadlines` (countdowns, overdue), `update_schedule_item`, `delete_schedule_item`*, `find_free_time`, `schedule_followup`, `list_followups` |
| Daily planning | `plan_my_day` (time-blocks your priorities around fixed commitments), `show_day_plan`, `review_my_day` (marks done, carries the rest to tomorrow, streaks) |
| Security | `password_strength` / `jarvis audit-password` (how crackable is your own password: entropy, cracker wordlists, breach check via HIBP k-anonymity, crack-time estimate) |
| Conversation | `ask_user` (Jarvis asks you mid-task when a detail would change the result) |
| Tasks & reminders | `add_task`, `list_tasks`, `complete_task`, `update_task`, `delete_task`*, `set_reminder`, `list_reminders`, `cancel_reminder`, `add_note`, `search_notes`, `delete_note`* |
| People | `save_contact`, `find_contact`, `upcoming_birthdays` |
| Email | `check_email`, `read_email`, `send_email`* |
| Money | `log_expense`, `expense_report`, `currency_convert`, `stock_quote`, `crypto_price` |
| Maths | `calculator`, `solve_math` (symbolic: solve, differentiate, integrate...), `unit_convert`, `random_pick` |
| Vision | `look_at_screen`*, `describe_image` |
| Files | `read_file`, `read_document`, `list_dir`, `search_files`, `find_large_files`, `write_file`*, `move_file`*, `delete_file`* (to trash), `create_folder`, `organize_folder` (*when applying), `zip_files`, `extract_archive`, `download_file` |
| Computer | `open_app`, `open_url`, `system_status`, `top_processes`, `kill_process`*, `media_control`, `network_status`, `run_shell`*, `run_python`* |
| Earning | `find_remote_jobs` (Remotive, RemoteOK, Arbeitnow; filtered to jobs open to your location), `scam_check`, `find_pain_points` (Reddit + HN complaints -> product ideas), `validate_idea` (blunt scorecard + 7-day test), `write_proposal` (uses only your real experience), `create_landing_page`, `content_plan`, `pricing_calculator`, `log_income`, `income_report` (net + goal progress) |
| Blog & social | `blog_find_topics` (Ghana + world: Google News, Google Trends, Joy/Citi/3News, BBC, Al Jazeera), `blog_draft_post` (original, sourced, copy-checked), `blog_publish`* (Blogger + Facebook Page + X), `blog_posts`, `share_to_facebook_page`*, `share_to_x`*, `blog_stats` (views + AdSense), `adsense_earnings` |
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

## Blog automation setup

**How it works:** every day at `blog.daily_draft_time` Jarvis picks the hottest new Ghana/world story (outlets covering it +
Google Trends + freshness, skipping topics already posted), reads several reports, writes an original post with linked
sources and an added "what it means for Ghanaians" angle, checks it against the sources (any run of 7+ identical words, quotes
excepted, counts as copied; up to 2 automatic rewrites keep the most original version), removes dash punctuation
(em/en dashes and " - "; hyphenated words like 24-hour stay), saves the draft with an originality score, and notifies
you. `blog_publish` refuses drafts below `blog.min_originality` (default 97%). You review the preview and say *"publish draft 12"*; Jarvis posts it to Blogger and
shares it to your Facebook Page and X. *"How's the blog doing?"* reports views and AdSense earnings.

Publishing always needs your approval. Fully automatic reworded-news sites break AdSense's content policies and Google's
scaled-content spam policy; that's how blogs get rejected or demonetised.

1. **Blogger:** create a blog at blogger.com. Put the number from the dashboard URL (`blogger.com/blog/posts/<ID>`) in
   `blog.blogger_blog_id`. Add About, Contact and Privacy Policy pages (AdSense requires them; Jarvis can draft them).
2. **Google API access** (Blogger + AdSense stats): at console.cloud.google.com create a project → *APIs & Services* →
   enable **Blogger API v3** and **AdSense Management API** → *OAuth consent screen* (External, add yourself as a test
   user) → *Credentials* → *Create OAuth client ID* → **Desktop app** → download the JSON to
   `~/.jarvis/google_client_secret.json`. Then run `jarvis google-auth` and approve in the browser.
3. **Facebook Page:** apps can only post to Pages, not personal profiles. Create a Page, then at developers.facebook.com
   create an app, and use the Graph API Explorer to get a **long-lived Page access token** with `pages_manage_posts` and
   `pages_read_engagement`. `export FACEBOOK_PAGE_TOKEN=...` and set `blog.facebook_page_id`.
4. **X:** at developer.x.com create a project/app with **Read and Write** permission, generate the API key/secret and an
   access token/secret *after* setting write permission. Export `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`,
   `X_ACCESS_SECRET`. Check the current API tier's posting limits.
5. **AdSense:** apply at adsense.google.com once the blog has a few dozen solid posts. After approval, `blog_stats` and
   `adsense_earnings` show earnings automatically.
6. **Daily drafts:** set `blog.daily_draft_time: "07:30"`. They're prepared while Jarvis is running; if it isn't, schedule
   `jarvis blog-daily` with cron (macOS/Linux) or Task Scheduler (Windows).

## Conversation and proactivity

Jarvis behaves like a partner, not a command line:

- **Asks before guessing.** If a detail would change the outcome, it asks one short question (mid-task via `ask_user`,
  with numbered options when there are obvious choices). If it can sensibly assume, it acts and says what it assumed.
- **Follows up.** One natural follow-up question when it helps, never "anything else?". After you mention an
  interview, exam or trip, it plans a check-in ("How did the interview go?") and asks it on its own afterwards.
- **Starts the conversation.** On launch: a greeting with today's schedule, deadlines in the next 3 days, overdue
  tasks, and a due follow-up or a question about your nearest deadline. While running: deadline warnings (default
  3 days, 1 day, 3 hours and at the due time for deadlines; 30 min before classes), with desktop notifications.
  Missed warnings while Jarvis was closed collapse into one, not a burst.
- **Knows your schedule in every reply.** The next 48 hours and deadlines for 14 days are in its context, so it can
  connect requests to them ("that clashes with your lecture") and ask about progress.
- **Captures deadlines you mention in passing.** "My report is due on the 30th" is saved automatically and announced
  (`📌 Noted in your schedule ... Tell me if that's wrong.`). Dates are understood naturally: "Fri 5pm", "next Monday
  9am", "20 Nov", "in 3 days", "end of the month"; day-first by default (`user.date_order: MDY` to change). A date
  whose weekday doesn't match (e.g. "Sunday 30 November" when the 30th is a Monday) makes Jarvis ask you.

## Web dashboard

Prefer a browser to the terminal? Run:

```bash
jarvis dashboard        # opens http://127.0.0.1:8765 in your browser
# or alongside the terminal / Telegram:
jarvis --dashboard
```

A local page where you chat with Tony and see your open tasks, the next 7 days, deadlines, reminders and what it
remembers about you — all live. Risky actions pop up an allow/deny dialog (the same approval policy as everywhere
else), and questions Tony asks mid-task appear as a prompt. It binds to `127.0.0.1` only and has no login, so keep
it on your own machine — don't change `dashboard.host` to expose it to a network.

Two looks: a sci-fi **HUD** (the default — a J.A.R.V.I.S.-style glowing core on a starfield, a systems rail showing which providers and capabilities are live, tap-to-talk and hands-free voice, and your tasks/deadlines) and a plain **clean** dashboard (`dashboard.theme: clean`, or open `/?theme=clean`). Both drive the same Tony with real data. In the HUD, voice input uses the browser's speech recognition (Chrome/Edge); typing always works.

**Hands-free "Hey Tony" (on by default).** With the dashboard open in Edge or Chrome you can talk to Tony from across the room without
touching the keyboard. Say **"Hey Tony, what's the weather in Kumasi?"** in one go, or just **"Hey Tony"**: he answers "Yes, Sir?", records until
you stop talking, and sends it through Whisper (the same accurate path as holding Space). Replies to a spoken request are said aloud even
with Voice mode off. The footer shows `Hands-free: ON · LISTENING`; if the browser blocks the microphone it says so there. Switch it off
with the *Hey Tony* toggle (your choice is remembered) or `dashboard.hands_free: false`. While it is on, the browser's own speech service
(Microsoft/Google) hears the room to catch his name; only what you say after it goes on to Whisper. It needs the dashboard tab or window
open (a minimised window is fine; a tab the browser has put to sleep is not).

**Tony's own ears (no browser, no click, no Space bar).** The browser listener above needs the dashboard tab open. Tony also
listens by himself, inside the program that starts with Windows, so you can say **"Hey Tony"**, **"Tony"** or **"Hey Tony, what's the weather?"**
from wherever you are and he answers at once ("Yes, Sir?"), listens until you stop, does it and tells you aloud (the *Sources* list
stays on the screen, it isn't read out). The exchange also appears on the dashboard. How it works: the microphone is read continuously and
cut into utterances; each one goes through a small speech model that runs **on this computer** (faster-whisper `base.en`, int8, about 145 MB,
downloaded once to `~/.jarvis/models`) just to see whether it starts with his name; talk that doesn't call him is dropped on the spot (never
stored, logged or sent anywhere). Only a request after his name goes to Whisper (Groq) for the accurate transcript. "Yes, Sir?" and "On it."
are pre-made in his own voice and played from memory, so there's no program to start. Say **"stop listening"** (or "go to sleep", "mute") to mute him
for `mute_minutes`; the *Hey Tony* switch on the dashboard mutes and unmutes him too, and asking "can you hear me?" tells you where he is.
Settings are under `voice.listen` in `config.yaml` (`enabled`, `model` (`tiny.en` is quicker, `small.en` hears more), `ack`, `silence_ms`,
`wait_seconds`, `min_level`, `mute_minutes`, `device`). The first run installs `sounddevice` and `faster-whisper` itself if they're missing and
says so; if the microphone can't be opened he says why instead of staying silent, and the browser listener stays the fallback. While it is
active the page doesn't start a second listener. Costs: the Windows microphone indicator stays on, and a TV talking in the room makes the small
model work (a few percent of one CPU core). It is not a replacement for a wake-word chip: very noisy rooms or distant, quiet speech will miss.

## Jarvis on your phone (Telegram)

1. In Telegram, message **@BotFather** → `/newbot` → pick a name → copy the token.
2. `export TELEGRAM_BOT_TOKEN=...` (and `GROQ_API_KEY` for voice notes: Groq's Whisper transcription is free).
3. Run **`jarvis telegram`** (headless; leave it running) or **`jarvis --telegram`** (terminal and phone together).
4. It prints a pairing code. Send `/pair <code>` to your bot. Only paired accounts (or `telegram.allowed_user_ids`)
   can use it; everyone else gets "This is a private assistant".

Then on your phone:
- **Chat or send voice notes.** Voice is transcribed (Groq Whisper, or offline `pip install faster-whisper`) and
  echoed back so you can see what Jarvis heard.
- **Risky actions** (send email, write files, publish...) arrive as ✅ Yes / ❌ No buttons — or just reply "yes"/"no"
  by text or voice note, so you can approve while away from the machine. An unclear reply never approves;
  `telegram.approve_by_text: false` limits approvals to the buttons.
- **Questions Jarvis asks** mid-task arrive with option buttons, or just type/say the answer.
- **Proactive messages come to you**: the morning plan question, deadline warnings, 5-minute block nudges, follow-ups,
  reminders, and the evening review.
- **Blog drafts** arrive with the text, originality score and ✅ Publish + share / ⏭ Skip buttons.
- Commands: `/plan`, `/schedule`, `/deadlines`, `/reset`, `/help`.

The laptop must be on and running Jarvis for the bot to answer. For always-on, run `jarvis telegram` on any machine
that stays on (an old laptop, a Raspberry Pi with 8GB, or a small cloud server) with cloud models configured.

Say **"switch to offline"** and Jarvis uses only local Ollama models (private, no internet); **"go back online"**
returns to the cloud models. `set_model_mode` does this at runtime without restarting; `jarvis --offline` still sets
the starting mode. Ask "are you using local or cloud models?" for the current state.

## Rate limits and provider fallback

Free tiers have per-minute and per-day request limits. The router:
- keeps a client-side budget per provider (`limits:` in config: requests/minute and /day) and moves to the next
  provider *before* hitting the limit;
- on a 429 honours the provider's Retry-After, cools that provider down and falls through immediately;
- waits (up to `routing.max_wait_seconds`) only when every provider is briefly rate-limited, never for outages;
- retries once on timeouts and 5xx errors; disables a provider for an hour on a bad key or unknown model;
- never restarts an answer on another provider after part of it was already shown.

`/model` in the terminal shows per-provider usage today, failures, rate limits and cooldowns.

## Daily planning ritual

- **Morning** (`planning.morning_time`, or your first launch after it, before 13:00): Jarvis shows what's already fixed
  and asks *"What's your plan for today? Tell me your top priorities and roughly how long each takes."*
- **You answer in your own words** ("thesis chapter 2 first, about 2 hours, then emails, gym at 6"). The model only
  extracts items, durations and priority; a deterministic scheduler places them in the free gaps around classes,
  meetings and shifts, most important first, with 10-minute buffers. Your own times are kept, clashes are flagged,
  and anything that doesn't fit is named so you can move it to tomorrow. Telling it a new plan replaces the old one.
- **During the day**: a nudge 5 minutes before each block (`planning.block_reminders`). `/plan` shows progress.
- **Evening** (`planning.evening_time`): *"How did today go? Here's what you planned: 1... 2... 3... Which numbers
  did you finish?"* Finished items complete matching tasks; unfinished ones become tasks due tomorrow unless you drop
  them; consecutive reviewed days count as a streak.

## Password strength audit

Test how crackable your own network or account password is, without attacking anything — you know the password, so
Jarvis assesses it directly:

```bash
jarvis audit-password      # hidden prompt; the password is never logged or sent to any model
```

It reports entropy, whether the password is on public cracker wordlists, whether it appears in known breaches
(Have I Been Pwned's k-anonymity API — only the first 5 characters of the SHA-1 hash are sent, never the password),
and estimated time to crack against a fast-hash dump, a WPA2 WiFi handshake and a bcrypt login. The `password_strength`
skill does the same in chat, but for a real secret prefer the CLI so it stays out of the conversation log.

For authorized penetration testing on your own equipment, drive tools like hashcat or aircrack yourself through
`run_shell` (it confirms before running); Jarvis has no point-and-go cracking skill by design.

## Browsing the web

Beyond `fetch_page` (headless read of a public page) and `open_url` (opens a page in *your* normal browser), Tony has
its **own** automatable browser (Playwright/Chromium) in a separate profile at `browser.profile_dir`
(`~/.jarvis/browser-profile`) — isolated from your real browser, starting with none of your logins. It can:

- `browse_web` — open a page and read it rendered (handles JavaScript-heavy sites `fetch_page` can't)
- `browser_read` — read the current page and its links
- `browser_click` / `browser_type` — click elements and fill/submit fields (confirmed actions)
- `browser_screenshot` — capture the page, optionally asking the vision model about it
- `browser_close` — shut it down

Setup: `pip install playwright && playwright install chromium` (or `pip install -e '.[browser]'`). `browser.headless:
false` lets you watch it work. If you want Tony to act on a site that needs a login, open that site once in the
private profile and sign in yourself; the session persists there, still separate from your main browser.

Safety: clicks and typing are confirmed under the approval policy, page text is treated as untrusted data (a page
can't give Tony instructions), and the separate profile means a bad page can't act as you on your real accounts.

## Approval: what Tony asks before doing

Tony runs with your full account privileges — there is no sandbox, so the confirmation prompt is the control.
`approval.mode` in `config.yaml` sets how much it asks:

- `all` — confirm **every** action, read-only ones included (maximum caution; more prompts)
- `actions` — confirm only side-effecting/outward actions: shell, running code, writing/deleting files, sending
  email, publishing, creating skills (the sensible default)
- `none` — confirm nothing

`approval.allow` lists tools that never prompt even in `all` mode (e.g. `[calculator, web_search]`) to cut fatigue;
`approval.always_ask` forces a prompt for named tools in `actions` mode. A safety floor — `run_shell`, `run_python`,
`send_email`, `delete_file`, `create_skill`, `remove_custom_skill` — always asks unless you deliberately put it in
`allow`, so a careless `none` can't hand over shell or code execution unsupervised. `/skills` shows the current mode
and which tools will ask. Prompts reach wherever the request came from — the terminal, or Yes/No buttons on Telegram.

## Self-written skills

Jarvis can write a new skill for itself when you ask ("build yourself a skill that converts currencies offline"),
but **it never installs code on its own** — the security boundary is your approval of the actual source:

1. Jarvis writes the skill's Python and calls `create_skill`.
2. The code is checked **before you're asked**; mistakes go back to Jarvis to fix, so you only see code that passes.
   The checks catch what used to break on first use: `run()` not matching its declared parameters, names never
   imported, a key or password written into the code, network calls without a time limit, `input()`, work done at
   start-up, and a `run()` that never returns its result. No skill is written while only the small laptop model is
   left (it writes code that breaks).
3. You're shown the full code (a diff when an existing skill is being changed), with risky lines flagged (shell, file
   deletion, raw network, `eval`…, and whether it asks before each run), and asked to approve — in the terminal, or as
   a Yes/No button on Telegram.
4. On approval the code is saved to `self_extend.dir` (`~/.jarvis/skills/`), loaded, and **tried once** with an
   example call (`test_args`, for skills that only read). If it crashes, nothing is installed and Jarvis gets the
   failing line to fix. Then it's registered live, usable in the same turn, and loads on every future start.

Changing a skill is one approval: `create_skill` with `replace=true` keeps the old version in `_history/` and puts it
back by itself if the new one fails to load or crashes when tried. Self-written skills build on `jarvis.skills.kit`, a
small tested toolkit kept stable across updates: `kit.get_json`/`get_text`/`post_json` (time limits, retries, errors
in plain words), `kit.key("NAME")` (asks for a key privately once and saves it; keys never go into the code),
`kit.load`/`kit.save` (data kept between runs), `kit.tell`/`kit.ask`.

`list_custom_skills` shows what Jarvis has written, and flags any that didn't load at start (also in the health
check), so a skill an update broke is never silently missing; a self-written skill can't shadow a built-in skill of the
same name. `remove_custom_skill` removes one (a copy stays in `_history/`). A crash at runtime names the failing line.
Set `self_extend.enabled: false` to forbid it entirely. A self-written skill runs with your privileges like any other
code, so only approve code you've read and understood — treat it exactly as you would a script someone sent you.

## Memory that stays correct

- **Contradictions are resolved, not accumulated.** When something you say updates a fact Jarvis already holds
  ("I moved to Kumasi"), it replaces the old fact instead of keeping both. Embeddings find facts about the same
  topic; the cheap utility model decides whether the new one genuinely supersedes them (facts that can both be true,
  like "likes tea" and "likes coffee", are kept). Superseded facts are hidden but retained as history, never lost.
- **Only current facts** are injected into prompts, shown by `list_memories`, or returned by `recall`.
- **`remember`** warns when a new fact looks like it updates an existing one; **`replace_memory`** corrects one or
  more facts by id; **`forget_memory`** deletes.
- **Across sessions.** When a conversation ends, Jarvis summarises it; `recall` and "what did we discuss last week"
  search those summaries, not just raw messages.
- **Periodic check-up.** Every `memory.review_days` (default 7) Jarvis offers, in its greeting, to show everything it
  knows so you can correct anything out of date (`review_memory`). Set `review_days: 0` to switch this off.

## Renaming the assistant

The name the assistant calls itself is `assistant.name` in `config.yaml` (set to `Tony`). It flows into the system prompt, greetings, prompts and Telegram messages. The `jarvis` command, the `~/.jarvis/` data directory and the `JARVIS_*` environment variables keep their names so your existing setup and database keep working.

## Voice: Tony talks back

**Hands-free (wake word).** With the voice extra installed, run `jarvis voice`: say the wake word ("hey jarvis" by
default), speak your command, and Tony transcribes it, acts, and answers out loud — then listens again. Approvals are
spoken too ("… say yes or no"). Setup: `pip install -e '.[voice]'` then once
`python -c "import openwakeword.utils; openwakeword.utils.download_models()"`. Configure under `voice.wake`
(word, sensitivity, silence). Custom wake words beyond the built-ins ("hey jarvis", "alexa") need a trained model.

**Telegram voice replies.** Set `telegram.voice_replies: true` (needs `ffmpeg`): when you send a voice note, Tony
answers with a spoken voice note as well as text — so the whole exchange can be voice while you're away from the machine.


Tony can speak its replies aloud, using your OS's built-in voice — free, offline, no downloads.

```bash
jarvis --speak          # speak replies this session
```

Or toggle it live in the terminal with `/speak`, or set `voice.speak: true` in `config.yaml`
(`voice.engine`: auto / macos / windows / linux / off; `voice.max_chars` caps how much it reads). Code blocks and
links are stripped before speaking, and long replies are trimmed at a sentence.

In the **web dashboard**, click the **Voice** toggle in the header — it speaks replies with the browser's own speech
engine, so it works on any machine with no setup. (Talking *to* Tony by voice is the Telegram voice note, covered above.)

## Commands

`/model [role provider/model]`, `/skills`, `/memory`, `/forget <id>`, `/notes`, `/reminders`, `/schedule`, `/plan`, `/reset`, `/debug`, `/help`, `/exit`.

## Measuring smartness

```bash
python evals/run_evals.py            # every backend in the chat chain
python evals/run_evals.py --offline
python evals/run_evals.py --selection-only   # retrieval only, no LLM calls
```

Reports skill-selection recall and per-model tool-choice accuracy. Use it before changing prompts, models or
skill descriptions instead of judging by feel.

`run_evals.py` only checks the *first tool chosen*. To measure whether tasks are actually **accomplished** end to end:

```bash
python evals/run_tasks.py                  # runs the full agent loop on each task, checks the result
python evals/run_tasks.py --offline        # against local Ollama
python evals/run_tasks.py --repeat 3        # N runs/task, report success rate (models vary)
python evals/run_tasks.py --verbose --only "deadline"
```

Each task in `evals/tasks.yaml` runs the real loop and then checks the *effects* — rows written to tasks, memory,
schedule, files; the tools used; and what the answer says (e.g. "add a high-priority task" must leave a high-priority
task row, not just a tool call). This is the regression test across all skills: run it after any change to the agent,
prompts or skills. It needs a working model (keys or Ollama); the harness itself is covered by `tests/test_task_eval.py`.

## Tests

```bash
pytest
```

## Data

Everything is stored locally in `~/.jarvis/jarvis.db`. Delete it to wipe memory.
