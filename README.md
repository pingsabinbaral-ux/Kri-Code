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

Kri is built in small, readable steps. Today it ships a single tool
(`read_file`) and an in-memory session. Shell access, search, file
editing, permissions, and persistence are planned as incremental
additions — each one small enough to read before it lands.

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

From inside any project folder, let's say our project folder has index.html file:

```bash
kri
```

You'll get a prompt:

```
> read index.html
```

That asks the model to call the `read_file` tool. Kri executes the
tool, feeds the file back, and prints the model's reply.

Commands:

| Command | Does |
|---|---|
| `/exit`, `/quit` | Leave |
| `/reset` | Clear the conversation context |

## Tools

Currently registered:

| Tool | Purpose |
|---|---|
| `read_file` | Read a UTF-8 text file from the current project. Paths are resolved relative to the current working directory; reads outside the project root are refused. |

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
    ├── tools.py         tool registry + read_file
    └── agent.py         the agent loop
```

## Design notes

- **The loop is the product.** Everything else is peripheral.
- **Errors are strings.** Tool failures are returned to the model as
  text so it can self-correct, never as a crash.
- **Paths are sandboxed.** `read_file` refuses to resolve outside the
  project root.
- **A turn cap** stops the model from looping forever.

## License

MIT — see [`LICENSE`](LICENSE).
