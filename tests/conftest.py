import pytest

from prism.core.config import PrismConfig
from prism.core.session import Session
from prism.core.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "prism.sqlite")
    yield s
    s.close()


@pytest.fixture
def make_session(store, tmp_path):
    def _make(modules=None, task="", run_id="run1"):
        cfg = PrismConfig(db=store.path, modules=modules or {})
        return Session(run_id=run_id, store=store, config=cfg, workspace=str(tmp_path),
                       harness="test", _task_query=task)

    return _make
