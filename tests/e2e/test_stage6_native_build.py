"""Stage 6: bin/build-image builds the image natively on the medium's live
system, as its user, the way a person rebuilds from the recovery USB. The
install stages then install and boot what it built."""

import pytest

pytestmark = pytest.mark.native_build


def test_the_native_build_succeeds(native_build):
    assert native_build.build_rc == 0, native_build.build_log_tail


def test_it_builds_on_the_mediums_scratch_partition(native_build):
    assert native_build.scratch_label == "arch-scratch"
    assert native_build.scratch_disk == native_build.medium_disk
    assert native_build.output_owner == native_build.user


def test_it_signs_the_uki_with_the_ci_key(native_build):
    assert native_build.uki_verify_rc == 0, native_build.uki_verify_output
