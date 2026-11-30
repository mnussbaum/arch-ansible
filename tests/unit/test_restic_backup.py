import importlib.machinery
import importlib.util
import pathlib
import stat
from dataclasses import dataclass

import pytest

SCRIPT = pathlib.Path(__file__).parents[2] / "ansible/roles/backup/files/restic-backup"


@dataclass(frozen=True, kw_only=True)
class FakePass:
    """A `pass` on PATH that logs each call and prints the entry's value from
    a file named after it."""

    log: pathlib.Path
    entries: pathlib.Path

    def set(self, name, value):
        entry = self.entries / name
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(value + "\n")

    @property
    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def script():
    # No .py extension, so load it by path.
    loader = importlib.machinery.SourceFileLoader("restic_backup", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    return module


@pytest.fixture
def creds_dir(tmp_path, monkeypatch):
    path = tmp_path / "credentials"
    path.mkdir()
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(path))

    return path


@pytest.fixture
def fake_pass(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = FakePass(log=tmp_path / "pass.log", entries=tmp_path / "entries")
    pass_bin = bin_dir / "pass"
    pass_bin.write_text(
        f'#!/bin/sh\necho "$*" >> "{fake.log}"\ncat "{fake.entries}/$2"\n'
    )
    pass_bin.chmod(pass_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    return fake


def test_under_systemd_a_credential_is_its_file_without_the_newline(script, creds_dir):
    (creds_dir / "restic_backup_password").write_text("hunter2\n")

    assert script.credential("restic_backup_password") == "hunter2"


@pytest.mark.parametrize("contents", ["", None], ids=["empty", "missing"])
def test_under_systemd_an_unusable_credential_exits_naming_it_without_running_pass(
    script, creds_dir, fake_pass, contents
):
    if contents is not None:
        (creds_dir / "restic_backblaze_key").write_text(contents)

    with pytest.raises(SystemExit) as exc:
        script.credential("restic_backblaze_key")

    assert "restic_backblaze_key" in str(exc.value)
    assert "pass-credential" in str(exc.value)
    assert not fake_pass.calls


def test_outside_systemd_a_credential_comes_from_pass(script, fake_pass, monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    fake_pass.set("restic_backup_password", "hunter2")

    assert script.credential("restic_backup_password") == "hunter2"
    assert fake_pass.calls == ["show restic_backup_password"]
