# Kri Code

> कृ — "to do, make, perform, accomplish"

A minimal coding agent harness. Kri Code is a small, readable loop that
talks to an OpenAI-compatible chat model, lets it call tools, and feeds
the results back — nothing more, nothing hidden. It is deliberately
small so you can understand every line and extend it with your own tools.

## What it is

- A single agent loop: send messages + tool schemas → model replies →
  execute any tool calls → feed results back → repeat.
- A tool registry — small, extensible, and easy to add to.
- A CLI that operates on the **current working directory**, so you run
  it from inside whatever project you want it to work on.
- Persisted sessions — quit and come back where you left off.
- Context compaction — long sessions keep working.
- Persistent auth and preferences — `/login` once, then `/model` and
  `/thinking` from any folder.

## Scope

Kri is built in small, readable steps. Today it ships six tools
(`read_file`, `list_dir`, `search`, `run_shell`, `write_file`,
`edit_file`), a permission gate for writes and shell commands, persisted
sessions, context compaction, and persistent auth/settings. Hardening,
skills, and UX polish are planned as incremental additions — each one
small enough to read before it lands.

## Requirements

- Python 3.10+
- An API key for any **OpenAI-compatible** chat endpoint
  (hosted providers, local servers, or a gateway — anything that speaks
  the `/v1/chat/completions` protocol).
- Optional: `tiktoken` for accurate token counting. Without it, Kri
  estimates tokens as `chars // 4`.

## Install

The recommended way is [pipx](https://pypa.github.io/pipx/), which
installs `kri` globally in its own isolated environment and keeps the
install **editable** — edits to the source take effect on the next run,
no reinstall.

### One-time: install pipx

```bash
# macOS
brew install pipx && pipx ensurepath

# Linux
sudo apt install pipx && pipx ensurepath

# Windows (PowerShell or cmd)
py -m pip install --user pipx
py -m pipx ensurepath
```

Close and reopen your terminal after `ensurepath`.

### Install Kri Code

From the repo folder:

```bash
pipx install -e .
```

On Windows, if `pipx` is not recognized after reopening the terminal:

```cmd
py -m pipx install -e .
```

### Alternative: virtual environment

If you'd rather not use pipx:

```bash
python -m venv .venv
source .venv/bin/activate        # macOS/Linux
.venv\Scripts\activate           # Windows

pip install -e .
```

Then run `kri` from inside that activated environment.

### Optional: accurate token counting

Install `tiktoken` for exact token counts (otherwise Kri uses
`chars // 4`, which is usually within 20%):

```bash
pip install tiktoken
```

This is optional; Kri works without it.

## Configure

Kri reads configuration from three sources, in precedence order:

1. **CLI flags** — `--api-key`, `--base-url`, `--model`, `--provider`,
   `--thinking` (session-only).
2. **`~/.kri/`** — persisted auth and default preferences (set once,
   works from any folder).
3. **Environment variables** — `.env` at the repo root, or vars already
   in your shell.

### The easy way: `/login`

Start `kri` from any folder and run:

```
> /login
```

It lists known providers (`openai`, `nvidia`, `groq`, `ollama`), prompts
for one, and stores the API key in `~/.kri/auth.json` (mode 0600 on
POSIX). If you're switching providers, it also saves that as the new
default and picks a sensible fallback model — then `/model` lets you
pick from the live list.

You only do this **once**, ever. From then on, `kri` picks up your key
from `~/.kri/auth.json` regardless of which folder you start it from.

### The manual way: `.env`

If you prefer environment variables:

```bash
cp .env.example .env             # macOS/Linux
copy .env.example .env           # Windows
```

Then edit `.env`:

```dotenv
KRI_API_KEY=your-api-key-here
KRI_BASE_URL=https://your-endpoint.example/v1
KRI_MODEL=your-model-id
```

| Variable | Required | Description |
|---|---|---|
| `KRI_API_KEY` | yes | API key for your endpoint. |
| `KRI_BASE_URL` | no | Base URL of an OpenAI-compatible API. Defaults to `https://api.openai.com/v1`. |
| `KRI_MODEL` | no | Model ID served by that endpoint. Defaults to `gpt-4o-mini`. |
| `KRI_CONTEXT_LIMIT` | no | Context size threshold for compaction (tokens). Defaults to `10000`. |
| `KRI_THINKING` | no | Default thinking level (`off`/`low`/`medium`/`high`). |

`.env` is **never committed** — keep it out of git. `.env.example`
stays in the repo as the template and documentation of the knobs.

### Persistent state files

`~/.kri/auth.json` (credentials, chmod 0600 on POSIX):

```json
{
  "version": 1,
  "providers": {
    "openai":  {"api_key": "sk-..."},
    "nvidia":  {"api_key": "nvapi-..."}
  }
}
```

`~/.kri/settings.json` (defaults):

```json
{
  "version": 1,
  "defaultProvider": "nvidia",
  "defaultModel": "nvidia/nemotron-3.5-lightning-30b-a3b",
  "defaultThinkingLevel": "off"
}
```

Both files are optional. Missing → empty state, falls back to env vars.

## Usage

Run `kri` from inside the project you want it to work on. The examples
below use a small kayak-rental site — `app.js` and `index.html` at the
root:

```bash
cd path/to/harbourline-site
kri
```

You'll get a prompt. Type a request; Kri picks a tool, runs it, feeds
the result back to the model, and prints the reply.

Kri tells the model which OS it's running on and prefers the specialized
tools (`list_dir`, `read_file`, `search`) over shell commands. On
Windows this means the model is nudged to use `dir`, `type`, and
`findstr` rather than `ls`, `cat`, and `grep`.

### Persistent auth and defaults

`/login`, `/model`, `/thinking` change persistent state under `~/.kri/`.
Set once, works from any folder. Survives restarts.

- **`/login`** — lists providers (with `✓` next to ones that already
  have a stored key), prompts for a key, saves it. If the provider
  differs from the current one, it also becomes the new default.
  Supports `/login <provider>` for direct login and `/login @<provider>`
  for the same.
- **`/model`** — with no argument, queries the provider's live model
  list via the OpenAI-compatible `/v1/models` endpoint and marks the
  current model with `*`. (Model lists are NOT hardcoded — they change
  too often.) With an argument:
  - `/model <id>` — switch model on the current provider.
  - `/model @<provider>` — switch provider and its fallback model.
  - Both save as default.
- **`/thinking <level>`** — `off`, `low`, `medium`, `high`. Sets the
  default and forwards `reasoning_effort` via `extra_body` on the next
  call. If the model rejects it (many don't accept the parameter), Kri
  falls back once, remembers for the session, and notes it. The
  fallback is transparent — you'll see a one-line note the first time
  it happens.
- **`/status`** — one-screen summary: provider, model, base URL,
  thinking level (with a note if the model rejected it), masked API
  key, state directory, and current session info.

### Why no hardcoded model catalog

Model lists change constantly. Kri queries `/v1/models` when you run
`/model`, which returns the live list from your provider. The provider
table in `kri/providers.py` holds only:

- `base_url` — where the endpoint lives
- `env_key` — which env var to check for a key
- `fallback_model` — used when `/v1/models` isn't available (as a
  starting point if the API can't be reached, or when switching
  providers)

Adding a new OpenAI-compatible provider is one entry in `PROVIDERS`.
Any model the endpoint serves can be used even if it's not listed —
`/model <id>` accepts free-form IDs.

### Sessions

Sessions are saved to `.kri/sessions/<id>.json` under the project root
(the cwd where you ran `kri`). Each file contains the full message list
— user turns, assistant messages, tool calls and results.

- **Auto-resume:** on startup Kri loads the most recently updated
  session and continues it. You'll see `Resumed session <id>`.
- **`/new`** (or `/reset`) — start a fresh session. The current one is
  saved first, so nothing is lost; you can `/resume` it later.
- **`/sessions`** — list saved sessions: id, last-updated time, message
  count, estimated tokens. A `*` marks the current session.
- **`/resume <id>`** — switch to a saved session. Accepts a prefix as
  long as it's unique (so `/resume 20251227` works if only one session
  starts with that date).
- **Pruning:** Kri keeps the 50 most recently updated sessions and
  deletes the oldest beyond that. Old sessions are dropped as new ones
  are created, never while you're using them.

Empty sessions — created by `/new` and then quit without a turn — don't
produce a file. A session file is only written once there's at least
one non-system message.

`.kri/` is skipped by `list_dir` and `search` — it's agent state, not
project content. Explicit `read_file .kri/sessions/<id>.json` still
works.

**Tip:** add `.kri/` to your project's `.gitignore`. The session files
contain your conversation history.

### Context management

Long sessions accumulate tokens quickly — every tool result, every
assistant message, every round trip. Kri keeps this under control with
**compaction**.

- **Token estimate.** Before each request, Kri estimates the total
  token count of the message list (`tiktoken` if installed, otherwise
  `chars // 4`).
- **Automatic trigger.** If adding your new message would push the
  total over `KRI_CONTEXT_LIMIT` (default **10,000 tokens**), Kri
  compacts *before* appending your message. You'll see a line like
  `(auto-compacted: 12400 -> 3100 tokens)`.
- **Manual trigger.** `/compact` compacts immediately, printing before
  and after token counts.
- **What compaction does.**
  - The **primary system prompt** is preserved verbatim.
  - The **last 3 turns** (current task + previous two exchanges) are
    kept verbatim.
  - **Everything older** is replaced with a single `[Compacted context]`
    system note that condenses each old turn to `U: <first 400 chars>` /
    `A: <first 200 chars>` lines. Tool calls and tool results are
    omitted — they dominate size and can be re-fetched if needed.
  - If the result is still over the limit, Kri keeps fewer recent
    turns, and as a last resort truncates tool results in the most
    recent turn.
  - If compaction runs multiple times, prior summary notes are carried
    forward into the new summary — no accumulation, no lost history.
- **What compaction never does.**
  - Never touches the system prompt.
  - Never drops the current user request (auto-compact happens *before*
    your message is appended; manual `/compact` keeps at least the last
    turn verbatim).
  - Never runs mid-tool-call — compaction only happens at turn
    boundaries.

**Tuning the threshold.** Set `KRI_CONTEXT_LIMIT` in `.env` to match
your model's context window minus a safety margin. Typical values:

| Model family | Suggested `KRI_CONTEXT_LIMIT` |
|---|---|
| 8k context | 5000 |
| 32k context | 20000 |
| 128k context | 100000 |

The default of 10,000 is deliberately conservative — it works on almost
any model but compacts fairly often. If your model has a large window
and you want to keep more history verbatim, raise it.

### Listing files

```
> list the files here
```

The model calls `list_dir` and gets back:

```
app.js
index.html
```

Directories show a trailing `/`. Pass `depth` (up to 3) to recurse into
subfolders — at `depth=2`, a `js/` folder would show its contents
indented beneath it. `list_dir` skips `.git`, `.kri`, `node_modules`,
`__pycache__`, `.venv`, `dist`, `build`, and `*.egg-info`, and caps
output at ~200 entries.

### Searching the codebase

```
> where is the theme toggle handled?
```

The model calls `search` and gets hits back as `file:line: match`:

```
app.js:22:  const themeBtn = $('#theme');
app.js:23:  const isDark = () => root.dataset.theme
app.js:34:  themeBtn.addEventListener('click', () => {
...
```

`search` uses `rg` if it's on your PATH and falls back to a pure-Python
walk otherwise. The skip list matches `list_dir`. Add a `glob` (e.g.
`*.js`) to narrow the search; results are capped at ~50 matches.

### Reading a file

```
> read index.html
```

The model calls `read_file` and gets the file's UTF-8 contents (up to
20,000 characters). Reads outside the project root are refused.

### Creating and editing files

```
> add a console.log to app.js
```

The model calls `edit_file` with an exact-match `old`/`new` pair, or
`write_file` with full new contents. Both are gated:

```
============================================================
edit_file app.js
--- old ---
  // TODO
--- new ---
  console.log('mounted');
--- end ---
============================================================
Proceed? [y]es / [n]o / [a]ll (session) :
```

- `y` — proceed with this call.
- `n` (or anything else) — refuse. The model receives a
  `Permission denied by user` string and can adapt — propose a different
  edit, a different file, or ask you what to do. The file is left
  untouched.
- `a` — proceed **and** disable approval prompts for the rest of the
  session (same as `/auto`).

Safety rails baked into the write tools:

- `write_file` creates parent directories and overwrites existing files.
- `edit_file` refuses if `old` appears zero times **or more than once** —
  no silent replace of every occurrence. Include more context to
  disambiguate.
- Writes to `.env`, `.env.*`, and inside `.git/` are refused.
- Binary files (detected by a null byte in the first 8 KB) are refused.
- Writes outside the project root (via `../` or absolute paths) are
  refused.

### Running a shell command

```
> run git status
```

The model calls `run_shell`, which runs the command in the project root
and returns stdout+stderr (truncated to ~10k chars). Default timeout is
30 seconds, max 120.

The shell is `cmd.exe` on Windows and `/bin/sh` on Unix. Kri tells the
model which one it has, and when a command fails with
`is not recognized` / `command not found`, the output includes a hint
pointing at the platform-appropriate alternative.

> **Heads up:** `run_shell` prompts for approval before executing.
> There is still **no denylist or sandbox** — that lands in Step 9.
> Anything you approve actually runs.

### Commands

| Command | Does |
|---|---|
| `/exit`, `/quit` | Leave (saves the current session) |
| `/new` | Start a fresh session (saves the current one first) |
| `/reset` | Alias for `/new` |
| `/compact` | Compact the current context, printing before/after tokens |
| `/login [provider]` | Store an API key in `~/.kri/auth.json` |
| `/model` | List live models for the current provider |
| `/model <id>` | Switch model on the current provider |
| `/model @<provider>` | Switch provider + its fallback model |
| `/thinking [level]` | Show or set `off`/`low`/`medium`/`high` |
| `/status` | Show provider, model, base URL, thinking, key, state dir |
| `/sessions` | List saved sessions (`*` marks the current one) |
| `/resume <id>` | Load a saved session (exact or unique prefix) |
| `/auto` | Toggle auto-approval for write/shell tools (session-only) |

`/auto` prints its new state. When it's ON, `write_file`, `edit_file`,
and `run_shell` execute without prompting for the rest of the session —
all other safety rails (sandbox, protected files, ambiguous-edit check,
timeout, output caps) still apply. Pressing `a` at any approval prompt
has the same effect.

## Tools

Currently registered:

| Tool | Purpose | Approval |
|---|---|---|
| `read_file` | Read a UTF-8 text file from the current project. Paths are resolved relative to the current working directory; reads outside the project root are refused. Returns up to 20,000 characters. | no |
| `list_dir` | List files and directories under a path (default `.`), recursive up to `depth` (default 1, max 3). Skips `.git`, `.kri`, `node_modules`, `__pycache__`, `.venv`, `dist`, `build`, `*.egg-info`. Capped at ~200 entries. Sandboxed to the project root. | no |
| `search` | Regex search across files. Uses `rg` if on PATH, else a pure-Python walk. Returns `file:line: match`, capped at ~50 matches. Optional `glob` filter. Same skip list as `list_dir`. | no |
| `run_shell` | Run a shell command in the project root. Default timeout 30s, max 120s. Output truncated to ~10k chars. | **yes** |
| `write_file` | Create or overwrite a UTF-8 text file. Refuses `.env*`, `.git/**`, binaries, and anything outside the project root. | **yes** |
| `edit_file` | Exact-match string replace. `old` must appear exactly once or the call is refused. | **yes** |

To add a tool, create a `Tool` subclass in `kri/tools.py` with a
`name`, `description`, `parameters` (JSON Schema), and `run(**kwargs)`
method, then register it in `kri/__main__.py`. If it needs approval,
set `requires_approval = True` and override `preview()` for a readable
summary. Override `validate()` to reject obvious mistakes before the
user is prompted.

## Project layout

```
kri-code/
├── pyproject.toml       packaging + console script entry point
├── .env.example         template for local configuration
├── README.md
└── kri/
    ├── __main__.py      CLI entry point
    ├── config.py        env + state + CLI → effective Config
    ├── llm.py           thin wrapper around the chat endpoint
    ├── providers.py     known providers (base URL, env key, fallback model)
    ├── state.py         ~/.kri/auth.json + ~/.kri/settings.json
    ├── session.py       session persistence (project-local .kri/sessions)
    ├── context.py       token estimation + context compaction
    ├── tools.py         tool registry + read_file, list_dir, search,
    │                    run_shell, write_file, edit_file
    └── agent.py         the agent loop
```

- **Global state** lives in `~/.kri/` (auth, settings).
- **Sessions** live in `.kri/sessions/` under the project root.
- **`.env`** sits at the repo root (or the current directory).

## Design notes

- **The loop is the product.** Everything else is peripheral.
- **Errors are strings.** Tool failures are returned to the model as
  text so it can self-correct, never as a crash.
- **Paths are sandboxed.** Every tool that touches the filesystem
  resolves relative to the project root and refuses to escape it.
- **Safety travels with capability.** Write tools ship with a
  permission gate and protected-file checks. `run_shell` now has the
  same gate; a denylist and secret redaction land in Step 9.
- **A turn cap** stops the model from looping forever.
- **Validation before prompting.** `Registry.run` calls `validate()`
  first, so users are never asked to approve an obviously-bad call
  (bad path, missing file, ambiguous edit).
- **Platform awareness.** The model is told which OS and shell it's on,
  and shell failures include a hint. Smaller models still sometimes
  reach for `ls` — the hint gets them unstuck.
- **Sessions live with the project.** `.kri/sessions/` is under the cwd
  because sessions reference paths relative to that project — resuming
  one from a different project would be misleading.
- **The agent and the session share the messages list.** `agent.messages`
  and `session.messages` are the same Python list, so appends in the
  loop are immediately visible to `session.save()`, and in-place
  compaction persists correctly.
- **Compaction is honest about what it loses.** The summary note says
  tool details were omitted, so the model knows it might need to
  re-fetch. The system prompt and the most recent turns are always kept
  verbatim — a compaction is never allowed to drop the current task.
- **No hardcoded model catalog.** Model lists change constantly. `/model`
  queries the provider's `/v1/models` endpoint live. The `providers.py`
  table only carries what can't be fetched from the API: base URL, env
  var name, and a fallback model for when the list isn't reachable.
- **Credential precedence is per-field.** CLI flag → `~/.kri` state →
  env → default. Setting `--model` for one run doesn't overwrite your
  saved default.
- **`/login` is a one-time cost.** After that, `kri` finds your key from
  `~/.kri/auth.json` regardless of folder, shell, or session.
- **`/thinking` is safe by construction.** We always send
  `reasoning_effort` when a level is set and fall back once if the model
  rejects it. No upfront "does this model support thinking?" check —
  that would require a hardcoded flag.

## License

MIT — see [`LICENSE`](LICENSE).