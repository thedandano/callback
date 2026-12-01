import pytest

from callback.config import paths
from callback.graphs.apply.graph import get_apply_graph
from callback.graphs.profile.graph import get_profile_graph
from callback.repositories.storage import get_storage


@pytest.fixture(autouse=True)
def isolate_xdg_env(monkeypatch):
    """Delete every XDG override so an inherited value from a developer's real
    shell can never redirect a test at real data/state/config directories —
    e.g. a migration test moving/deleting a real legacy database instead of
    the disposable one it created for itself."""
    for var in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def isolate_server_db(tmp_path, monkeypatch):
    """Redirect SQLite DBs to tmp dir before server import."""
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    get_apply_graph.cache_clear()
    get_profile_graph.cache_clear()
    get_storage.cache_clear()

    yield

    get_apply_graph.cache_clear()
    get_profile_graph.cache_clear()
    get_storage.cache_clear()


@pytest.fixture(autouse=True)
def isolate_ledger(tmp_path, monkeypatch):
    """Point the global ledger at a throwaway file so no test touches the real one."""
    monkeypatch.setattr(paths, "ledger_path", lambda: tmp_path / "ledger.db")


@pytest.fixture
def decisions(monkeypatch):
    """Capture record_decision labels.

    Stands in for an open LangSmith span: every accepted label lands in the
    returned dict, exactly as it would land in the span's metadata.
    """
    # With tracing switched on in the shell, trace_node would run the real langsmith
    # traceable, which calls the function patched below and gets the fake.
    monkeypatch.delenv("CALLBACK_TRACE_BACKEND", raising=False)
    captured: dict[str, object] = {}

    class _FakeRunTree:
        name = "callback.apply.test"
        metadata = captured

    monkeypatch.setattr("langsmith.run_helpers.get_current_run_tree", lambda: _FakeRunTree())
    return captured


@pytest.fixture(autouse=True)
def isolate_runtime_files(tmp_path, monkeypatch):
    """Keep session DBs out of the real temp folder in every test."""
    monkeypatch.setattr(paths, "_temp_root", lambda: tmp_path / "tmp")
