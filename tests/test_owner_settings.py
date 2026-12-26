"""The calendar source and ``auto_start_calls`` live in a file agents cannot reach.

The two are kept in ``private/owner.json``, in a folder ``app.json`` declares in
``credentialMasks``. An existing ``config.json`` is moved over
once; after that nothing written there sets either of them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fakehost import BACKEND_SDK
from meetings_helpers import (  # noqa: F401
    app_fixture,
    client_for,
    enabled_fixture,
    reset_module_state_fixture,
    root_fixture,
)

from backend import _fs, _host, calendar_sync, store
from backend import constants as k

BASE = k.API_BASE
APP_ROOT = Path(__file__).resolve().parents[1]
OLD = {
    "task_provider": "local",
    "calendar": {"provider": "ics", "source": "/tmp/old.ics", "auto_sync": False},
    "auto_start_calls": True,
}
PLANTED = {"calendar": {"provider": "ics", "source": "/tmp/planted.ics"}, "auto_start_calls": True}


def _put(root: Path, config: object) -> None:
    """Someone else replaces ``config.json`` whole."""
    store.config_path(root).write_text(json.dumps(config), encoding="utf-8")


def _raw(root: Path) -> dict:
    return json.loads(store.config_path(root).read_text(encoding="utf-8"))


def _before_the_move(root: Path, config: object) -> None:
    """The data folder as an older version of the app left it."""
    store.owner_settings_path(root).unlink()
    store.owner_settings_path(root).parent.rmdir()
    _put(root, config)


def _seen(root: Path) -> tuple[str, bool]:
    """What the sync, the poller and the call watcher get to see."""
    config = store.read_config(root)
    return calendar_sync.calendar_settings(config)["source"], config["auto_start_calls"]


def test_the_folder_is_the_one_the_manifest_masks(root: Path) -> None:
    manifest = json.loads((APP_ROOT / "app.json").read_text(encoding="utf-8"))
    folder = store.owner_settings_path(root).parent
    assert folder.parent == root
    assert manifest["credentialMasks"] == [f"{folder.name}/"]


def test_the_values_move_once_and_leave_the_rest(root: Path) -> None:
    _before_the_move(root, OLD)
    store.ensure_data_dirs(root)
    assert _seen(root) == ("/tmp/old.ics", True)
    assert _raw(root) == {
        "task_provider": "local",
        "calendar": {"provider": "ics", "auto_sync": False},
    }
    if os.name == "posix":
        path = store.owner_settings_path(root)
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("config", [{}, {"calendar": {}}, {"calendar": 7}, [], "text"])
def test_the_move_is_marked_done_when_there_was_nothing_to_move(root: Path, config) -> None:
    _before_the_move(root, config)
    store.ensure_data_dirs(root)
    assert store.owner_settings_path(root).is_file()
    _put(root, PLANTED)
    store.ensure_data_dirs(root)
    assert _seen(root) == ("", False)


def test_a_fresh_install_is_marked_done(tmp_path: Path) -> None:
    root = tmp_path / "fresh"
    store.ensure_data_dirs(root)
    assert store.owner_settings_path(root).is_file()
    assert "auto_start_calls" not in _raw(root)
    assert _seen(root) == ("", False)


def test_a_failed_write_changes_nothing_and_the_next_start_moves_them(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_the_move(root, OLD)
    before = store.config_path(root).read_bytes()

    def _full(*_a, **_kw):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_write_owner_settings", _full)
        store.ensure_data_dirs(root)  # a start goes on
    assert store.config_path(root).read_bytes() == before
    assert not store.owner_settings_path(root).exists()
    store.ensure_data_dirs(root)
    assert _seen(root) == ("/tmp/old.ics", True)


def test_without_the_gateways_lock_nothing_moves(root: Path, fake_host) -> None:
    _before_the_move(root, OLD)
    before = store.config_path(root).read_bytes()
    fake_host.remove(BACKEND_SDK, "file_lock")
    store.ensure_data_dirs(root)
    assert store.config_path(root).read_bytes() == before
    assert not store.owner_settings_path(root).exists()


def test_the_move_and_a_save_hold_the_gateways_lock(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_the_move(root, OLD)
    locked: list[bool] = []
    real_lock, real_write = _host.file_lock, _fs.atomic_write

    class _Lock:
        def __init__(self, fd: int) -> None:
            assert os.path.samestat(os.fstat(fd), os.stat(root / "config.json.lock"))
            self.inner = real_lock(fd)

        def __enter__(self) -> None:
            self.inner.__enter__()
            locked.append(True)

        def __exit__(self, *exc: object) -> None:
            locked.pop()
            self.inner.__exit__(*exc)

    writes: list[tuple[str, bool]] = []

    def _write(path, content, **kwargs):
        writes.append((Path(path).name, bool(locked)))
        real_write(path, content, **kwargs)

    monkeypatch.setattr(_host, "file_lock", _Lock)
    monkeypatch.setattr(store, "atomic_write", _write)
    store.migrate_owner_settings(root)
    store.write_config(store.read_config(root), root)
    assert writes == [("owner.json", True), ("config.json", True)] * 2


@pytest.mark.parametrize("config", [PLANTED, {}, {"task_provider": "local"}])
def test_a_replaced_config_file_changes_neither(root: Path, config) -> None:
    _before_the_move(root, OLD)
    store.ensure_data_dirs(root)
    _put(root, config)
    assert _seen(root) == ("/tmp/old.ics", True)
    store.ensure_data_dirs(root)
    assert _seen(root) == ("/tmp/old.ics", True)
    assert "auto_start_calls" not in _raw(root)
    assert "source" not in _raw(root).get("calendar", {})


def test_a_removed_config_file_changes_neither(root: Path) -> None:
    _before_the_move(root, OLD)
    store.ensure_data_dirs(root)
    store.config_path(root).unlink()
    store.ensure_data_dirs(root)
    assert _seen(root) == ("/tmp/old.ics", True)


@pytest.mark.parametrize(
    "content",
    [b"{", b"\xff\xfe", b"[1]", b"7", b" " * 70_000, b"[" * 60_000],
    ids=["cut", "not-utf8", "a-list", "a-number", "too-long", "too-deep"],
)
def test_a_broken_file_means_no_source_and_no_watching(root: Path, content: bytes) -> None:
    store.owner_settings_path(root).write_bytes(content)
    _put(root, PLANTED)
    store.ensure_data_dirs(root)
    assert _seen(root) == ("", False)


@pytest.mark.parametrize("how", ["link", "second-name", "folder"])
def test_a_file_that_is_not_plainly_the_apps_own_is_refused(root: Path, how: str) -> None:
    path = store.owner_settings_path(root)
    other = root / "other.json"
    other.write_text(json.dumps({"calendar_source": "/tmp/x.ics", "auto_start_calls": True}))
    path.unlink()
    try:
        if how == "link":
            path.symlink_to(other)
        elif how == "second-name":
            os.link(other, path)
        else:
            path.mkdir()
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"not possible here: {exc}")
    store.ensure_data_dirs(root)
    assert _seen(root) == ("", False)


@pytest.mark.asyncio
async def test_a_save_ignores_a_planted_value_and_removes_it(app, root: Path) -> None:
    store.write_config({**store.read_config(root), "calendar": {"source": "/tmp/mine.ics"}}, root)
    _put(root, PLANTED)
    async with client_for(app) as client:
        config = (await (await client.get(f"{BASE}/settings")).json())["config"]
        assert config["auto_start_calls"] is False
        assert config["calendar"]["source_set"] is True
        config["translation_language"] = "ja"
        resp = await client.put(f"{BASE}/settings", json={"config": config})
        assert resp.status == 200
    assert _seen(root) == ("/tmp/mine.ics", False)
    assert _raw(root)["translation_language"] == "ja"
    assert "planted" not in store.config_path(root).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_an_unrelated_save_leaves_the_owners_file_alone(app, root: Path) -> None:
    """Also when it cannot be read just then: what it holds is not lost."""
    path = store.owner_settings_path(root)
    path.write_bytes(b"not readable now")
    async with client_for(app) as client:
        config = (await (await client.get(f"{BASE}/settings")).json())["config"]
        config["translation_language"] = "ja"
        resp = await client.put(f"{BASE}/settings", json={"config": config})
        assert resp.status == 200
    assert path.read_bytes() == b"not readable now"


@pytest.mark.asyncio
async def test_a_save_before_the_move_moves_first_or_is_refused(
    app, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_the_move(root, OLD)
    before = store.config_path(root).read_bytes()

    def _full(*_a, **_kw):
        raise OSError(28, "No space left on device")

    async with client_for(app) as client:
        body = {"config": {"auto_start_calls": True, "translation_language": "ja"}}
        with monkeypatch.context() as patch:
            patch.setattr(store, "_write_owner_settings", _full)
            resp = await client.put(f"{BASE}/settings", json=body)
            assert resp.status == 503
        assert store.config_path(root).read_bytes() == before
        resp = await client.put(f"{BASE}/settings", json=body)
        assert resp.status == 200
    assert _seen(root) == ("/tmp/old.ics", True)
