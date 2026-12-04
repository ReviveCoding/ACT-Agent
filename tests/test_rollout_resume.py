import json
import sqlite3
from contextlib import closing

import pytest

from act_agent.evaluation import model_rollout as rollout
from act_agent.evaluation import rollout_store as store


def test_checkpoint_pair_and_publication_recovery(tmp_path, monkeypatch):
    root = tmp_path / "output"
    model = tmp_path / "model.json"
    model.write_text(json.dumps({"model_hash": "test"}))
    (tmp_path / "artifacts").mkdir()
    monkeypatch.chdir(tmp_path)
    args = {"model_manifest": model, "output_dir": root, "count": 2}
    initialize = store.initialize

    def stop_before_model(*args):
        initialize(*args)
        raise InterruptedError

    monkeypatch.setattr(store, "initialize", stop_before_model)
    with pytest.raises(InterruptedError):
        rollout.run(**args)
    monkeypatch.setattr(store, "initialize", initialize)

    keys = [
        (m, rollout.make_task("development", i).task_id)
        for i in range(2)
        for m in ("B0", "B1", "B2")
    ]
    with closing(sqlite3.connect(root / "pairs.sqlite3")) as db, db:
        for model_id, task in keys:
            row = json.dumps({"model": model_id, "task_id": task})
            db.execute("INSERT INTO pairs VALUES (?,?,?,?)", (model_id, task, row, row))
    # Simulate interruption between publishing the immutable pair and updating consumer paths.
    expose = store.expose

    def stop_after_pointer(*args):
        raise InterruptedError

    monkeypatch.setattr(store, "expose", stop_after_pointer)
    with pytest.raises(InterruptedError):
        rollout.run(**args)
    first = store.current(root)
    monkeypatch.setattr(store, "expose", expose)
    receipt = rollout.run(**args)
    assert receipt["preflight"] is None
    assert first == store.current(root)
    for kind in ("episodes", "traces"):
        alias = root / (kind + ".jsonl")
        assert store.digest(alias) == receipt[kind + "_sha256"]
        assert [
            (r["model"], r["task_id"]) for r in map(json.loads, alias.read_text().splitlines())
        ] == keys
    outside = tmp_path / "artifacts/e09_baseline_manifest.json"
    expected = outside.read_bytes()
    assert rollout.run(**args) == receipt and outside.read_bytes() == expected


def test_import_only_identity_matched_pairs_and_rollback(tmp_path):
    episodes = [{"model": "B0", "task_id": key} for key in ("a", "b")]
    (tmp_path / "episodes.jsonl").write_text("".join(json.dumps(row) + "\n" for row in episodes))
    (tmp_path / "traces.jsonl").write_text(json.dumps(episodes[1]) + "\n")
    with closing(sqlite3.connect(tmp_path / "pairs.sqlite3")) as db:
        store.initialize(db, tmp_path, "identity")
        assert db.execute("SELECT model, task FROM pairs").fetchall() == [("B0", "b")]
        with pytest.raises(ValueError):
            store.initialize(db, tmp_path, "different")
        with pytest.raises(ValueError):
            store.publish(tmp_path, db, [("B0", "b"), ("B0", "missing")], {})
        assert store.current(tmp_path) is None
        assert not list((tmp_path / "generations").iterdir())
