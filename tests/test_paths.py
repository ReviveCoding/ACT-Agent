from pathlib import Path

import pytest

from act_agent.paths import scratch_root


def test_scratch_location(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ACT_AGENT_SCRATCH", raising=False)
    assert scratch_root() == Path.home() / ".cache" / "act-agent-v1"
    monkeypatch.setenv("ACT_AGENT_SCRATCH", str(tmp_path / "experiment files"))
    assert scratch_root() == tmp_path / "experiment files"
