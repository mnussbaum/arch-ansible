"""Building the image natively on the live medium, as its user: the repo and
the CI secrets go in through the share, and the build's output comes back out
through it."""

import shlex
import shutil
import subprocess
from pathlib import Path

from arch_ansible_vm.desktop import as_user_sh
from arch_ansible_vm.qemu import SHARE_MNT, SHARE_TAG

# In the share.
SHARED_REPO = "arch-ansible.git"
SHARED_SECRETS = "secrets"
BUILD_LOG = "native-build.log"
OUTPUT = "output"
# The files ARCH_ANSIBLE_SECRETS_DIR holds, from the CI identity.
SECRET_FILES = (
    "secureboot.key",
    "secureboot.crt",
    "home-recovery-key",
    "syncthing-device-seed",
)

# Where bin/build-image puts its caches and output on a live medium.
SCRATCH = "/run/arch-scratch"
SUDO_PROMPT = r"\[sudo\] password for [^:\n]*:"


def prepare_share(share, repo, identity):
    """Put a clone of `repo`'s branch and the identity's build secrets in the
    share, with an empty directory for the output."""
    share = Path(share)
    branch = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--bare",
            "--depth=1",
            "--branch",
            branch,
            f"file://{Path(repo).resolve()}",
            str(share / SHARED_REPO),
        ],
        check=True,
    )

    secrets = share / SHARED_SECRETS
    secrets.mkdir()
    for name in SECRET_FILES:
        shutil.copy2(Path(identity) / name, secrets / name)
    shutil.copytree(Path(identity) / "password-store", secrets / "password-store")
    (share / OUTPUT).mkdir()


def grow_disk(path, size):
    """Make the medium as big as `size`, as on a bigger stick, leaving a
    larger one alone."""
    subprocess.run(["truncate", "--size", f">{size}", str(path)], check=True)


def mount_share(shell):
    shell.run(
        f"mkdir -p {SHARE_MNT} && mount -t virtiofs {SHARE_TAG} {SHARE_MNT}",
        check=True,
    )


def give_user_secrets(shell, user, uid):
    """Copy the shared secrets, which only root can read, into a directory
    only `user` can; returns its path."""
    path = f"/run/user/{uid}/ci-secrets"
    quoted = shlex.quote(user)
    shell.run(
        f"install -d -m 700 -o {quoted} {path}"
        f" && cp -r {SHARE_MNT}/{SHARED_SECRETS}/. {path}/"
        f" && chown -R {quoted}: {path}",
        check=True,
    )

    return path


def clone_repo(shell, user):
    """Clone the shared repo into `user`'s home, as a person would on the
    live system. The share's files belong to another user, so git needs
    telling to trust it."""
    shell.run(
        as_user_sh(
            user,
            "git -c safe.directory='*' clone --quiet"
            f" {SHARE_MNT}/{SHARED_REPO} ~/arch-ansible",
        ),
        timeout=600,
        check=True,
    )


def build_as_user(shell, user, password, secrets, timeout):
    """Run bin/build-image as `user`, typing their password whenever sudo
    asks; returns its exit code. Its output goes to the share's log, since
    the serial line is too slow for it."""
    log = f"{SHARE_MNT}/{BUILD_LOG}"
    shell.run(f": > {log} && chown {shlex.quote(user)} {log}", check=True)
    script = (
        "cd ~/arch-ansible"
        f" && ARCH_ANSIBLE_SECRETS_DIR={secrets}"
        f" PASSWORD_STORE_DIR={secrets}/password-store"
        f" bin/build-image --test-token > {log} 2>&1"
    )
    rc, _ = shell.run_answering(
        as_user_sh(user, script), SUDO_PROMPT, password, timeout=timeout
    )

    return rc


def scratch_device(shell):
    """The partition label and parent disk of what's mounted at SCRATCH."""
    _, out = shell.run(
        f'src=$(findmnt -no SOURCE {SCRATCH}) && lsblk --nodeps -no PARTLABEL,PKNAME "${{src%%[*}}"'
    )
    fields = out.split()

    return (fields[0], fields[1]) if len(fields) == 2 else ("", "")


def medium_disk(shell):
    """The disk the running /usr comes from: the medium."""
    _, out = shell.run(
        'dm=$(basename "$(readlink -f /dev/mapper/usr)");'
        ' slave=$(command ls /sys/block/"$dm"/slaves | head -1);'
        ' lsblk --nodeps -no PKNAME "/dev/$slave"',
        check=True,
    )

    return out.strip()


def copy_output(shell, user, timeout=1800):
    """Copy the build's medium and UKI out to the share; returns the version
    built and the medium's owner."""
    output = f"{SCRATCH}/cache/mkosi/images/image"
    _, version = shell.run(
        f"cat ~{shlex.quote(user)}/arch-ansible/mkosi/mkosi.version", check=True
    )
    version = version.strip()
    medium = f"{output}/image_{version}_x86-64.raw"
    _, owner = shell.run(f"stat -c %U {medium}", check=True)
    shell.run(
        f"cp --sparse=always {medium} {output}/image_{version}_x86-64.efi"
        f" {SHARE_MNT}/{OUTPUT}/",
        timeout=timeout,
        check=True,
    )

    return version, owner.strip()


def verify_uki(uki, cert):
    """sbverify's (exit code, output) for `uki` against `cert`."""
    result = subprocess.run(
        ["sbverify", "--cert", str(cert), str(uki)],
        check=False,
        capture_output=True,
        text=True,
    )

    return result.returncode, result.stdout + result.stderr
