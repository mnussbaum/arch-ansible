"""Stage 7: the recovery guide's steps for a borrowed computer, run as the docs
write them: set the computer up, then rebuild the GPG key from the printed
guide onto a new root GPG key USB."""

import pytest
from recovery import compact

pytestmark = pytest.mark.recovery_guide


def test_the_ubuntu_setup_line_installs(borrowed_computer):
    assert borrowed_computer.setup_rc == 0, borrowed_computer.setup_output
    assert borrowed_computer.missing_tools == ()


def test_the_printed_guide_holds_the_key_and_totp(guide, test_key):
    text = compact("\n".join(guide.lines))

    assert guide.rc == 0, guide.output
    assert test_key.fingerprint in text
    assert any(line.strip().startswith("1:") for line in guide.lines)
    assert test_key.totp_uri in text


def test_the_paper_restore_rebuilds_the_same_key(paper_restore, test_key):
    assert paper_restore.rc == 0, paper_restore.output
    assert paper_restore.fingerprint == test_key.fingerprint
    assert [p.kind for p in paper_restore.secret_parts] == ["sec", "ssb", "ssb", "ssb"]
    assert all(p.present for p in paper_restore.secret_parts)


def test_the_paper_restore_keeps_the_totp_accounts(paper_restore, test_key):
    assert paper_restore.oath_accounts.split() == [test_key.totp_uri]
