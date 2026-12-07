"""Boots the built medium and an installed disk once per session, recording
what each boot found. The tests assert on these records, so a failure names
the fact that was wrong while the VMs' serial logs and screendumps sit in the
VM run directory for the details.

The medium is $ARCH_ANSIBLE_CI_MEDIUM, else the newest one built for
$ARCH_ANSIBLE_ORGANIZATIONS. The session stage logs in with the identity it
was built with (bin/ci identity), at $ARCH_ANSIBLE_CI_IDENTITY, and needs a
medium built with --test-token. The update stage installs the medium, then
updates it to the newer build shared from $ARCH_ANSIBLE_CI_UPDATE, and skips
with $ARCH_ANSIBLE_CI_UPDATE_SKIP's reason when there's nothing to update from.
The backup stage backs the session stage's home up to a USB stick and restores
it on a second install of the medium. The recovery_guide stage runs the
recovery guide's steps on the machine itself, which stands in for the borrowed
computer, with loop devices for USB drives. The native_build stage builds the
image on the medium's live system as its user, leaving the output in the VM run
directory's native/output for the install stages, through
$ARCH_ANSIBLE_CI_MEDIUM.
"""

import functools
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from doc_commands import doc_command
from prompts import Answer, run_answering
from recovery import (
    SecretKeyPart,
    attach_loop,
    borrowed_checkout,
    detach_loop,
    make_test_key,
    otpauth_uris,
    paperkey_lines,
    pdf_lines,
    print_guide_command,
    read_root_key_usb,
    secret_key_parts,
    write_root_key_usb,
)

from arch_ansible_ci.identity import Manifest, export_gpg_secret_key, load_identity
from arch_ansible_vm.backup import (
    SEEDED,
    Snapshot,
    back_up_with_the_service,
    edit_file,
    file_hashes,
    init_repo,
    make_backup_stick,
    plug_backup_stick,
    restore_home,
    seed_home,
    seeded_paths_in_snapshot,
    snapshots,
    user_gid,
)
from arch_ansible_vm.checks import (
    EspLayout,
    Partition,
    SystemState,
    Tpm2Binding,
    esp_layout,
    failed_unit_journals,
    install_system,
    network_checks,
    partition_table,
    pending_password_prompts,
    system_state,
    tpm2_bindings,
    unit_state,
)
from arch_ansible_vm.dedupe import DedupeFacts, dedupe_home
from arch_ansible_vm.desktop import (
    FIREFOX,
    GHOSTTY,
    Home,
    Session,
    Window,
    as_user,
    home_facts,
    home_user,
    log_in,
    log_out,
    login_diagnostics,
    open_local_page,
    quiet_console_password_agents,
    restart_greeter,
    seed_software_token,
    sway_socket,
    user_uid,
    wait_for_play_recap,
    wait_for_windows,
    write_guest_file,
)
from arch_ansible_vm.disks import newest_medium, output_dir, selected_organizations
from arch_ansible_vm.native import (
    BUILD_LOG,
    OUTPUT,
    build_as_user,
    clone_repo,
    copy_output,
    give_user_secrets,
    grow_disk,
    medium_disk,
    mount_share,
    prepare_share,
    scratch_device,
    verify_uki,
)
from arch_ansible_vm.sessions import (
    boot_to_shell,
    default_cpus,
    disk_vm,
    installer_vm,
    live_vm,
    power_off,
    reboot,
    recreate_disk,
)
from arch_ansible_vm.update import (
    SHARED_BUILD,
    BootEntry,
    apply_update,
    boot_entries,
    install_unbootable_copy,
    os_release_version,
    remove_never_complete_unit,
    selected_entry,
    share_checkout,
    shared_build_version,
    uki_id,
    usr_partition_labels,
    version_of,
)

MEMORY = "8G"
TARGET_SIZE = "100G"
INSTALLER_BOOT_TIMEOUT = 600
INSTALL_TIMEOUT = 1800
# First boot provisions the whole disk: repart, LUKS, homed.
DISK_BOOT_TIMEOUT = 900
FIRST_LOGIN_TIMEOUT = 1800
# The software token's, standing in for the YubiKey's PIV PINs.
TOKEN_PIN = "123456"
TOKEN_SO_PIN = "12345678"
NVIM_DIR = "/var/tmp/ci-nvim"
NVIM_PACK = ".local/share/nvim/site/pack/core/opt"
BACKUP_STICK_SIZE = "1G"
# The live medium's size, as on a stick with room for a build's scratch.
LIVE_MEDIUM_SIZE = "100G"
NATIVE_MEMORY = "12G"
NATIVE_BUILD_TIMEOUT = 5 * 3600


@dataclass(frozen=True, kw_only=True)
class InstallerFacts:
    system: SystemState
    multi_user_target: str
    graphical_target: str
    installer_unit: str
    greetd: str
    install_rc: int
    install_output: str
    # Read only after a successful install.
    esp: EspLayout | None
    partitions: tuple[Partition, ...]


@dataclass(frozen=True, kw_only=True)
class BootFacts:
    system: SystemState
    graphical_target: str
    greetd: str
    password_prompts: tuple[str, ...]
    # Exit code of each of NETWORK_CHECKS.
    network: dict[str, int]
    root_bindings: tuple[Tpm2Binding, ...]
    swap_bindings: tuple[Tpm2Binding, ...]
    failed_unit_journals: str


@dataclass(frozen=True, kw_only=True)
class NvimFacts:
    errmsg: str
    messages: str
    plugins: tuple[str, ...]
    inactive_plugins: tuple[str, ...]
    # Language server names attached to each sample file, by its kind.
    lsp_clients: dict[str, tuple[str, ...]]
    fixed_script: str
    # How long the save that formats the script took, what conform logged
    # during it, and everything reported through vim.notify.
    save_ms: int
    conform_log: str
    notifications: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class SessionFacts:
    login: Session | None
    # The first-login playbook's PLAY RECAP counts, None if it never finished.
    first_login_recap: dict[str, int] | None
    home: Home
    canary: str
    windows: tuple[Window, ...]
    firefox_title: str
    user_failed_units: tuple[str, ...]
    nvim: NvimFacts
    dedupe: DedupeFacts


@dataclass(frozen=True, kw_only=True)
class ReloginFacts:
    with_home_password: Session | None
    with_token_pin: Session | None


def write_log_line(stream, msg):
    stream.write(str(msg).rstrip("\n") + "\n")
    stream.flush()


def collect_boot_facts(vm):
    sh = vm.shell
    system = system_state(sh)
    facts = BootFacts(
        system=system,
        graphical_target=unit_state(sh, "graphical.target"),
        greetd=unit_state(sh, "greetd.service"),
        password_prompts=pending_password_prompts(sh),
        network=network_checks(sh),
        root_bindings=tpm2_bindings(sh, "root-luks"),
        swap_bindings=tpm2_bindings(sh, "swap-luks"),
        failed_unit_journals=failed_unit_journals(sh) if system.failed_units else "",
    )
    power_off(vm)

    return facts


@pytest.fixture(scope="session")
def log():
    run_dir = output_dir() / "vm"
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "e2e.log").open("a") as stream:
        yield functools.partial(write_log_line, stream)


@pytest.fixture(scope="session")
def medium():
    if path := os.environ.get("ARCH_ANSIBLE_CI_MEDIUM"):
        return Path(path)

    return newest_medium(selected_organizations(None))


def blank_target(name):
    """A blank disk to install onto, with no firmware or TPM state left from
    an earlier run."""
    path = output_dir() / "vm" / f"{name}.raw"
    recreate_disk(path, TARGET_SIZE)
    Path(f"{path}.ovmf_vars.fd").unlink(missing_ok=True)
    shutil.rmtree(f"{path}.tpm", ignore_errors=True)

    return path


@pytest.fixture(scope="session")
def target():
    return blank_target("e2e-target")


def install(medium, target, log):
    log(f"==> installing {medium.name} onto {target}")
    with installer_vm(medium, target, log, MEMORY, default_cpus()) as vm:
        boot_to_shell(vm, INSTALLER_BOOT_TIMEOUT, log, entry="Installer")
        sh = vm.shell
        system = system_state(sh)
        multi_user_target = unit_state(sh, "multi-user.target")
        graphical_target = unit_state(sh, "graphical.target")
        installer_unit = unit_state(sh, "arch-install.service")
        greetd = unit_state(sh, "greetd.service")
        rc, out = install_system(sh, "/dev/vdb", INSTALL_TIMEOUT)
        installed = rc == 0
        facts = InstallerFacts(
            system=system,
            multi_user_target=multi_user_target,
            graphical_target=graphical_target,
            installer_unit=installer_unit,
            greetd=greetd,
            install_rc=rc,
            install_output=out,
            esp=esp_layout(sh, "/dev/vdb1") if installed else None,
            partitions=partition_table(sh, "/dev/vdb") if installed else (),
        )
        power_off(vm, timeout=120)

    return facts


@pytest.fixture(scope="session")
def installer(medium, target, log):
    return install(medium, target, log)


@pytest.fixture(scope="session")
def first_boot(installer, target, log):
    if installer.install_rc != 0:
        pytest.fail(f"nothing to boot, the install failed:\n{installer.install_output}")

    log(f"==> first boot of {target}")
    with disk_vm(target, log, MEMORY, default_cpus()) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)

        return collect_boot_facts(vm)


@pytest.fixture(scope="session")
def second_boot(first_boot, target, log):
    log(f"==> second boot of {target}")
    with disk_vm(target, log, MEMORY, default_cpus()) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)

        return collect_boot_facts(vm)


@pytest.fixture(scope="session")
def identity():
    path = os.environ.get("ARCH_ANSIBLE_CI_IDENTITY")
    if not path:
        pytest.fail(
            "set ARCH_ANSIBLE_CI_IDENTITY to the identity the medium was built with"
        )

    return Path(path)


@pytest.fixture(scope="session")
def manifest(identity) -> Manifest:
    return load_identity(identity)


def import_gpg_key(vm, user, identity):
    """Give `user` the GPG key the image's password store is encrypted to."""
    sh = vm.shell
    write_guest_file(sh, "/var/tmp/ci-gpg-key.asc", export_gpg_secret_key(identity))
    sh.run(f"chown {user} /var/tmp/ci-gpg-key.asc", check=True)
    sh.run(f"{as_user(user)} gpg --batch --import /var/tmp/ci-gpg-key.asc", check=True)
    sh.run("rm /var/tmp/ci-gpg-key.asc", check=True)


def read_pass_canary(vm, user, identity):
    sh = vm.shell
    import_gpg_key(vm, user, identity)
    _, canary = sh.run(f"{as_user(user)} pass show ci/canary")

    return canary.strip()


def user_failed_units(vm, user):
    _, out = vm.shell.run(
        f"systemctl --user --machine={user}@ list-units --state=failed --plain"
        " --no-legend",
        check=True,
    )

    return tuple(line.split()[0] for line in out.splitlines() if line.strip())


def check_nvim(vm, user):
    sh = vm.shell
    files = {
        "ansible.cfg": "[defaults]\n",
        "roles/demo/tasks/main.yml": (
            "# vim:ft=yaml.ansible:\n---\n- name: Say hello\n"
            "  ansible.builtin.debug:\n    msg: hello\n"
        ),
        "pyproject.toml": '[project]\nname = "demo"\nversion = "0"\n',
        "demo.py": 'print("hello")\n',
        "fix.sh": "#!/bin/bash\necho $1\n",
        "check.lua": (Path(__file__).parent / "nvim_check.lua").read_text(),
    }
    sh.run(f"rm -rf {NVIM_DIR} && mkdir -p {NVIM_DIR}/roles/demo/tasks", check=True)
    for name, content in files.items():
        write_guest_file(sh, f"{NVIM_DIR}/{name}", content)
    sh.run(f"chown -R {user} {NVIM_DIR}", check=True)
    # What vim.pack starts from: the plugins and lockfile homed seeded from skel.
    sh.run(
        f"ls /etc/skel/{NVIM_PACK} | wc -l; ls /home/{user}/{NVIM_PACK} | wc -l;"
        f" ls -l /home/{user}/.config/nvim",
    )
    nvim_rc, _ = sh.run(
        f"cd {NVIM_DIR} && timeout 300 {as_user(user)}"
        f" NVIM_CHECK_DIR={NVIM_DIR} NVIM_CHECK_OUT={NVIM_DIR}/result.json"
        f" nvim --headless -c 'luafile {NVIM_DIR}/check.lua'"
        f" </dev/null >{NVIM_DIR}/nvim.log 2>&1",
        timeout=360,
    )
    rc, out = sh.run(f"cat {NVIM_DIR}/result.json")
    if rc != 0:
        # Report it through the nvim tests alone, with what nvim printed.
        _, printed = sh.run(f"tail -c 4000 {NVIM_DIR}/nvim.log | tr -cd '[:print:]\\n'")
        return NvimFacts(
            errmsg=f"nvim wrote no results (exit {nvim_rc})",
            messages=printed,
            plugins=(),
            inactive_plugins=(),
            lsp_clients={"ansible": (), "python": ()},
            fixed_script="",
            save_ms=0,
            conform_log="",
            notifications=(),
        )

    found = json.loads(out)

    return NvimFacts(
        errmsg=found["errmsg"],
        # Errors a check step raised count as messages nvim printed.
        messages="\n".join([found["messages"], *(found["check_errors"] or ())]).strip(),
        plugins=tuple(found["plugins"] or ()),
        inactive_plugins=tuple(found["inactive_plugins"] or ()),
        lsp_clients={
            kind: tuple((found["lsp"] or {}).get(kind, {}).get("clients") or ())
            for kind in ("ansible", "python")
        },
        fixed_script=found["fixed_script"],
        save_ms=found.get("save_ms") or 0,
        conform_log=found.get("conform_log") or "",
        notifications=tuple(found.get("notifications") or ()),
    )


@dataclass(frozen=True, kw_only=True)
class FirstLogin:
    user: str
    login: Session
    # The first-login playbook's PLAY RECAP counts, None if it never finished.
    recap: dict[str, int] | None
    # The user's sway IPC socket.
    sock: str


def first_login(vm, password, log):
    """Seed the software token, then log in at greetd with the home's first
    password and let first login run."""
    sh = vm.shell
    user = home_user(sh)
    seed_software_token(sh, TOKEN_PIN, TOKEN_SO_PIN)
    quiet_console_password_agents(sh)

    login = log_in(vm, user, password)
    vm.screenshot("session-login")
    if login is None:
        diagnostics = login_diagnostics(vm)
        log(diagnostics)
        pytest.fail(f"no session for {user} after logging in at greetd\n{diagnostics}")

    uid = user_uid(sh, user)
    sock = sway_socket(sh, uid)
    recap, pane = wait_for_play_recap(
        vm, uid, sock, TOKEN_PIN, password, FIRST_LOGIN_TIMEOUT
    )
    (vm.run_dir / f"{vm.name}-first-login-pane.txt").write_text(pane)

    return FirstLogin(user=user, login=login, recap=recap, sock=sock)


@pytest.fixture(scope="session")
def logged_in(second_boot, target, identity, log):
    """A third boot of the installed disk, through first login. Yields the
    running VM for the re-login and back-up checks, then powers it off."""
    password = (identity / "home-recovery-key").read_text().strip()
    log(f"==> third boot of {target}: first login")
    with disk_vm(target, log, MEMORY, default_cpus(), usb=True) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)
        sh = vm.shell
        logged = first_login(vm, password, log)
        user, sock = logged.user, logged.sock
        windows = wait_for_windows(sh, sock, (GHOSTTY, FIREFOX))
        firefox_title = open_local_page(sh, sock)
        vm.screenshot("session-desktop")
        facts = SessionFacts(
            login=logged.login,
            first_login_recap=logged.recap,
            home=home_facts(sh, user),
            canary=read_pass_canary(vm, user, identity),
            windows=windows,
            firefox_title=firefox_title,
            user_failed_units=user_failed_units(vm, user),
            nvim=check_nvim(vm, user),
            dedupe=dedupe_home(sh, user),
        )

        yield vm, user, facts

        power_off(vm)


@pytest.fixture(scope="session")
def session(logged_in):
    return logged_in[2]


@pytest.fixture(scope="session")
def relogin(logged_in, identity, log):
    """Log out, then try the home's first password, then the token's PIN."""
    vm, user, _ = logged_in
    password = (identity / "home-recovery-key").read_text().strip()
    log(f"==> logging {user} out and in again")
    log_out(vm.shell, user)
    with_home_password = log_in(vm, user, password, attempts=1)
    vm.screenshot("relogin-home-password")

    with_token_pin = None
    if with_home_password is None:
        restart_greeter(vm.shell)
        with_token_pin = log_in(vm, user, TOKEN_PIN)
        vm.screenshot("relogin-token-pin")

    return ReloginFacts(
        with_home_password=with_home_password, with_token_pin=with_token_pin
    )


@dataclass(frozen=True, kw_only=True)
class BackupFacts:
    user: str
    host: str
    # sha256 of each of SEEDED, by its home-relative path.
    seeded: dict[str, str]
    service_result: str
    service_journal: str
    snapshots: tuple[Snapshot, ...]
    # The latest snapshot's paths under the seeded directories.
    seeded_paths: tuple[str, ...]
    # Two more backups the same day, each followed by a prune.
    later_results: tuple[str, str]
    snapshots_after_second: tuple[Snapshot, ...]
    snapshots_after_third: tuple[Snapshot, ...]


@dataclass(frozen=True, kw_only=True)
class RestoreFacts:
    restore_rc: int
    restore_output: str
    restored: dict[str, str]
    # SEEDED[0], edited after the first restore.
    edited_hash: str
    second_restore_rc: int
    second_restore_output: str
    hash_after_second_restore: str


def backup_stick():
    return output_dir() / "vm" / "e2e-backup.raw"


@pytest.fixture(scope="session")
def backup(logged_in, log):
    """Plug a blank stick into the logged-in VM, seed files in the home and
    back them up with restic-backup.service, pointed at the stick, then back up
    twice more."""
    vm, user, _ = logged_in
    sh = vm.shell
    stick = backup_stick()
    make_backup_stick(stick, BACKUP_STICK_SIZE, user_uid(sh, user), user_gid(sh, user))
    log(f"==> backing up {user}'s home to {stick}")
    device, mountpoint = plug_backup_stick(vm, stick)
    init_repo(sh, user, mountpoint)
    seeded = seed_home(sh, user)
    result, journal = back_up_with_the_service(sh, user, device)
    _, host = sh.run("hostname", check=True)
    first_snapshots = snapshots(sh, user, device)
    first_seeded_paths = seeded_paths_in_snapshot(sh, user, mountpoint)

    log("==> backing up twice more")
    second_result, _ = back_up_with_the_service(sh, user, device)
    snapshots_after_second = snapshots(sh, user, device)
    third_result, _ = back_up_with_the_service(sh, user, device)

    return BackupFacts(
        user=user,
        host=host.strip(),
        seeded=seeded,
        service_result=result,
        service_journal=journal,
        snapshots=first_snapshots,
        seeded_paths=first_seeded_paths,
        later_results=(second_result, third_result),
        snapshots_after_second=snapshots_after_second,
        snapshots_after_third=snapshots(sh, user, device),
    )


@pytest.fixture(scope="session")
def restore(backup, relogin, logged_in, medium, identity, log):
    """Install the medium on a second disk, log in, and restore the home from
    the back-up stick twice, editing a restored file in between.

    The logged-in VM is powered off first, since the runner has memory for one
    VM at a time. Requesting relogin makes the re-login checks, the last to
    use that VM, run before this whatever order the test modules run in.
    """
    power_off(logged_in[0])
    target = blank_target("e2e-restore")
    installed = install(medium, target, log)
    if installed.install_rc != 0:
        pytest.fail(f"the second install failed:\n{installed.install_output}")

    log(f"==> first boot of {target}")
    with disk_vm(target, log, MEMORY, default_cpus()) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)
        power_off(vm)

    password = (identity / "home-recovery-key").read_text().strip()
    log(f"==> second boot of {target}: first login and restore")
    with disk_vm(target, log, MEMORY, default_cpus(), usb=True) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)
        sh = vm.shell
        user = first_login(vm, password, log).user
        import_gpg_key(vm, user, identity)
        device, _ = plug_backup_stick(vm, backup_stick())

        restore_rc, restore_output = restore_home(sh, user, device)
        restored = file_hashes(sh, user, SEEDED)
        edit_file(sh, user, SEEDED[0])
        edited = file_hashes(sh, user, SEEDED[:1])
        second_rc, second_output = restore_home(sh, user, device)
        after = file_hashes(sh, user, SEEDED[:1])
        power_off(vm)

    return RestoreFacts(
        restore_rc=restore_rc,
        restore_output=restore_output,
        restored=restored,
        edited_hash=edited.get(SEEDED[0], ""),
        second_restore_rc=second_rc,
        second_restore_output=second_output,
        hash_after_second_restore=after.get(SEEDED[0], ""),
    )


@dataclass(frozen=True, kw_only=True)
class NativeBuildFacts:
    user: str
    build_rc: int
    build_log_tail: str
    scratch_label: str
    scratch_disk: str
    medium_disk: str
    # Read only after a successful build.
    version: str
    output_owner: str
    uki_verify_rc: int
    uki_verify_output: str


def native_share():
    return output_dir() / "native"


@pytest.fixture(scope="session")
def native_build(medium, identity, log):
    """Boot the medium's Live System, log in and let first login run, then
    build the image there as the live user from a clone of this checkout, and
    copy what it built out to the share."""
    share = native_share()
    shutil.rmtree(share, ignore_errors=True)
    share.mkdir(parents=True)
    prepare_share(share, Path(__file__).parents[2], identity)
    grow_disk(medium, LIVE_MEDIUM_SIZE)
    password = (identity / "home-recovery-key").read_text().strip()

    log(f"==> building natively on the live system of {medium.name}")
    with live_vm(medium, log, NATIVE_MEMORY, default_cpus(), share=share) as vm:
        boot_to_shell(vm, INSTALLER_BOOT_TIMEOUT, log, entry="Live System")
        sh = vm.shell
        user = first_login(vm, password, log).user
        mount_share(sh)
        secrets = give_user_secrets(sh, user, user_uid(sh, user))
        clone_repo(sh, user)
        build_rc = build_as_user(sh, user, password, secrets, NATIVE_BUILD_TIMEOUT)
        scratch_label, scratch_disk = scratch_device(sh)
        version, owner = copy_output(sh, user) if build_rc == 0 else ("", "")
        disk = medium_disk(sh)
        power_off(vm)

    uki_rc, uki_out = -1, "nothing was built"
    if version:
        uki_rc, uki_out = verify_uki(
            share / OUTPUT / f"image_{version}_x86-64.efi",
            identity / "secureboot.crt",
        )
    build_log = (share / BUILD_LOG).read_text(errors="replace")

    return NativeBuildFacts(
        user=user,
        build_rc=build_rc,
        build_log_tail=build_log[-5000:],
        scratch_label=scratch_label,
        scratch_disk=scratch_disk,
        medium_disk=disk,
        version=version,
        output_owner=owner,
        uki_verify_rc=uki_rc,
        uki_verify_output=uki_out,
    )


@dataclass(frozen=True, kw_only=True)
class UpdateFacts:
    old_version: str
    new_version: str
    update_rc: int
    update_output: str
    # Read after rebooting into the update.
    os_release_version: str
    usr_labels: tuple[str, ...]
    partitions: tuple[Partition, ...]
    system: SystemState
    password_prompts: tuple[str, ...]
    swap_unlock: str
    failed_unit_journals: str
    entries: tuple[BootEntry, ...]
    login: Session | None


@dataclass(frozen=True, kw_only=True)
class RollbackFacts:
    newer_id: str
    new_id: str
    # The entry sd-boot started on each boot after installing the newer one.
    selected: tuple[str, ...]
    entries: tuple[BootEntry, ...]


@pytest.fixture(scope="session")
def updated(request, log):
    """Install the previous image, first boot it, update it to the build shared
    at $ARCH_ANSIBLE_CI_UPDATE with update-system, and reboot into it. Yields
    the running VM for the rollback check, then powers it off."""
    if reason := os.environ.get("ARCH_ANSIBLE_CI_UPDATE_SKIP"):
        pytest.skip(reason)
    share = os.environ.get("ARCH_ANSIBLE_CI_UPDATE")
    if not share:
        pytest.fail(
            "set ARCH_ANSIBLE_CI_UPDATE to a directory holding the newer build"
            f" under {SHARED_BUILD}"
        )

    # Only once there's something to update: these need the medium.
    request.getfixturevalue("first_boot")
    medium = request.getfixturevalue("medium")
    target = request.getfixturevalue("target")
    identity = request.getfixturevalue("identity")
    old_version = version_of(medium.name)
    new_version = shared_build_version(share)
    share_checkout(share, Path(__file__).parents[2])
    password = (identity / "home-recovery-key").read_text().strip()
    log(f"==> updating {target} from {old_version} to {new_version}")
    with disk_vm(target, log, MEMORY, default_cpus(), share=share) as vm:
        boot_to_shell(vm, DISK_BOOT_TIMEOUT, log)
        sh = vm.shell
        update_rc, update_output = apply_update(sh)
        reboot(vm, DISK_BOOT_TIMEOUT, log)

        system = system_state(sh)
        quiet_console_password_agents(sh)
        facts = UpdateFacts(
            old_version=old_version,
            new_version=new_version,
            update_rc=update_rc,
            update_output=update_output,
            os_release_version=os_release_version(sh),
            usr_labels=usr_partition_labels(sh),
            partitions=partition_table(sh, "/dev/vda"),
            system=system,
            password_prompts=pending_password_prompts(sh),
            swap_unlock=unit_state(sh, "systemd-cryptsetup@swap.service"),
            failed_unit_journals=failed_unit_journals(sh)
            if system.failed_units
            else "",
            entries=boot_entries(sh),
            login=log_in(vm, home_user(sh), password),
        )
        vm.screenshot("update-login")

        yield vm, facts

        power_off(vm)


@pytest.fixture(scope="session")
def update(updated):
    return updated[1]


@pytest.fixture(scope="session")
def rollback(updated, log):
    """Install a newer entry whose boots never complete, boot four times, and
    record which entry each boot started."""
    vm, facts = updated
    sh = vm.shell
    newer = str(int(facts.new_version) + 1)
    log(f"==> installing {newer}, which never completes a boot")
    install_unbootable_copy(sh, facts.new_version, newer)
    selected = []
    for _ in range(4):
        reboot(vm, DISK_BOOT_TIMEOUT, log)
        selected.append(selected_entry(boot_entries(sh)))
    entries = boot_entries(sh)
    remove_never_complete_unit(sh)

    return RollbackFacts(
        newer_id=uki_id(newer),
        new_id=uki_id(facts.new_version),
        selected=tuple(selected),
        entries=entries,
    )


# --- the recovery guide, on a stock Ubuntu runner ---------------------------

ROOT_KEY_PASSPHRASE = "ci-old-root-key-usb-passphrase"
NEW_ROOT_KEY_PASSPHRASE = "ci-new-root-key-usb-passphrase"
# Room for the 64M image restore-primary-gpg-from-paper burns.
KEY_USB_SIZE = "128M"


@dataclass(frozen=True, kw_only=True)
class BorrowedComputer:
    setup_rc: int
    setup_output: str
    # The tools the guide uses that aren't on PATH after the setup.
    missing_tools: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Guide:
    rc: int
    output: str
    # The printed guide's text, a line per printed line.
    lines: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class PaperRestoreFacts:
    rc: int
    output: str
    # Of the key on the new root GPG key USB.
    fingerprint: str
    secret_parts: tuple[SecretKeyPart, ...]
    oath_accounts: str


@pytest.fixture(scope="session")
def recovery_dir():
    path = output_dir() / "recovery-guide"
    path.mkdir(parents=True, exist_ok=True)

    return path


@pytest.fixture(scope="session")
def borrowed_computer(recovery_dir):
    """Part 1: set-up-recovery-computer.md's Ubuntu line, run as written."""
    command = doc_command(
        "set-up-recovery-computer.md",
        "sudo apt install podman git gnupg scdaemon yubikey-manager pass paperkey"
        " pcscd cryptsetup",
        extra_args=["-y"],
    )
    setup = subprocess.run(
        ["bash", "-c", command],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    (recovery_dir / "setup.log").write_text(setup.stdout + setup.stderr)
    tools = ("gpg", "paperkey", "pass", "ykman", "cryptsetup", "podman", "git")
    missing = tuple(
        tool
        for tool in tools
        if subprocess.run(
            ["bash", "-c", f"command -v {tool}"], check=False, capture_output=True
        ).returncode
    )

    return BorrowedComputer(
        setup_rc=setup.returncode,
        setup_output=setup.stdout + setup.stderr,
        missing_tools=missing,
    )


@pytest.fixture(scope="session")
def test_key(tmp_path_factory):
    return make_test_key(tmp_path_factory.mktemp("test-key") / "gnupg")


@pytest.fixture(scope="session")
def checkout(tmp_path_factory, test_key):
    """The borrowed computer's clone of the repo, with the test key's public
    key."""
    return borrowed_checkout(
        Path(__file__).parents[2],
        tmp_path_factory.mktemp("borrowed") / "arch-ansible",
        test_key.public_key,
    )


@pytest.fixture(scope="session")
def root_key_usb(tmp_path_factory, test_key):
    """The root GPG key USB the guide was printed from, as create-gpg-key
    leaves one."""
    device = attach_loop(tmp_path_factory.mktemp("usb") / "root-key.img", KEY_USB_SIZE)
    write_root_key_usb(
        device,
        ROOT_KEY_PASSPHRASE,
        {
            "primary-key.asc": test_key.secret_key,
            "oath-accounts.txt": test_key.totp_uri + "\n",
        },
    )

    yield device

    detach_loop(device)


@pytest.fixture(scope="session")
def guide(borrowed_computer, checkout, root_key_usb, recovery_dir):
    """The guide printed from the root GPG key USB on the person's own
    computer, an Arch container here, read back as text."""
    pdf = recovery_dir / "recovery-guide.pdf"
    rc, out = run_answering(
        print_guide_command(checkout, recovery_dir, root_key_usb),
        [Answer(prompt=r"Enter passphrase for", reply=ROOT_KEY_PASSPHRASE + "\n")],
        cwd=checkout,
        log_path=recovery_dir / "generate.log",
        timeout=1200,
    )
    lines = pdf_lines(pdf) if rc == 0 else []
    (recovery_dir / "recovery-guide.txt").write_text("\n".join(lines))

    return Guide(rc=rc, output=out, lines=tuple(lines))


@pytest.fixture(scope="session")
def paper_restore(borrowed_computer, guide, checkout, tmp_path_factory, recovery_dir):
    """Part 2: gpg-paper-recovery.md's restore onto a blank USB, typing the
    printed private key lines and TOTP URIs, then the new USB's contents."""
    device = attach_loop(
        tmp_path_factory.mktemp("usb") / "new-root-key.img", KEY_USB_SIZE
    )
    command = doc_command(
        "gpg-paper-recovery.md",
        "bin/restore-primary-gpg-from-paper /dev/sdX",
        replace={"/dev/sdX": device},
    )
    typed_key = "".join(f"{line}\n" for line in paperkey_lines(guide.lines))
    typed_totps = "".join(f"{uri}\n" for uri in otpauth_uris(guide.lines))
    passphrase = NEW_ROOT_KEY_PASSPHRASE + "\n"
    rc, out = run_answering(
        command,
        [
            Answer(prompt=r'"Private key" section', reply=typed_key + "\x04"),
            Answer(
                prompt=r'"Critical TOTP accounts" section', reply=typed_totps + "\x04"
            ),
            Answer(prompt=r"Type 'yes' in capital letters", reply="YES\n"),
            Answer(prompt=r"Enter passphrase for", reply=passphrase),
            Answer(prompt=r"Verify passphrase", reply=passphrase),
            Answer(prompt=r"Enter passphrase for", reply=passphrase),
            Answer(prompt=r"Type the device path to continue", reply=f"{device}\n"),
        ],
        cwd=checkout,
        log_path=recovery_dir / "paper-restore.log",
        # Asked only when paperkey rejects what was typed, which a test can't fix.
        stop_at=r"press Enter to try again",
    )

    try:
        found = (
            read_root_key_usb(
                device,
                NEW_ROOT_KEY_PASSPHRASE,
                ("primary-key.asc", "oath-accounts.txt"),
            )
            if rc == 0
            else {}
        )
    finally:
        detach_loop(device)

    fingerprint, parts = "", ()
    if found.get("primary-key.asc"):
        fingerprint, parts = secret_key_parts(
            found["primary-key.asc"], tmp_path_factory.mktemp("restored") / "gnupg"
        )

    return PaperRestoreFacts(
        rc=rc,
        output=out,
        fingerprint=fingerprint,
        secret_parts=parts,
        oath_accounts=found.get("oath-accounts.txt", ""),
    )
