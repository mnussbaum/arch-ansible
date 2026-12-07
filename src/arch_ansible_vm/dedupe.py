"""Deduplicating the home's btrfs with btrfs-dedupe.service."""

from dataclasses import dataclass

from arch_ansible_vm.desktop import as_user, as_user_sh

# Home-relative directory holding two identical files in separate extents.
SEED_DIR = "ci-dedupe"
SEED_BYTES = 8 * 1024 * 1024

_SEED_SCRIPT = f"""set -eu
cd ~
mkdir -p {SEED_DIR}
head -c {SEED_BYTES} /dev/urandom > {SEED_DIR}/a
cp --reflink=never {SEED_DIR}/a {SEED_DIR}/b
sync
"""


@dataclass(frozen=True, kw_only=True)
class DedupeFacts:
    timer_enabled: str
    result: str
    journal: str
    # Bytes the seeded files share with each other, before and after a run.
    shared_before: int
    shared_after: int


def shared_bytes(shell, user):
    """The "Set shared" bytes of the seeded directory, from btrfs filesystem
    du."""
    _, out = shell.run(
        as_user_sh(user, f"btrfs filesystem du -s --raw ~/{SEED_DIR}"), check=True
    )
    _total, _exclusive, shared, _name = out.strip().splitlines()[-1].split(maxsplit=3)

    return int(shared)


def dedupe_home(shell, user, timeout=900):
    """Seed two identical files, run btrfs-dedupe.service, and report what it
    shared."""
    shell.run(as_user_sh(user, _SEED_SCRIPT), check=True)
    shared_before = shared_bytes(shell, user)

    _, enabled = shell.run(
        f"{as_user(user)} systemctl --user is-enabled btrfs-dedupe.timer"
    )
    shell.run(
        f"{as_user(user)} systemctl --user start btrfs-dedupe.service",
        timeout=timeout,
    )
    _, result = shell.run(
        f"{as_user(user)} systemctl --user show -P Result btrfs-dedupe.service",
        check=True,
    )
    _, journal = shell.run(
        f"{as_user(user)} journalctl --user --no-pager -n 50 -u btrfs-dedupe.service",
        quiet=True,
    )

    return DedupeFacts(
        timer_enabled=enabled.strip(),
        result=result.strip(),
        journal=journal,
        shared_before=shared_before,
        shared_after=shared_bytes(shell, user),
    )
