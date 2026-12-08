# Plan: Unattended server image

References:
- Credentials — `man systemd.system-credentials` (`firstboot.*`,
  `system.hostname`, `passwd.hashed-password.root`)
- sysupdate — `man sysupdate.d` (`Type=url-file`, `SHA256SUMS.gpg`),
  `man systemd-sysupdate`
- Boot assessment — `man systemd-bless-boot.service`,
  <https://systemd.io/AUTOMATIC_BOOT_ASSESSMENT/>
- Remote unlock — `man systemd-cryptsetup`, `man systemd-tty-ask-password-agent`;
  an SSH server (tinyssh or dropbear) added to `mkosi/mkosi.initrd.conf/`
- Firewall — [plan-firewall.md](plan-firewall.md)

Goal: the same build chain produces a machine that boots, unlocks, updates,
rolls back and reports failures with nobody at the console, no YubiKey touch
and no login session. Signing keys never live on it.

Today the image assumes a person at each of those steps:

| Step | What blocks it |
|---|---|
| First boot | `systemd-firstboot` prompts on the console; `luks-enroll-pkcs11.service` waits on the console for a YubiKey with `TimeoutStartSec=infinity`, ordered before `getty.target` |
| Reboot after a PCR 7 change | TPM unseal fails and the initrd falls back to the YubiKey prompt |
| Workloads | Homes are homed with YubiKey-only login; the user playbook runs from `/etc/zsh/zlogin`; user units run only in a session |
| Updates | `bin/update-system` builds and signs on the device, which needs the Secure Boot key from `pass`, i.e. GPG and the YubiKey |
| Image contents | sway, greetd, Wi-Fi, desktop roles; logind sleeps on lid close |
| Remote access | No `sshd`; no inbound firewall |
| Failures | Nobody sees the console |

## 1. A `server` mkosi profile

Being a server can't be detected from hardware, so it is a build-time choice,
like `full-disk-encryption`: `bin/build-image --server` adds a `server` mkosi
profile and sets an ansible var (`image_role: server`) for
`postinst-playbook.yml`. The profile carries the server's own image policy and
packages; roles tagged as desktop-only are skipped when `image_role` is
`server`.

```
mkosi/mkosi.profiles/server/
  mkosi.conf      packages (openssh, nftables), kernel cmdline
  mkosi.extra/    sshd config, server units, static .wants links
```

Dropped for servers: `sway`, `greeter`, `waybar`, `launcher`, `wallpaper`,
`gtk`, `qt`, `fonts`, `firefox`, `brightness`, `bluetooth`, `udiskie`, `media`, and the laptop parts of `power` (TLP,
`HandleLidSwitch=sleep`, suspend-then-hibernate, `hibernate-image-size`).
Wi-Fi credentials aren't baked; `25-primary.network` covers wired.

This is a second image, not a runtime switch, so it bends the "one image"
model. The alternative is to keep one image and gate desktop units on a
`ConditionCredential=` server credential; that ships a desktop on every server
and needs a condition on every desktop unit, so the profile is simpler.

## 2. Credential-driven first boot

`systemd-firstboot` already reads credentials before it prompts. Install
supplies, through `install-system` writing them to the target ESP's
`loader/credentials/` (or SMBIOS/`qemu -smbios` for VMs):

- `firstboot.locale`, `firstboot.timezone`
- `system.hostname`
- `passwd.hashed-password.root`, or no root password at all and
  `passwd.shell.root` locked, since access is by SSH key
- `ssh.authorized_keys.root` (systemd's tmpfiles picks this up), or the admin
  user's key, see section 4

The server profile replaces the `10-prompt-hostname.conf` drop-in with one that
drops `--prompt-*`, so a missing credential takes the default instead of
blocking.

`luks-enroll-pkcs11.service` gets `ConditionCredential=` or is masked in the
server profile. Two options for the YubiKey slot:

- Enroll it during install, while someone is at the machine, so it exists as
  the fallback for section 3.
- Don't enroll one; the recovery key is the fallback.

## 3. Disk unlock across reboots

TPM unseal (PCR 7 via pcrlock + signed initrd PCR 11 + root's PCR 15) already
needs no interaction. It fails only when measured boot legitimately changes:
firmware updates, Secure Boot changes. Then the initrd asks for the YubiKey.

Options, in order of cost:

1. **Accept a visit.** Do firmware updates in person with
   `pcrlock-secureboot-change`; everything else unlocks itself.
2. **Remote unlock.** sshd in the initrd on the wired NIC, accepting one key,
   with `systemd-tty-ask-password-agent` as its forced command. Adds a network
   stack and a host key to the initrd; the host key lives on the ESP
   unencrypted, so it only authenticates the server weakly.
3. **Network-bound unlock** (tang/clevis style). Not systemd-native and pulls
   in a non-systemd dependency; out of scope.

Start with 1 and add 2 if visits become a problem.

## 4. Workloads outside homed

Server state lives in system units with data on the root partition
(`/srv`, `/var/lib/<service>`), which root's LUKS already encrypts. No homed
home is created: the server profile ships no `home.create.*` credential, so
`systemd-homed-firstboot` does nothing, and the first-login playbook never
runs.

Admin access is a regular system user (`sysusers.d`, no password, SSH key
only, `wheel` with `sudo` by key via `pam_ssh_agent_auth` or plain NOPASSWD;
open question below), not a homed user, so it doesn't need a YubiKey to log
in.

Things that are user units on the laptop and are wanted on a server (Syncthing,
backups) get system-unit variants in the server profile, each with its own
`DynamicUser=` or service user and `StateDirectory=`. Secrets reach them the
same way host secrets do now: `host_secrets/<hostname>/` through
`pass-credential@`. That socket is served by `pass` and gpg-agent in a user
session, which a server doesn't have, so secret delivery needs its own design:
see open questions.

## 5. Updates pulled from a signed source

Keys stay on the workstation:

1. `bin/build-image --server` on the workstation, as today.
2. A new `bin/publish-update` uploads the split artifacts with a
   `SHA256SUMS` and a detached `SHA256SUMS.gpg` signed with the GPG key, to a
   static HTTP location (S3/B2 bucket or similar).
3. The server profile ships `sysupdate.d` transfers with `[Source]
   Type=url-file` pointing at it, alongside the existing `regular-file` ones,
   and the GPG public key as `/usr/lib/systemd/import-pubring.gpg`.
4. `systemd-sysupdate.timer` + `systemd-sysupdate-reboot.timer` (or a
   maintenance-window timer of our own) apply and reboot.

Two signatures then protect an update: the GPG manifest at download, and the
Secure Boot / verity signatures at boot.

Rollback already exists: the UKI transfer sets `TriesLeft=3`, and
`systemd-bless-boot` marks the entry good once `boot-complete.target` is
reached. By default that target is reached with almost nothing running, so the
server profile adds `Requires=`/`Before=boot-complete.target` from a health
check unit that requires the server's own services to be up (and, ideally, the
update source to be reachable, so a broken network config rolls back).

`bin/update-system` stays as the on-device path for workstations.

## 6. Remote access and exposure

- `sshd` enabled with a static link in the server profile
  (`/usr/lib/systemd/system/multi-user.target.wants/sshd.service`): key only,
  no root login, `AllowUsers` the admin user.
- SSH host keys generated on first boot into `/etc/ssh` (already writable);
  the fingerprints are printed at install so they can be recorded.
- [plan-firewall.md](plan-firewall.md) is a prerequisite, with a
  `/etc/nftables.d/sshd.nft` fragment opening 22, ideally only from the LAN or
  tailnet.

## 7. Failure reporting

No one reads the console, so:

- An `OnFailure=notify-failure@%n.service` drop-in for all system units
  (`/usr/lib/systemd/system/service.d/10-notify-failure.conf`), excluding the
  notifier itself, that sends to ntfy/email/Pushover.
- The health check from section 5 notifies when a boot fails to bless, from the
  boot that falls back.
- Backups and sysupdate report success on a schedule too, so silence counts as
  failure (a dead-man's switch such as healthchecks.io).

## 8. Recovery

The live USB still works but needs hands on the machine. Out-of-band access
(IPMI, or a KVM-over-IP device) makes the existing recovery and
`update-system --image` paths usable remotely; without it, recovery is a visit.
Boot counting covers the common case of a bad update.

## Verification

All in a VM from `bin/vm` before real hardware:

1. Install with credentials and no keyboard input: first boot reaches
   `multi-user.target` and `first-boot-complete.target` with nothing waiting
   on the console (`systemctl list-jobs` empty).
2. SSH in as the admin user with the key; password and root logins refused.
3. `systemctl list-units --failed` empty; no sway/greetd units present.
4. Publish an update, wait for the timer: the server reboots into the new
   version (`/usr/lib/os-release` `IMAGE_VERSION`).
5. Publish an update whose health check fails: three failed boots, fallback
   to the old slot, notification received.
6. Tamper with `SHA256SUMS`: sysupdate refuses the update.
7. Change the VM's Secure Boot state: the initrd falls back to the
   YubiKey/recovery prompt (and, with option 3.2, accepts it over SSH).
8. Kill a server unit: failure notification received.

## Decisions

- Server is a separate mkosi profile and image, not a runtime switch.
- Signing keys never on the server; updates are workstation-signed and pulled.
- Server workloads are system units with data on root, not in homed homes.
- First boot is credential-driven and never prompts.

## Open questions

1. Is the YubiKey enrolled on a server's LUKS at install (fallback unlock), or
   is the recovery key the only fallback?
2. Remote unlock (3.2) now, or accept visits for firmware updates?
3. Where do update artifacts live (B2 alongside backups, S3, something
   self-hosted), and who can write to it?
4. How do server services get secrets? The laptop path goes through `pass` and
   gpg-agent in a user session, which a server doesn't have. Candidates:
   `systemd-creds` encrypted to the host's TPM after install, pushed over SSH
   once; or a per-server GPG subkey on disk, which weakens the "GPG is the only
   root of trust" model.
5. Admin privilege escalation: NOPASSWD sudo for the key-only admin user, or
   `pam_ssh_agent_auth` so sudo needs the forwarded YubiKey-backed agent?
6. Which workloads is this for? That decides which user-unit roles (Syncthing,
   backups, postgres) need system-unit variants first.
7. Should the server image share version numbers with the workstation image,
   or have its own stream in the update source?
