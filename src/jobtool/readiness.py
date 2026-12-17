"""Workflow-specific, conservative local readiness checks."""
from dataclasses import dataclass
from pathlib import Path
import os

from .data import default_data_dir


@dataclass(frozen=True)
class Check:
    name: str
    state: str
    detail: str


def readiness() -> list[Check]:
    root = Path(__file__).resolve().parents[2]
    env_file = root / ".env"
    api_configured = bool(os.environ.get("OPENAI_API_KEY"))
    if env_file.exists():
        try:
            api_configured |= any(line.strip().startswith("OPENAI_API_KEY=") and line.split("=", 1)[1].strip() for line in env_file.read_text(encoding="utf-8").splitlines())
        except OSError:
            pass
    profile = root / "My_Profile"
    cv = profile / "Master_CV.tex"
    cover = profile / "Cover_Letter_Template.tex"
    return [
        Check("Local database", "Green", f"Application data: {default_data_dir()}"),
        Check("OpenAI filtering/matching", "Amber" if api_configured else "Red", "Key is present but untested" if api_configured else "API key is not configured"),
        Check("Application profile", "Green" if cv.is_file() and cover.is_file() else "Red", "CV and cover-letter template found" if cv.is_file() and cover.is_file() else "Personal CV/template missing; job browsing remains available"),
    ]
