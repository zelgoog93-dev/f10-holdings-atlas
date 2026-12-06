import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def launcher():
    path = Path(__file__).resolve().parents[1] / "scripts" / "launch_dashboard.py"
    spec = importlib.util.spec_from_file_location("q2_test_launcher", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_launcher_accepts_external_interpreter_and_independent_configs(tmp_path, launcher) -> None:
    paths = [tmp_path / name for name in ("python.exe", "q2.toml", "institution-q1.toml")]
    for path in paths:
        path.touch()
    launcher._require_files(paths[1], python=paths[0], institution_config=paths[2])
    with pytest.raises(FileNotFoundError):
        launcher._require_files(paths[1], python=tmp_path / "missing.exe", institution_config=paths[2])


def test_launcher_forwards_explicit_paths_without_changing_release_domains(tmp_path, monkeypatch, launcher) -> None:
    base, institution, interpreter = [tmp_path / name for name in
                                     ("q2.toml", "institution-q1.toml", "python.exe")]
    state = {"started": False}

    def start(environment, **kwargs):
        state.update(started=True, **kwargs)
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(launcher, "_require_files", lambda *args, **kwargs: None)
    monkeypatch.setattr(launcher, "_environment", lambda: {})
    monkeypatch.setattr(launcher, "_healthy", lambda url: state["started"])
    monkeypatch.setattr(launcher, "_start_service", start)
    monkeypatch.setattr(launcher.sys, "argv", ["launcher", "--release", "q2", "--config", str(base),
                                               "--institution-config", str(institution),
                                               "--python", str(interpreter), "--no-open"])
    assert launcher.main() == 0
    assert state["release_config"] == base.resolve()
    assert state["institution_config"] == institution
    assert state["python"] == interpreter


def test_explicit_stop_leaves_an_unverified_owner_untouched(tmp_path, monkeypatch, launcher) -> None:
    lock = tmp_path / "lock.json"
    lock.touch()
    monkeypatch.setattr(launcher, "_run_lock_path", lambda config: lock)
    monkeypatch.setattr(launcher, "_stop_registered_service", lambda path: False)
    monkeypatch.setattr(launcher.sys, "argv", ["launcher", "--stop-only"])
    assert launcher.main() == 1
