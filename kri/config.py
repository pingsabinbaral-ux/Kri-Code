import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

if not load_dotenv(Path(__file__).resolve().parent.parent / ".env"):
    print("warning: .env not found — falling back to environment variables")


@dataclass
class Config:
    api_key: str
    base_url: str
    model: str

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            api_key=os.environ.get("KRI_API_KEY")
            or os.environ.get("OPENAI_API_KEY", ""),
            base_url=os.environ.get("KRI_BASE_URL", "https://api.openai.com/v1"),
            model=os.environ.get("KRI_MODEL", "gpt-4o-mini"),
        )