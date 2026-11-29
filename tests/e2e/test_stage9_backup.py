"""Stage 9: restic-backup.service backs the home up to a USB stick, and a
fresh install restores it from there without touching local edits."""

import pytest

from arch_ansible_vm.backup import EXCLUDED, SEEDED

pytestmark = pytest.mark.backup


def test_the_backup_service_succeeds(backup):
    assert backup.service_result == "success", backup.service_journal


def test_the_backup_is_one_snapshot_tagged_with_user_and_host(backup):
    assert len(backup.snapshots) == 1, backup.service_journal
    assert {f"user={backup.user}", f"host={backup.host}"} <= set(
        backup.snapshots[0].tags
    )


def test_the_backup_skips_excluded_paths(backup):
    for path in SEEDED:
        assert any(p.endswith(f"/{path}") for p in backup.seeded_paths), path
    assert not any("node_modules" in p for p in backup.seeded_paths)
    assert not any(p.endswith(f"/{EXCLUDED}") for p in backup.seeded_paths)


def test_a_fresh_install_restores_the_seeded_files(backup, restore):
    assert restore.restore_rc == 0, restore.restore_output
    assert restore.restored == backup.seeded


def test_a_second_restore_leaves_a_locally_edited_file_alone(backup, restore):
    assert restore.edited_hash not in ("", backup.seeded[SEEDED[0]])
    assert restore.second_restore_rc == 0, restore.second_restore_output
    assert restore.hash_after_second_restore == restore.edited_hash
