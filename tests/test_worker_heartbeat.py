"""Worker heartbeat: the compose healthcheck needs a fresh liveness signal."""

from __future__ import annotations

from pathlib import Path

from support_agent.workers.outbox import heartbeat_is_fresh, write_heartbeat


def test_write_heartbeat_is_fresh(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    assert heartbeat_is_fresh(path) is False
    stamp = write_heartbeat(path)
    assert path.read_text().strip() == str(stamp)
    assert heartbeat_is_fresh(path, now=stamp) is True


def test_heartbeat_goes_stale(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    stamp = write_heartbeat(path)
    assert heartbeat_is_fresh(path, now=stamp + 60, max_age_seconds=15) is False
