import importlib.machinery
import importlib.util
import pathlib
import stat
import subprocess
import sys
from dataclasses import dataclass
from types import SimpleNamespace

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


@dataclass(frozen=True, kw_only=True)
class FakeBackupHost:
    """A home, restic-backup's config files and fake restic, btrfs and
    notify-send on PATH, logging their calls. Setting fail_restic to a restic
    subcommand makes that one fail."""

    restic_log: pathlib.Path
    notify_log: pathlib.Path
    fail_restic: pathlib.Path

    @property
    def restic_calls(self):
        log = self.restic_log
        return (
            [line.split() for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )

    @property
    def notifications(self):
        return self.notify_log.read_text() if self.notify_log.exists() else ""


FAKE_RESTIC = """#!/bin/sh
echo "$*" >> "{log}"
[ "$1" != "$(cat "{fail}" 2>/dev/null)" ]
"""

# Only what restic-backup runs: a "snapshot" copies the home without its
# .snapshots dir, so the snapshot isn't copied into itself.
FAKE_BTRFS = r"""#!/bin/sh
case "$1 $2" in
  "subvolume snapshot")
    mkdir -p "$5"
    find "$4" -mindepth 1 -maxdepth 1 ! -name .snapshots -exec cp -a {{}} "$5"/ \;
    ;;
  "subvolume delete") rm -rf "$3" ;;
esac
"""

FAKE_NOTIFY_SEND = """#!/bin/sh
echo "$*" >> "{log}"
"""


def write_executable(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def backup_host(script, tmp_path, creds_dir, monkeypatch):
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    (home / "Documents" / "notes.txt").write_text("notes\n")
    for name in (
        "restic_backup_password",
        "restic_backblaze_key_id",
        "restic_backblaze_key",
    ):
        (creds_dir / name).write_text("secret\n")

    config = tmp_path / "etc"
    config.mkdir()
    (config / "includes").write_text("Documents\n")
    (config / "excludes").write_text("")
    host = FakeBackupHost(
        restic_log=tmp_path / "restic.log",
        notify_log=tmp_path / "notify.log",
        fail_restic=tmp_path / "fail-restic",
    )
    monkeypatch.setattr(script, "INCLUDES_FILE", config / "includes")
    monkeypatch.setattr(script, "EXCLUDES_FILE", config / "excludes")

    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    write_executable(
        bin_dir / "restic",
        FAKE_RESTIC.format(log=host.restic_log, fail=host.fail_restic),
    )
    write_executable(bin_dir / "btrfs", FAKE_BTRFS.format())
    write_executable(
        bin_dir / "notify-send", FAKE_NOTIFY_SEND.format(log=host.notify_log)
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(script.socket, "gethostname", lambda: "bodie")
    monkeypatch.setattr(
        script.pwd, "getpwnam", lambda name: SimpleNamespace(pw_dir=str(home))
    )

    return host


def run_backup(script, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["restic-backup", "backup", "tester", *args])
    script.main()


def test_a_backup_then_forgets_prunes_and_checks_waiting_for_locks(
    script, backup_host, monkeypatch
):
    run_backup(script, monkeypatch)

    backup, forget, check = backup_host.restic_calls
    assert backup[:4] == ["backup", "--retry-lock", "30m", "--compression"]
    assert backup[-1].endswith("/.snapshots/restic-current/Documents")
    assert forget == [
        "forget",
        "--prune",
        "--retry-lock",
        "30m",
        "--group-by",
        "host",
        "--keep-daily",
        "7",
        "--keep-weekly",
        "8",
        "--keep-monthly",
        "24",
        "--keep-yearly",
        "unlimited",
    ]
    assert check == ["check", "--retry-lock", "30m"]
    assert "Backup complete" in backup_host.notifications


def test_a_partial_backup_doesnt_prune(script, backup_host, monkeypatch):
    run_backup(script, monkeypatch, "--directory", "Documents")

    assert [call[0] for call in backup_host.restic_calls] == ["backup"]


@pytest.mark.parametrize("failing", ["forget", "check"])
def test_a_failed_prune_or_check_fails_the_backup_and_notifies(
    script, backup_host, monkeypatch, failing
):
    backup_host.fail_restic.write_text(failing)

    with pytest.raises(subprocess.CalledProcessError):
        run_backup(script, monkeypatch)

    assert backup_host.restic_calls[0][0] == "backup"
    assert "Backup failed" in backup_host.notifications
