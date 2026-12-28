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

## Scope

Kri is built in small, readable steps. Today it ships four tools
(`read_file`, `list_dir`, `search`, `run_shell`) and an in-memory
session. File editing, permissions, and persistence are planned as
incremental additions — each one small enough to read before it lands.

## Requirements

- Python 3.10+
- An API key for any **OpenAI-compatible** chat endpoint
  (hosted providers, local servers, or a gateway — anything that speaks
  the `/v1/chat/completions` protocol).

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

## Configure

Kri reads configuration from environment variables, loaded from a
`.env` file at the repo root. The file is optional — if it is absent,
Kri falls back to variables already set in your shell.

Create it from the template:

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

`.env` is **never committed** — keep it out of git. `.env.example`
stays in the repo as the template and documentation of the knobs.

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
indented beneath it. `list_dir` skips `.git`, `node_modules`,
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

### Running a shell command

```
> run git status
```

The model calls `run_shell`, which runs the command in the project root
and returns stdout+stderr (truncated to ~10k chars). Default timeout is
30 seconds, max 120.

> **Heads up:** `run_shell` has no approval prompt or denylist yet —
> that arrives in next step. Anything the model runs actually runs. Its
> tool description says so, so the model knows not to assume it's safe.

### Commands

| Command | Does |
|---|---|
| `/exit`, `/quit` | Leave |
| `/reset` | Clear the conversation context |

## Tools

Currently registered:

| Tool | Purpose |
|---|---|
| `read_file` | Read a UTF-8 text file from the current project. Paths are resolved relative to the current working directory; reads outside the project root are refused. Returns up to 20,000 characters. |
| `list_dir` | List files and directories under a path (default `.`), recursive up to `depth` (default 1, max 3). Skips `.git`, `node_modules`, `__pycache__`, `.venv`, `dist`, `build`, `*.egg-info`. Capped at ~200 entries. Sandboxed to the project root. |
| `search` | Regex search across files. Uses `rg` if on PATH, else a pure-Python walk. Returns `file:line: match`, capped at ~50 matches. Optional `glob` filter. Same skip list as `list_dir`. |
| `run_shell` | Run a shell command in the project root. Default timeout 30s, max 120s. Output truncated to ~10k chars. **No approval prompt or denylist yet** — do not run destructive commands. |

To add a tool, create a `Tool` subclass in `kri/tools.py` with a
`name`, `description`, `parameters` (JSON Schema), and `run(**kwargs)`
method, then register it in `kri/__main__.py`.

## Project layout

```
kri-code/
├── pyproject.toml       packaging + console script entry point
├── .env.example         template for local configuration
├── README.md
└── kri/
    ├── __main__.py      CLI entry point
    ├── config.py        env-driven configuration
    ├── llm.py           thin wrapper around the chat endpoint
    ├── tools.py         tool registry + read_file, list_dir, search, run_shell
    └── agent.py         the agent loop
```

## Design notes

- **The loop is the product.** Everything else is peripheral.
- **Errors are strings.** Tool failures are returned to the model as
  text so it can self-correct, never as a crash.
- **Paths are sandboxed.** `read_file`, `list_dir`, and `search` refuse
  to resolve outside the project root.
- **A turn cap** stops the model from looping forever.
- **Safety travels with capability.** Right now that means output caps,
  a shell timeout, and cwd confinement. Approval prompts and a denylist
  for `run_shell` land with write tools in Step 3 and hardening in
  Step 9.

## License

MIT — see [`LICENSE`](LICENSE).