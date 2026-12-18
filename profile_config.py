"""Lightweight shared resolver for the persistent LinkedIn browser profile."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping


def resolve_linkedin_profile_dir(
    project_root: Path,
    *,
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    """Resolve the shared profile setting using environment, dotenv, then default.

    Relative configured paths are rooted at ``project_root`` for both the legacy
    and desktop workflows. The helper reads no project configuration except the
    requested LINKEDIN_PROFILE_DIR value when the caller's environment lacks it.
    """
    root = Path(project_root).expanduser().resolve()
    current_env = os.environ if environ is None else environ

    if "LINKEDIN_PROFILE_DIR" in current_env:
        configured = current_env.get("LINKEDIN_PROFILE_DIR")
    else:
        dotenv_path = Path(env_file) if env_file is not None else root / ".env"
        try:
            from dotenv import dotenv_values
        except ImportError as exc:
            raise RuntimeError("python-dotenv is required to read LINKEDIN_PROFILE_DIR from .env") from exc
        configured = dotenv_values(dotenv_path).get("LINKEDIN_PROFILE_DIR")

    if configured is None or not configured.strip():
        profile = root / "linkedin_profile"
    else:
        profile = Path(configured).expanduser()
        if not profile.is_absolute():
            profile = root / profile
    return profile.resolve()
