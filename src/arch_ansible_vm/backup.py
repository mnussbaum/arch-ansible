"""Backing a home up with restic-backup to a USB stick plugged into the guest,
and restoring it."""

import json
import shlex
import subprocess
import time
from dataclasses import dataclass

from arch_ansible_vm.desktop import as_user
from arch_ansible_vm.qemu import plug_usb_disk
from arch_ansible_vm.sessions import recreate_disk

STICK_LABEL = "ci-backup"
# QEMU's ID for the stick's drive.
STICK_ID = "backup"
# Where restic-backup --device looks for the repo on the mounted stick.
REPO_SUBDIR = "restic-repo"
RESTIC_PASSWORD_COMMAND = "pass show restic_backup_password"

# Home-relative files seeded under included paths, which a restore brings back.
SEEDED = (
    "Documents/ci-seed/notes.txt",
    "Documents/ci-seed/nested/data.bin",
)
# Seeded under an included path but matching an exclude.
EXCLUDED = "Projects/ci-seed/node_modules/left-out.js"

_SEED_SCRIPT = f"""set -eu
cd ~
mkdir -p Documents/ci-seed/nested Projects/ci-seed/node_modules
printf 'seeded by CI\\n' > {SEEDED[0]}
head -c 1048576 /dev/urandom > {SEEDED[1]}
printf 'excluded\\n' > {EXCLUDED}
"""

DROP_IN_DIR = ".config/systemd/user/restic-backup.service.d"


@dataclass(frozen=True, kw_only=True)
class Snapshot:
    id: str
    tags: tuple[str, ...]


def user_gid(shell, user):
    _, out = shell.run(f"id -g {shlex.quote(user)}", check=True)

    return int(out.strip())


def make_backup_stick(path, size, uid, gid):
    """A blank ext4 image whose root `uid` owns, like a person's own stick."""
    recreate_disk(path, size)
    subprocess.run(
        [
            "mkfs.ext4",
            "-q",
            "-F",
            "-L",
            STICK_LABEL,
            "-E",
            f"root_owner={uid}:{gid}",
            str(path),
        ],
        check=True,
    )


def plug_backup_stick(vm, path, timeout=120):
    """Plug the stick in and wait for the session to mount it; returns its
    (device, mountpoint)."""
    plug_usb_disk(vm.monitor, path, STICK_ID)

    deadline = time.monotonic() + timeout
    while True:
        rc, out = vm.shell.run(
            f"dev=$(readlink -e /dev/disk/by-label/{STICK_LABEL})"
            ' && findmnt -no TARGET "$dev" && echo "$dev"',
            quiet=True,
        )
        if rc == 0 and len(out.splitlines()) == 2:
            mountpoint, device = out.splitlines()

            return device.strip(), mountpoint.strip()

        if time.monotonic() > deadline:
            _, state = vm.shell.run(
                "lsblk -f; journalctl -b --no-pager --user-unit=udiskie.service -n 30",
                quiet=True,
            )
            raise TimeoutError(
                f"the {STICK_LABEL} stick wasn't mounted {timeout}s after"
                f" plugging it in:\n{state}"
            )

        time.sleep(2)


def as_user_sh(user, script):
    """`script` run by sh in `user`'s home, as `user`."""
    return f"{as_user(user)} sh -c {shlex.quote(script)}"


def init_repo(shell, user, mountpoint):
    """Initialize the repo restic-backup --device expects on the stick, with
    the password from pass, as restic-backup's own hint says."""
    repo = shlex.quote(f"{mountpoint}/{REPO_SUBDIR}")
    shell.run(
        f"{as_user(user)} RESTIC_PASSWORD_COMMAND={shlex.quote(RESTIC_PASSWORD_COMMAND)}"
        f" restic init --repo {repo}",
        check=True,
    )


def seed_home(shell, user):
    """Write the seeded files; returns the hashes of the ones a restore brings
    back."""
    shell.run(as_user_sh(user, _SEED_SCRIPT), check=True)

    return file_hashes(shell, user, SEEDED)


def file_hashes(shell, user, paths):
    """The sha256 of each home-relative path in `paths` that exists."""
    quoted = " ".join(shlex.quote(p) for p in paths)
    _, out = shell.run(as_user_sh(user, f"cd ~ && sha256sum {quoted} 2>/dev/null"))

    hashes = {}
    for line in out.splitlines():
        digest, _, path = line.strip().partition("  ")
        if path:
            hashes[path] = digest

    return hashes


def back_up_with_the_service(shell, user, device, timeout=900):
    """Point restic-backup.service at the stick with a drop-in and start it;
    returns its result and its journal, with the credential server's."""
    drop_in = f"[Service]\nExecStart=\nExecStart=/usr/bin/restic-backup backup --device {device}\n"
    shell.run(
        as_user_sh(
            user,
            f"mkdir -p ~/{DROP_IN_DIR}"
            f" && printf %s {shlex.quote(drop_in)} > ~/{DROP_IN_DIR}/ci-device.conf",
        ),
        check=True,
    )
    shell.run(f"{as_user(user)} systemctl --user daemon-reload", check=True)
    shell.run(
        f"{as_user(user)} systemctl --user start restic-backup.service",
        timeout=timeout,
    )

    _, result = shell.run(
        f"{as_user(user)} systemctl --user show -P Result restic-backup.service",
        check=True,
    )
    _, journal = shell.run(
        "journalctl -b --no-pager -n 100 --user-unit=restic-backup.service"
        " --user-unit=pass-credential@restic_backup_password.service",
        quiet=True,
    )

    return result.strip(), journal


def snapshots(shell, user, device):
    _, out = shell.run(
        f"{as_user(user)} restic-backup snapshots --device {shlex.quote(device)}"
        " --json 2>/dev/null",
        timeout=300,
    )
    lines = [line for line in out.splitlines() if line.startswith("[")]
    if not lines:
        return ()

    return tuple(
        Snapshot(id=s["short_id"], tags=tuple(s.get("tags") or ()))
        for s in json.loads(lines[-1])
    )


def seeded_paths_in_snapshot(shell, user, mountpoint):
    """The paths under the seeded directories in the latest snapshot."""
    _, out = shell.run(
        f"{as_user(user)} RESTIC_PASSWORD_COMMAND={shlex.quote(RESTIC_PASSWORD_COMMAND)}"
        f" RESTIC_REPOSITORY={shlex.quote(f'{mountpoint}/{REPO_SUBDIR}')}"
        " restic ls latest 2>/dev/null | grep /ci-seed/",
        timeout=300,
    )

    return tuple(line.strip() for line in out.splitlines() if line.strip())


def restore_home(shell, user, device, timeout=900):
    """Run restic-backup restore from the stick in `user`'s home; returns its
    (exit code, output)."""
    return shell.run(
        as_user_sh(
            user, f"cd ~ && restic-backup restore --device {shlex.quote(device)}"
        ),
        timeout=timeout,
    )


def edit_file(shell, user, path):
    shell.run(
        as_user_sh(user, f"printf 'edited locally\\n' >> ~/{shlex.quote(path)}"),
        check=True,
    )
