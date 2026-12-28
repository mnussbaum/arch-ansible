import os
import pathlib
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).parents[2] / "ansible/roles/sway/files/resumed-recently"
NOW = 1_700_000_000


@pytest.fixture
def resume_marker(tmp_path):
    return tmp_path / "last-resume"


@pytest.fixture
def exit_status(tmp_path, resume_marker):
    """Runs the script against the marker with the clock fixed at NOW."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_date = fake_bin / "date"
    fake_date.write_text(f"#!/bin/bash\necho {NOW}\n")
    fake_date.chmod(0o755)
    env = os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"}

    return lambda: (
        subprocess.run([SCRIPT, resume_marker], check=False, env=env).returncode
    )


def test_fails_when_never_resumed(exit_status):
    assert exit_status() == 1


@pytest.mark.parametrize(("seconds_since_resume", "expected"), [(59, 0), (60, 1)])
def test_succeeds_only_within_a_minute_of_resume(
    exit_status, resume_marker, seconds_since_resume, expected
):
    resumed_at = NOW - seconds_since_resume
    resume_marker.touch()
    os.utime(resume_marker, (resumed_at, resumed_at))

    assert exit_status() == expected
