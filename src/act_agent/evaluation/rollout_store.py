"""Durable episode/trace pairs and immutable published rollout generations."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

Key = tuple[str, str]


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path: Path, value: object) -> None:
    data = json.dumps(value, indent=2) + "\n"
    if path.exists() and path.read_text() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def writer(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / ".rollout-writer", timeout=0)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def _legacy(path: Path) -> dict[Key, str]:
    rows: dict[Key, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            row = json.loads(line)
            key = (row["model"], row["task_id"])
            if key in rows:
                raise ValueError(f"duplicate legacy rollout key {key} in {path}")
            rows[key] = json.dumps(row, sort_keys=True)
    return rows


def initialize(db: sqlite3.Connection, root: Path, identity: str) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS run (identity TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS pairs (
        model TEXT, task TEXT, episode TEXT NOT NULL, trace TEXT NOT NULL,
        PRIMARY KEY (model, task))""")
    state = db.execute("SELECT identity FROM run").fetchone()
    if state is not None:
        if state[0] != identity:
            raise ValueError("stored rollout identity mismatch")
        return
    source = current(root) or root
    if source != root:
        receipt = json.loads((source / "manifest.json").read_text())
        if receipt["run_identity_sha256"] != identity:
            raise ValueError("published rollout identity mismatch")
        for kind in ("episodes", "traces"):
            if digest(source / (kind + ".jsonl")) != receipt[kind + "_sha256"]:
                raise ValueError(f"published {kind} hash mismatch")
    episodes, traces = (_legacy(source / n) for n in ("episodes.jsonl", "traces.jsonl"))
    with db:
        for key in episodes.keys() & traces.keys():
            db.execute("INSERT INTO pairs VALUES (?,?,?,?)", (*key, episodes[key], traces[key]))
        db.execute("INSERT INTO run VALUES (?)", (identity,))


def current(root: Path) -> Path | None:
    pointer = root / "current.json"
    if not pointer.exists():
        return None
    name = json.loads(pointer.read_text())["generation"]
    if not isinstance(name, str) or not name.startswith("rollout-") or name != Path(name).name:
        raise ValueError("invalid rollout generation")
    return root / "generations" / name


def publish(root: Path, db: sqlite3.Connection, keys: list[Key], evidence: dict[str, Any]) -> Path:
    parent = root / "generations"
    parent.mkdir(exist_ok=True)
    generation = Path(tempfile.mkdtemp(prefix="rollout-", dir=parent))
    try:
        ep, tr = (generation / name for name in ("episodes.jsonl", "traces.jsonl"))
        with ep.open("w") as episodes, tr.open("w") as traces:
            for key in keys:
                row = db.execute(
                    "SELECT episode, trace FROM pairs WHERE model=? AND task=?", key
                ).fetchone()
                if row is None:
                    raise ValueError(f"missing episode/trace for {key}")
                episodes.write(row[0] + "\n")
                traces.write(row[1] + "\n")
            for handle in (episodes, traces):
                handle.flush()
                os.fsync(handle.fileno())
        for kind, path in (("episodes", ep), ("traces", tr)):
            evidence[kind + "_path"] = str(path.resolve())
            evidence[kind + "_sha256"] = digest(path)
        atomic_json(generation / "manifest.json", evidence)
        sync_dir(parent)
    except BaseException:
        shutil.rmtree(generation)
        raise
    atomic_json(root / "current.json", {"generation": generation.name})
    return generation


def expose(root: Path, generation: Path, manifest_path: Path) -> dict[str, Any]:
    evidence: dict[str, Any] = json.loads((generation / "manifest.json").read_text())
    for name in ("episodes", "traces"):
        path = generation / (name + ".jsonl")
        if digest(path) != evidence[name + "_sha256"]:
            raise ValueError(f"published {name} hash mismatch")
        alias = root / path.name
        if alias.is_symlink() and alias.resolve() == path.resolve():
            continue
        if alias.exists() and not alias.is_symlink():
            legacy = root / "legacy"
            legacy.mkdir(exist_ok=True)
            if not (legacy / path.name).exists():
                os.link(alias, legacy / path.name)
                sync_dir(legacy)
        temp = root / ("." + path.name + ".link")
        temp.unlink(missing_ok=True)
        temp.symlink_to(path.relative_to(root))
        os.replace(temp, alias)
    sync_dir(root)
    atomic_json(manifest_path, evidence)
    return evidence
