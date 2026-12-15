"""The demo reset must only ever delete entries that live inside the upload root."""

import importlib
import os
import sys
from pathlib import Path

import pytest

DATABASE_DIR = Path(__file__).resolve().parents[2] / "database"


@pytest.fixture
def seed_demo(monkeypatch, tmp_path):
    # Importing the seeder sets DEMO_MODE; monkeypatch restores the environment afterwards.
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("BACKGROUND_TASKS_ENABLED", "")
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path / "uploads"))
    (tmp_path / "uploads").mkdir()
    monkeypatch.syspath_prepend(str(DATABASE_DIR))
    sys.modules.pop("seed_demo", None)
    return importlib.import_module("seed_demo")


def test_upload_entry_only_accepts_paths_inside_the_upload_root(seed_demo, tmp_path):
    root = (tmp_path / "uploads").resolve()
    outside = tmp_path / "elsewhere.docx"

    assert seed_demo.upload_entry(str(root / "resume.docx")) == root / "resume.docx"
    assert seed_demo.upload_entry("resume.docx") == root / "resume.docx"
    assert seed_demo.upload_entry("/uploads/violations/shot.png") == root / "violations" / "shot.png"
    assert seed_demo.upload_entry(str(outside)) is None
    assert seed_demo.upload_entry("../escape.docx") is None
    assert seed_demo.upload_entry(None) is None


def test_upload_entry_judges_a_symlink_by_where_it_sits(seed_demo, tmp_path):
    root = (tmp_path / "uploads").resolve()
    (root / "real.docx").write_text("resume")
    link = tmp_path / "link.docx"
    try:
        os.symlink(root / "real.docx", link)
    except OSError:
        pytest.skip("symlinks are not available on this platform")

    assert seed_demo.upload_entry(str(link)) is None


def test_settle_tasks_runs_due_tasks_until_none_is_busy(seed_demo, monkeypatch):
    busy_counts = iter([2, 1, 0])
    runs = []
    monkeypatch.setattr(seed_demo, "run_pending_tasks", lambda: runs.append(1) or 0)
    monkeypatch.setattr(seed_demo, "existing_row", lambda query, params: (next(busy_counts),))
    monkeypatch.setattr(seed_demo.time, "sleep", lambda seconds: None)

    seed_demo.settle_tasks()

    assert len(runs) == 3  # it keeps draining while the app's worker finishes its tasks


def test_settle_tasks_gives_up_when_tasks_never_finish(seed_demo, monkeypatch):
    clock = iter(range(0, 1000, 100))
    monkeypatch.setattr(seed_demo, "run_pending_tasks", lambda: 0)
    monkeypatch.setattr(seed_demo, "existing_row", lambda query, params: (1,))
    monkeypatch.setattr(seed_demo.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(seed_demo.time, "monotonic", lambda: next(clock))

    with pytest.raises(SystemExit, match="did not finish"):
        seed_demo.settle_tasks(timeout=250)
