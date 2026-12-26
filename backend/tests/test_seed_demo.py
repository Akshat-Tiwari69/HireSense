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


@pytest.fixture
def reset_guard(seed_demo, monkeypatch):
    """refuse_unsafe_reset() for a database named hiresense_dev, by environment."""
    def answer(query, params):
        return ("hiresense_dev",) if "current_database" in query else (3,)

    monkeypatch.setattr(seed_demo, "existing_row", answer)

    def guard(*, app_env, demo=False, confirmed=None):
        monkeypatch.setattr(seed_demo, "CONFIGURED_DEMO_MODE", demo)
        if app_env is None:
            monkeypatch.delenv("APP_ENV", raising=False)
        else:
            monkeypatch.setenv("APP_ENV", app_env)
        seed_demo.refuse_unsafe_reset(confirmed)

    return guard


def test_the_nightly_demo_reset_needs_no_confirmation(reset_guard):
    reset_guard(app_env="production", demo=True)


@pytest.mark.parametrize("app_env", ["production", "staging", "", None])
def test_reset_refuses_a_real_deployment_even_when_confirmed(reset_guard, app_env):
    with pytest.raises(SystemExit, match="this is not a demo"):
        reset_guard(app_env=app_env, confirmed="hiresense_dev")


@pytest.mark.parametrize("confirmed", [None, "hiresense"])
def test_reset_shows_what_it_would_delete_until_the_database_is_named(reset_guard, capsys, confirmed):
    with pytest.raises(SystemExit, match="--yes-delete-everything hiresense_dev"):
        reset_guard(app_env="development", confirmed=confirmed)
    assert "candidates" in capsys.readouterr().out

    reset_guard(app_env="development", confirmed="hiresense_dev")


def test_the_seeder_setting_demo_mode_does_not_unlock_its_own_reset(seed_demo):
    # The fixture's environment says DEMO_MODE=false; importing the module sets it to true.
    assert os.environ["DEMO_MODE"] == "true"
    assert seed_demo.CONFIGURED_DEMO_MODE is False


class _StaffCursor:
    def __init__(self, sectors):
        self.sectors = sectors
        self.inserted = []
        self._row = None

    def execute(self, query, params):
        if query.startswith("SELECT id FROM sectors"):
            self._row = (self.sectors[params[0]],) if params[0] in self.sectors else None
        else:
            assert query.startswith("INSERT INTO users")
            self.inserted.append(params)

    def fetchone(self):
        return self._row


def _staff_connection(monkeypatch, seed_demo, cursor):
    from contextlib import contextmanager

    class Connection:
        def cursor(self):
            return cursor

        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()

    monkeypatch.setattr(seed_demo, "db_connection", connection)


def test_demo_recruiter_works_in_the_engineering_sector(seed_demo, monkeypatch):
    cursor = _StaffCursor({"Engineering": 1})
    _staff_connection(monkeypatch, seed_demo, cursor)

    seed_demo.create_staff()

    accounts = {params[2]: params for params in cursor.inserted}
    assert set(accounts) == {"admin", "interviewer", "proctor", "recruiter"}
    assert accounts["recruiter"][0] == "demo.recruiter@hiresense.demo"
    assert accounts["recruiter"][4] == 1
    assert all(accounts[role][4] is None for role in ("admin", "interviewer", "proctor"))


def test_demo_staff_need_their_sector(seed_demo, monkeypatch):
    _staff_connection(monkeypatch, seed_demo, _StaffCursor({}))

    with pytest.raises(SystemExit, match="Engineering"):
        seed_demo.create_staff()


def _reset_connection(monkeypatch, seed_demo):
    """An empty database: the statements a reset runs, and its connection class."""
    from contextlib import contextmanager

    executed = []

    class Cursor:
        rowcount = 0

        def execute(self, query, params=None):
            executed.append((" ".join(str(query).split()), params))
            self.rowcount = 2 if query.startswith("DELETE") else 0

        @staticmethod
        def fetchall():
            return []

    class Connection:
        cursor_instance = Cursor()
        commits = 0

        def cursor(self):
            return self.cursor_instance

        def commit(self):
            Connection.commits += 1

    @contextmanager
    def connection():
        yield Connection()

    monkeypatch.setattr(seed_demo, "db_connection", connection)
    return executed, Connection


def test_a_reset_empties_the_trail_and_records_one_entry_saying_so(seed_demo, monkeypatch):
    executed, Connection = _reset_connection(monkeypatch, seed_demo)
    monkeypatch.setattr(seed_demo, "CONFIGURED_DEMO_MODE", True)

    seed_demo.reset()

    deletes = [sql for sql, _params in executed if sql.startswith("DELETE")]
    assert "DELETE FROM audit_log" in deletes
    (entry,) = [params for sql, params in executed if "INSERT INTO audit_log" in sql]
    # Made by the system (no staff user), after every delete, in the same commit.
    assert entry[0] is None and entry[2] == "demo_reset"
    assert [sql for sql, _params in executed][-1].startswith("INSERT INTO audit_log")
    deleted = __import__("json").loads(entry[5])["deleted_rows"]
    assert deleted["audit_log"] == 2 and deleted["demo_accounts"] == 2
    assert Connection.commits == 1


def _write_uploads(root):
    """Files no database row names: three the app stored, and two it never would."""
    name = "0f8fad5b-d9cb-469f-a165-70867728950e_{}"
    stored = [
        root / name.format("Old_Resume.docx"),
        root / "question_banks" / name.format("never_read.pdf"),
        root / "violations" / "violation_7_shot.png",
    ]
    foreign = [root / ".gitkeep", root / "notes.txt"]
    for path in stored + foreign:
        path.parent.mkdir(exist_ok=True)
        path.write_text("x")
    return stored, foreign


def test_a_demo_reset_removes_uploads_that_no_row_names(seed_demo, monkeypatch, tmp_path, capsys):
    stored, foreign = _write_uploads(tmp_path / "uploads")
    _reset_connection(monkeypatch, seed_demo)
    monkeypatch.setattr(seed_demo, "CONFIGURED_DEMO_MODE", True)

    seed_demo.reset()

    assert not any(path.exists() for path in stored)
    assert all(path.exists() for path in foreign)
    assert "3 uploaded files" in capsys.readouterr().out


def test_a_development_reset_leaves_uploads_that_no_row_names(seed_demo, monkeypatch, tmp_path):
    stored, foreign = _write_uploads(tmp_path / "uploads")
    _reset_connection(monkeypatch, seed_demo)
    monkeypatch.setattr(seed_demo, "refuse_unsafe_reset", lambda confirmed: None)

    seed_demo.reset()

    assert all(path.exists() for path in stored + foreign)
