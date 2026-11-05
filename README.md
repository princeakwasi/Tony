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

`web_search`, `fetch_page`, `calculator`, `read_file`, `list_dir`, `search_files`, `write_file`*, `run_shell`*,
`system_status`, `open_url`, `add_note`, `search_notes`, `delete_note`*, `remember`, `recall`.
\* asks for confirmation before running. File skills are sandboxed to `files.allowed_dirs`.

### Adding a skill

Drop a file in `jarvis/skills/`:

```python
from .base import Skill, SkillError

class Weather(Skill):
    name = "weather"
    description = "Current weather for a city."   # the model and the skill selector both read this
    parameters = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    risky = False

    def run(self, city: str) -> str:
        ...  # return text; raise SkillError("reason") for expected failures
```

Write the description for retrieval: say what it does and the words a user would use to ask for it.
Then add a few cases to `evals/cases.yaml`.

## Commands

`/model [role provider/model]`, `/skills`, `/memory`, `/forget <id>`, `/notes`, `/reset`, `/debug`, `/help`, `/exit`.

## Measuring smartness

```bash
python evals/run_evals.py            # every backend in the chat chain
python evals/run_evals.py --offline
```

Reports skill-selection recall and per-model tool-choice accuracy. Use it before changing prompts, models or
skill descriptions instead of judging by feel.

## Tests

```bash
pytest
```

## Data

Everything is stored locally in `~/.jarvis/jarvis.db`. Delete it to wipe memory.
