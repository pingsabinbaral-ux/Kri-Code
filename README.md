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
- Project awareness — git branch, todo lists, stale-read detection.
- Skills — markdown instruction packs the model can invoke.
- Subagents — read-only scoped exploration in a separate context.

## Scope

Kri is built in small, readable steps. Today it ships ten tools
(`read_file`, `list_dir`, `search`, `run_shell`, `write_file`,
`edit_file`, `todo_read`, `todo_write`, `use_skill`, `ask_subagent`),
a permission gate for writes and shell commands, persisted sessions,
context compaction, persistent auth/settings, project awareness,
skills, and read-only subagents. Hardening and UX polish are planned as
incremental additions — each one small enough to read before it lands.

## Requirements

- Python 3.10+
- An API key for any **OpenAI-compatible** chat endpoint
  (hosted providers, local servers, or a gateway — anything that speaks
  the `/v1/chat/completions` protocol).
- Optional: `tiktoken` for accurate token counting. Without it, Kri
  estimates tokens as `chars // 4`.
- Optional: `git` on your PATH — if present, Kri injects branch, dirty
  state, and recent commits into the model's context. If absent,
  degrades silently.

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
| `KRI_CONTEXT_LIMIT` | no | Context size threshold for compaction (tokens). Defaults to `64000`. |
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

### Project awareness

The agent gets three kinds of context about the project without asking:

**Git context.** At the start of each turn, Kri runs `git rev-parse
--abbrev-ref HEAD`, `git status --porcelain`, and `git log --oneline -5`
and injects a compact summary as a system message:

```
[Project context]
Git branch: main
Working tree: dirty (2 changed, 1 untracked)
Recent commits:
  abc1234 Step 7: git context and task todos
  def5678 Step 6: persistent auth, settings, and /model /thinking /login
```

The model sees the branch and commit state *unprompted* — if you ask
"what should I work on next?" it already knows you're on `main` with
uncommitted changes. Outside a git repo (or when `git` isn't installed)
this degrades silently — no message is injected.

**Task todos.** For multi-step work, the model can plan with two tools:

- `todo_write(todos)` — replace the entire list. Each item:
  `{text, status}`. `status` is `pending` / `in_progress` / `completed`.
- `todo_read()` — read the current list.

Persisted to `.kri/todos.json` under the project root, so they survive
restarts. The current todo list is also injected into `[Project context]`
each turn so the model always sees its own plan. Try:

```
> refactor the theme toggle. read app.js first, then edit it, then run the tests.
```

The model will plan with `todo_write`, update statuses as it goes, and
refer to the list across turns.

User-side display:

```
> /todo
1. [x] read app.js
2. [~] edit theme toggle
3. [ ] run tests

> /todo clear
(todos cleared)
```

**Stale-read detection.** Kri records the mtime of every file the agent
reads or writes. If a file changes on disk between turns (external
edit, shell command, another process), the next turn's prompt includes:

```
[Stale reads]
These files were read earlier in this session but have changed on disk since:
  - app.js
Re-read them before relying on their contents.
```

So the model doesn't rely on outdated content. The reminder disappears
once the file is re-read (which updates the tracked mtime). Writes by
`edit_file` and `write_file` also update the tracker, so a file the
agent itself just modified is not falsely flagged.

### Skills

A **skill** is a markdown instruction pack the model can load on demand.
Skills live in two places:

- **`.kri/skills/*.md`** — project skills, committed with the repo so
  the whole team gets them.
- **`~/.kri/skills/*.md`** — user skills, personal and available from
  every project.

Project skills override user skills with the same name.

**Format** — YAML-like frontmatter, then the body (instructions):

```markdown
---
name: refactor
description: Carefully refactor code without changing behavior
---

You are doing a careful refactor. Follow these steps:
1. Read the file with read_file before editing.
2. Make one small change at a time.
3. Run the tests after each change.
4. Never combine unrelated changes in one edit.
```

`description` is required — it's the one-liner the model sees in
`[Project context]`. `name` falls back to the filename.

**How the model uses it.** At the start of each turn, Kri lists the
available skills in `[Project context]`:

```
[Project context]
Git branch: main
...
[Available skills — call use_skill(name) to load]
  - refactor: Carefully refactor code without changing behavior
  - docs: Write clear documentation for the given module
```

When the model wants to follow a skill, it calls
`use_skill("refactor")`, receives the skill's body as the tool result,
and follows those instructions for the rest of the task.

**Why skills beat stuffing everything into the system prompt.** Each
skill's body only enters the transcript when it's called. An unused
skill costs one line of context, not its full instruction text. On a
small context budget this matters a lot.

Try it:

```
> use the refactor skill to clean up the theme toggle
```

(If the model doesn't call `use_skill` on its own, tell it directly:
"first call use_skill with name 'refactor', then follow its steps.")

### Subagents

`ask_subagent(task)` spawns a **scoped, read-only** agent to answer a
question or explore part of the codebase in a separate message context.
The subagent:

- gets its own message list (nothing leaks into the main transcript)
- has **read-only tools only** — `read_file`, `list_dir`, `search`
- has its own short system prompt
- is capped at **8 turns**
- can't spawn nested subagents (depth cap + no subagent tool in its
  registry)

It returns only its final reply. The main agent sees the answer, not the
exploration.

Try it:

```
> what does the session module do? use a subagent to check.
```

The main transcript stays clean — just your question, the tool call,
and the subagent's summary. The subagent's reads, searches, and tool
results stay in the subagent's discarded transcript.

**When to use it.** Scoped questions ("what is this function for?"),
exploration ("find every place we use error strings"), or any task that
would generate a lot of intermediate chatter you don't need to see.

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
  too often.) Every model is listed with a number. With an argument:
  - `/model <number>` — switch to that entry in the list.
  - `/model ?<text>` — show only matching models.
  - `/model <id>` — switch model on the current provider.
  - `/model @<provider>` — switch provider and its fallback model.
  - Both save as default.
- **`/thinking <level>`** — `off`, `low`, `medium`, `high`. Sets the
  default and forwards `reasoning_effort` via `extra_body` on the next
  call. If the model rejects it (many don't accept the parameter), Kri
  falls back once, remembers for the session, and notes it. The
  fallback is transparent — you'll see a one-line note the first time
  it happens.
- **Thinking display** — when a model returns its reasoning text, Kri
  shows the last 6 lines as they stream, in your terminal's normal color.
  `KRI_THINKING_LINES` changes the number (`0` shows everything) and
  `KRI_SHOW_REASONING=0` hides it. In swarm
  mode only the orchestrator's thinking is shown. This is separate from
  `/thinking`, which sets how much effort to ask the model for.
- **`/status`** — one-screen summary: provider, model, base URL,
  thinking level (with a note if the model rejected it), masked API
  key, state directory, and current session info.

### Why no hardcoded model catalog

Model lists change constantly. Kri queries `/v1/models` when you run
`/model`, which returns the live list from your provider. The provider
table in `kri/providers.py` holds only:

- `base_url` — where the endpoint lives
- `env_key` — which env var to check for a key
- `fallback_model` — used when `/v1/models` isn't available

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
  long as it's unique.
- **Pruning:** Kri keeps the 50 most recently updated sessions and
  deletes the oldest beyond that.

Empty sessions don't produce a file. A session file is only written once
there's at least one non-system message.

`.kri/` is skipped by `list_dir` and `search` — it's agent state, not
project content. Explicit `read_file .kri/sessions/<id>.json` still
works.

**Tip:** add `.kri/sessions/` and `.kri/todos.json` to your project's
`.gitignore` — they contain conversation history and your agent's
working plan. **Do not** ignore `.kri/skills/` — project skills are
meant to be committed and shared with your team.

### Context management

Long sessions accumulate tokens quickly — every tool result, every
assistant message, every round trip. Kri keeps this under control with
**compaction**.

- **Token estimate.** Before each request, Kri estimates the total
  token count of the message list (`tiktoken` if installed, otherwise
  `chars // 4`).
- **Automatic trigger.** If adding your new message would push the
  total over `KRI_CONTEXT_LIMIT` (default **64,000 tokens**), Kri
  compacts *before* appending your message. You'll see a line like
  `(auto-compacted: 12400 -> 3100 tokens)`.
- **Manual trigger.** `/compact` compacts immediately.
- **What compaction does.**
  - The **primary system prompt** is preserved verbatim.
  - The **dynamic system slots** (`[Project context]`, `[Stale reads]`)
    are preserved verbatim.
  - The **last 3 turns** (current task + previous two exchanges) are
    kept verbatim.
  - **Everything older** is replaced with a single `[Compacted context]`
    system note that condenses each old turn to `U: <first 400 chars>` /
    `A: <first 200 chars>` lines. Tool calls and tool results are
    omitted.
  - If the result is still over the limit, Kri keeps fewer recent
    turns, and as a last resort truncates tool results in the most
    recent turn.
  - If compaction runs multiple times, prior summary notes are carried
    forward.
- **What compaction never does.**
  - Never touches the system prompt or the dynamic context slots.
  - Never drops the current user request.
  - Never runs mid-tool-call — compaction only happens at turn
    boundaries.

**Tuning the threshold.** Set `KRI_CONTEXT_LIMIT` in `.env` to match
your model's context window minus a safety margin.

| Model family | Suggested `KRI_CONTEXT_LIMIT` |
|---|---|
| 8k context | 5000 |
| 32k context | 20000 |
| 128k context | 100000 |

### Listing files

```
> list the files here
```

`list_dir` skips `.git`, `.kri`, `node_modules`, `__pycache__`,
`.venv`, `dist`, `build`, and `*.egg-info`. Directories show a trailing
`/`. Pass `depth` (up to 3) to recurse.

### Searching the codebase

```
> where is the theme toggle handled?
```

`search` uses `rg` if on PATH, else a pure-Python walk. Returns
`file:line: match`, capped at ~50 matches. Optional `glob` filter.

### Reading a file

```
> read index.html
```

`read_file` gets up to 20,000 characters. Reads outside the project root
are refused. Reads are tracked for stale-read detection.

### Creating and editing files

```
> add a console.log to app.js
```

The model calls `edit_file` (exact-match `old`/`new`) or `write_file`
(full contents). Both are gated:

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

- `y` — proceed.
- `n` — refuse. The model gets `Permission denied by user` and adapts.
- `a` — proceed and disable prompts for the session.

Safety rails: `edit_file` refuses if `old` appears 0 or >1 times; `.env*`
and `.git/**` writes are refused; binaries are refused; writes outside
the project root are refused.

### Running a shell command

```
> run git status
```

`run_shell` runs the command in the project root. Default timeout 30s,
max 120s. Output truncated to ~10k chars. Prompts for approval.
Destructive commands are refused before the prompt (see Design notes).
There is no OS-level sandbox.

### Commands

| Command | Does |
|---|---|
| `/exit`, `/quit` | Leave (saves the current session) |
| `/new` | Start a fresh session (saves the current one first) |
| `/reset` | Alias for `/new` |
| `/compact` | Compact the current context |
| `/todo` | Show current todos |
| `/todo clear` | Clear todos |
| `/login [provider]` | Store an API key in `~/.kri/auth.json` |
| `/model` | List live models for the current provider |
| `/model <number\|id>` | Switch model on the current provider |
| `/model ?<text>` | Search the model list |
| `/model @<provider>` | Switch provider + its fallback model |
| `/thinking [level]` | Show or set `off`/`low`/`medium`/`high` |
| `/status` | Show mode, models, active agents, provider, key and session |
| `/sessions` | List saved sessions (`*` marks the current one) |
| `/resume <id>` | Load a saved session (exact or unique prefix) |
| `/auto` | Toggle auto-approval for write/shell tools (session-only) |
| `/swarm` | Switch to swarm mode and choose models |
| `/single` | Return to single-agent mode |
| `/board` | Show the messages swarm agents sent each other |
| `/verbose` | Toggle full tool output (on by default; `--quiet` starts collapsed) |
| `/agents [max\|depth <n>]` | Show the agent tree and limits, or change them |
| `/help` | List commands |

**Keys:** Up/Down history, Ctrl+R search, Tab completes commands and paths,
Ctrl+J or a trailing `\` adds a line. Ctrl+C cancels the current reply or
command; press it again to exit. Set `NO_COLOR` to turn colors off.
At an approval prompt for a file change, `v` shows the whole diff.

## Tools

| Tool | Purpose | Approval |
|---|---|---|
| `read_file` | Read UTF-8 text from the project. Sandboxed. Tracks reads for stale detection. | no |
| `list_dir` | List files/dirs under a path. Skips `.git`, `.kri`, common build dirs. | no |
| `search` | Regex search via `rg` or Python walk. | no |
| `run_shell` | Run shell command in project root. Denylisted commands are refused. | **yes** |
| `write_file` | Create or overwrite a file. Refuses `.env*`, `.git/**`, binaries. | **yes** |
| `edit_file` | Exact-match string replace. `old` must be unique. | **yes** |
| `todo_read` | Read current task todo list. | no |
| `todo_write` | Replace task todo list. | no |
| `use_skill` | Load a skill's instructions (skills listed in project context). | no |
| `ask_subagent` | Spawn a scoped read-only subagent; returns its final reply. | no |

To add a tool, create a `Tool` subclass in `kri/tools.py` with `name`,
`description`, `parameters`, and `run(**kwargs)`, then register it in
`kri/__main__.py`. Set `requires_approval = True` and override
`preview()` if it needs a prompt.

## Modes

Kri starts in **single mode**. **Swarm mode** adds parallel, nested agents.

```
Single mode                      Swarm mode

Main agent                       Orchestrator
  └── ask_subagent (one at a       ├── AGENT-1 research
      time, read-only,             │     ├── SUBAGENT-1.1
      may nest)                    │     └── SUBAGENT-1.2
                                   ├── AGENT-2 implementation (owns a.py)
                                   │     └── SUBAGENT-2.1
                                   └── AGENT-3 testing (may run shell)
```

### Using swarm mode

1. Type `/swarm`.
2. Pick a model for agents, then one for subagents. Enter keeps the default,
   `s` reuses the agent model. The menu shows every model, 20 per page: `n`
   and `p` move between pages, any other text filters the list, and `all`
   clears the filter.
3. Give a task with separate parts, for example:
   `Review this project: one agent for bugs, one for tests, one for docs.`
4. `/agents` shows the tree of the last run. `/single` goes back.

The choices are every model your providers list through `/v1/models`, for
providers that have a key (`/login <provider>`). Nothing is hardcoded.

### Watching agents

While agents run, the screen shows their tool calls, what they say
(`says:`), their messages to each other (`->`), and the first three lines of
each report (`reports:`). The status line names what every running agent is
doing at that moment.

### Message board

Swarm agents and subagents can talk to each other while they work.

```
  [AGENT-1] -> all: the config is loaded in config.py, not main.py
  [AGENT-2] -> AGENT-1: which function reads .env?
```

- `post_message` sends a note to everyone, to one agent, or to the
  orchestrator. `read_board` shows the posts an agent can see.
- New posts are handed to an agent before its next step. Nobody waits for a
  reply, and a post to a finished agent is not read.
- Posts appear live on screen, and `/board` shows the last run's posts.
- Posts are cut to 500 characters, and each agent may send
  `KRI_SWARM_MAX_POSTS` per request (default 8).
- A post is information, not an instruction. It cannot give an agent write or
  shell access, and known secrets are redacted.

Single-agent mode has no board.

### How the swarm behaves

- The orchestrator decides how many agents to deploy, if any. It can wait for
  all reports, or deploy without waiting and later cancel agents it no longer
  needs.
- Each agent and subagent has its own message history and token budget. It
  sees its task, not your conversation, and returns a report to its parent.
- Agents run on separate threads. `KRI_SWARM_MAX_CONCURRENCY` caps how many
  work at once; an agent waiting for subagents does not count.
- Agents are read-only unless the orchestrator gives them specific files or
  shell access. Subagents are always read-only. You approve every write and
  command as usual, and the denylist still applies.
- A file given to a running agent cannot be written by anyone else. Shell
  commands are not covered by this ownership.
- A failed or timed-out agent reports the error; the others continue.
  Ctrl+C cancels all of them.
- More agents mean more tokens and faster rate limiting.

All settings are listed in `.env.example`.

## Terminal colors

| Color | Meaning |
|---|---|
| White | replies |
| Green | shell commands |
| Blue | reading and searching |
| Cyan | agents and subagents |
| Magenta | planning and delegation |
| Yellow | warnings and approvals |
| Red | errors |
| Gray | timings and other details |

Code in replies and in `read_file` output is syntax highlighted.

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
    ├── project.py       git context, file tracker, todo storage
    ├── skills.py        skill loading (project + user)
    ├── session.py       session persistence (project-local .kri/sessions)
    ├── context.py       token estimation + context compaction
    ├── swarm.py         agent coordination, limits, approvals
    ├── models.py        swarm model picker
    ├── highlight.py     syntax highlighting
    ├── tools.py         tool registry + 10 tools
    ├── guard.py         shell command denylist
    ├── ui.py            colors, spinner, tool lines, diffs
    ├── prompt.py        history, completion, multiline input
    ├── redact.py        secret redaction
    ├── audit.py         tool-call audit log
    └── agent.py         the agent loop + context slot management
```

- **Global state** lives in `~/.kri/` (auth, settings, user skills).
- **Sessions** live in `.kri/sessions/` under the project root.
- **Todos** live in `.kri/todos.json` under the project root.
- **Project skills** live in `.kri/skills/` under the project root.

## Design notes

- **The loop is the product.** Everything else is peripheral.
- **Errors are strings.** Tool failures are returned to the model as
  text so it can self-correct, never as a crash.
- **Paths are sandboxed.** Every tool that touches the filesystem
  resolves relative to the project root and refuses to escape it.
- **Safety travels with capability.** Write tools ship with a
  permission gate and protected-file checks. `run_shell` has the
  same gate, plus a denylist.
- **The denylist is a guardrail, not a sandbox.** It refuses recursive
  deletes of the root or outside it, `del /s`, disk and system commands,
  elevation, git history rewrites, `.git/`, `.env` and paths outside the
  project, even under `/auto`. It cannot see what a script does, and it
  sometimes refuses a harmless argument that starts with `/`.
- **Secrets are redacted from tool output** before the model sees it:
  `.env` values, stored API keys and common key shapes. Best effort only.
  Sessions saved by earlier versions are not rewritten.
- **Every tool call is logged** to `.kri/logs/audit-YYYYMMDD.jsonl`.
- **A turn cap** stops the model from looping forever.
- **Validation before prompting.** `Registry.run` calls `validate()`
  first, so users are never asked to approve an obviously-bad call.
- **Platform awareness.** The model is told which OS and shell it's on,
  and shell failures include a hint.
- **Sessions live with the project.** `.kri/sessions/` is under the cwd
  because sessions reference paths relative to that project.
- **The agent and the session share the messages list.** Appends flow
  both ways; compaction persists correctly.
- **Compaction is honest about what it loses.** Summary notes say tool
  details were omitted. The system prompt, dynamic slots, and most
  recent turns are always kept verbatim.
- **No hardcoded model catalog.** `/model` queries the live list via
  `/v1/models`. `providers.py` carries only base URL, env var, and a
  fallback model.
- **Credential precedence is per-field.** CLI flag → `~/.kri` state →
  env → default.
- **`/login` is a one-time cost.** After that, `kri` finds your key
  from `~/.kri/auth.json` regardless of folder.
- **`/thinking` is safe by construction.** We always send
  `reasoning_effort` when a level is set and fall back once if the
  model rejects it.
- **Project context is refreshed per turn, not frozen at session
  start.** If you switch branches between turns, the model sees the new
  branch. Cost is a few git subprocesses per turn.
- **Stale-read detection records writes too.** `edit_file` and
  `write_file` update the tracker, so a file the agent just modified
  isn't falsely flagged stale on the next turn.
- **Todo tools don't require approval.** They touch agent state
  (`.kri/todos.json`), not user code — the same class of thing as
  session files, which are also unapproved.
- **Skills are lazy.** Each skill's full body only enters the transcript
  when `use_skill` is called. Unused skills cost one line each in
  `[Project context]`.
- **Subagents are read-only by construction.** The sub-registry only
  carries `read_file`, `list_dir`, `search` — no write tools, no shell.
  A subagent can't modify the project, even if the model tries.
- **Subagents don't pollute the transcript.** Each subagent has its own
  message list that's discarded after its final reply. The main agent
  sees only the summary.
- **Subagents can nest, within limits.** A subagent below the depth limit
  gets `ask_subagent`; a per-request cap bounds the total. Turns are set
  with `KRI_MAX_TURNS` (100) and `KRI_SUBAGENT_TURNS` (25).

## License

MIT — see [`LICENSE`](LICENSE).
