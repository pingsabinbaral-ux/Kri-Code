import json
from pathlib import Path


class Tool:
    name: str = ""
    description: str = ""
    parameters: dict = {}

    def run(self, **kwargs) -> str:
        raise NotImplementedError


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a UTF-8 text file from the project. Paths are relative to the "
        "project root. Returns up to 20,000 characters."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file."},
        },
        "required": ["path"],
    }

    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, path: str) -> str:
        target = (self.root / path).resolve()
        # Sandbox: don't let the model read outside the project.
        try:
            target.relative_to(self.root)
        except ValueError:
            return f"Error: '{path}' is outside the project root."
        if not target.exists():
            return f"Error: '{path}' does not exist."
        if target.is_dir():
            return f"Error: '{path}' is a directory."
        try:
            return target.read_text(encoding="utf-8")[:20_000]
        except UnicodeDecodeError:
            return f"Error: '{path}' is not UTF-8 text."


class Registry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def schema(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in self._tools.values()
        ]

    def run(self, name: str, args: dict) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'."
        try:
            return tool.run(**args)
        except TypeError as e:
            return f"Error: bad arguments for '{name}': {e}"
        except Exception as e:
            return f"Error: '{name}' raised {type(e).__name__}: {e}"