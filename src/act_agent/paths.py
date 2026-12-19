"""Paths shared by the CLI, training jobs and evidence checks."""

import os
from pathlib import Path


def scratch_root() -> Path:
    value = os.environ.get("ACT_AGENT_SCRATCH")
    return Path(value).expanduser() if value else Path.home() / ".cache" / "act-agent-v1"
