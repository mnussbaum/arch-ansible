"""The recovery guide's stand-ins: a throwaway GPG key on a root GPG key USB,
loop devices for USB drives, a copy of the repo for the borrowed computer's
clone, and the printed guide read back as text."""

import base64
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

TEST_UID = "arch-ansible CI recovery (throwaway) <ci@invalid>"
# A label the guide prints (CRITICAL_TOTPS in bin/_recovery_guide.py), with a
# random secret.
TOTP_LABEL = "GitHub:mnussbaum"
PUBKEY_FILE = "ansible/roles/gpg/files/gpg-pubkey.asc"
# Not the scripts' own mapper name, so the two never collide.
MAPPER = "ci-root-key-usb"

# Prints the guide on an Arch system standing in for the person's own
# computer, where the guide is generated, as a user with sudo, as there.
# DM_DISABLE_UDEV lets cryptsetup make its device nodes itself, since nothing
# runs udev in the container.
PRINTER_IMAGE = "docker.io/library/archlinux:latest"
PRINT_SCRIPT = """set -euo pipefail
pacman -Syu --noconfirm --needed \\
  gnupg paperkey cryptsetup qrencode python-markdown chromium sudo >/dev/null
useradd -m printer
cat > /etc/sudoers.d/printer <<'SUDOERS'
printer ALL=(ALL) NOPASSWD: ALL
Defaults env_keep += "DM_DISABLE_UDEV"
SUDOERS
cd /repo
exec runuser -u printer -- env DM_DISABLE_UDEV=1 \\
  bin/generate-gpg-recovery-guide "$1" /out/recovery-guide.pdf
"""

PAPERKEY_LINE = re.compile(r"^\s*\d+:\s")
HEX_CONTINUATION = re.compile(r"^[\s0-9A-Fa-f]+$")


@dataclass(frozen=True, kw_only=True)
class TestKey:
    fingerprint: str
    public_key: str
    secret_key: str
    totp_uri: str


@dataclass(frozen=True, kw_only=True)
class SecretKeyPart:
    # "sec" for the primary key, "ssb" for a subkey.
    kind: str
    # False for a stub whose secret lives elsewhere, e.g. on a card.
    present: bool


def gpg(gnupghome, *args, stdin=None):
    return subprocess.run(
        [
            "gpg",
            "--homedir",
            str(gnupghome),
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            *args,
        ],
        input=stdin,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def stop_agent(gnupghome):
    subprocess.run(
        ["gpgconf", "--kill", "all"],
        check=False,
        env=dict(os.environ, GNUPGHOME=str(gnupghome)),
    )


def first_fingerprint(colons):
    return next(
        line.split(":")[9] for line in colons.splitlines() if line.startswith("fpr:")
    )


def make_test_key(gnupghome):
    """A certify-only primary key with sign, encrypt and auth subkeys, shaped
    like the real one, and a TOTP account to go with it."""
    gnupghome = Path(gnupghome)
    gnupghome.mkdir(mode=0o700, parents=True, exist_ok=True)
    gpg(gnupghome, "--quick-gen-key", TEST_UID, "ed25519", "cert", "never")
    fingerprint = first_fingerprint(gpg(gnupghome, "--list-keys", "--with-colons"))
    # A year out: subkeys expiring within 30 days would take the renewal path.
    for algo, usage in (("ed25519", "sign"), ("cv25519", "encr"), ("ed25519", "auth")):
        gpg(gnupghome, "--quick-add-key", fingerprint, algo, usage, "1y")

    public_key = gpg(gnupghome, "--armor", "--export", fingerprint)
    secret_key = gpg(gnupghome, "--armor", "--export-secret-keys", fingerprint)
    stop_agent(gnupghome)
    totp_secret = base64.b32encode(secrets.token_bytes(10)).decode()

    return TestKey(
        fingerprint=fingerprint,
        public_key=public_key,
        secret_key=secret_key,
        totp_uri=f"otpauth://totp/{TOTP_LABEL}?secret={totp_secret}&issuer=GitHub",
    )


def secret_key_parts(secret_key, gnupghome):
    """The fingerprint and secret parts of an armored secret key."""
    gnupghome = Path(gnupghome)
    gnupghome.mkdir(mode=0o700, parents=True, exist_ok=True)
    gpg(gnupghome, "--import", stdin=secret_key)
    colons = gpg(gnupghome, "--list-secret-keys", "--with-colons")
    stop_agent(gnupghome)

    parts = tuple(
        SecretKeyPart(kind=fields[0], present=fields[14] != "#")
        for fields in (line.split(":") for line in colons.splitlines())
        if fields[0] in ("sec", "ssb")
    )

    return first_fingerprint(colons), parts


def sudo(*args, stdin=None):
    return subprocess.run(
        ["sudo", *args], input=stdin, check=True, capture_output=True, text=True
    ).stdout


def attach_loop(path, size):
    """A blank loop device backed by `path`, standing in for a USB drive."""
    path = Path(path)
    path.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", size, str(path)], check=True)

    return sudo("losetup", "--find", "--show", str(path)).strip()


def detach_loop(device):
    subprocess.run(["sudo", "losetup", "-d", device], check=False)


def write_root_key_usb(device, passphrase, files):
    """Make `device` a root GPG key USB, as create-gpg-key leaves one: LUKS
    over ext4 holding `files` (name -> text)."""
    sudo(
        "cryptsetup",
        "luksFormat",
        "--batch-mode",
        "--key-file",
        "-",
        device,
        stdin=passphrase,
    )
    sudo("cryptsetup", "open", "--key-file", "-", device, MAPPER, stdin=passphrase)
    mount = tempfile.mkdtemp()
    try:
        sudo("mkfs.ext4", "-q", f"/dev/mapper/{MAPPER}")
        sudo("mount", f"/dev/mapper/{MAPPER}", mount)
        for name, text in files.items():
            sudo("tee", f"{mount}/{name}", stdin=text)
    finally:
        subprocess.run(["sudo", "umount", mount], check=False)
        subprocess.run(["sudo", "cryptsetup", "close", MAPPER], check=False)
        os.rmdir(mount)


def read_root_key_usb(device, passphrase, names):
    """The text of each of `names` on a root GPG key USB, "" if missing."""
    sudo(
        "cryptsetup",
        "open",
        "--readonly",
        "--key-file",
        "-",
        device,
        MAPPER,
        stdin=passphrase,
    )
    mount = tempfile.mkdtemp()
    try:
        sudo("mount", "-o", "ro", f"/dev/mapper/{MAPPER}", mount)
        found = {}
        for name in names:
            result = subprocess.run(
                ["sudo", "cat", f"{mount}/{name}"],
                check=False,
                capture_output=True,
                text=True,
            )
            found[name] = result.stdout if result.returncode == 0 else ""
    finally:
        subprocess.run(["sudo", "umount", mount], check=False)
        subprocess.run(["sudo", "cryptsetup", "close", MAPPER], check=False)
        os.rmdir(mount)

    return found


def borrowed_checkout(repo, dest, public_key):
    """Copy the repo's files, leaving out ignored ones such as secrets, with
    the test key's public key in place of the real one, which the scripts read
    from a fixed path."""
    listed = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for name in filter(None, listed.split("\0")):
        src = Path(repo) / name
        if not os.path.lexists(src):
            continue

        dst = Path(dest) / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)

    (Path(dest) / PUBKEY_FILE).write_text(public_key)

    return Path(dest)


def pdf_lines(pdf):
    out = subprocess.run(
        ["pdftotext", str(pdf), "-"], check=True, capture_output=True, text=True
    ).stdout

    return out.splitlines()


def paperkey_lines(lines):
    """The guide's numbered private key lines, rejoined where the page
    wrapped them."""
    found = []
    for line in lines:
        if PAPERKEY_LINE.match(line):
            found.append(line.strip())
        elif found and line.strip() and HEX_CONTINUATION.match(line):
            found[-1] += " " + line.strip()
        elif found:
            break

    return found


def otpauth_uris(lines):
    """The guide's otpauth:// URIs, rejoined where the page wrapped them."""
    uris = []
    joining = False
    for line in lines:
        piece = line.strip()
        if piece.startswith("otpauth://"):
            uris.append(piece)
            joining = True
        elif joining and piece and " " not in piece:
            uris[-1] += piece
        else:
            joining = False

    return uris


def compact(text):
    return re.sub(r"\s+", "", text)


def print_guide_command(checkout, out_dir, device):
    """The command that prints the guide from the root GPG key USB at
    `device` into `out_dir`, in an Arch container."""
    Path(out_dir).chmod(0o777)

    return " ".join(
        [
            "docker run --rm --interactive --tty --privileged",
            "--volume /dev:/dev",
            f"--volume {shlex.quote(str(checkout))}:/repo:ro",
            f"--volume {shlex.quote(str(out_dir))}:/out",
            PRINTER_IMAGE,
            "bash -c",
            shlex.quote(PRINT_SCRIPT),
            "_",
            shlex.quote(device),
        ]
    )
