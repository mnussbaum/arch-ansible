# Syncthing devices

Syncthing's whole config is built into each image from the registry in
`ansible/group_vars/all/syncthing.yml`: the devices, the folders and who shares
each one. Editing that file is all adding or removing a device or folder takes.
Changes reach a machine with its next image update; changes made in the web UI
don't survive a restart.

A laptop's device ID derives from the `syncthing/device-seed` pass entry and its
hostname (`syncthing-identity`), so every laptop's ID is known before it's
installed and the registry carries none. Its first login with a YubiKey derives
its key into `~/.local/state/syncthing/`; reinstalling with the same hostname
gives the same ID.

## Adding a laptop

1. Add `<hostname>: {}` under `syncthing_devices` (with
   `organizations: [<name>]` for an organization laptop, which then shares
   only the `transfer` folder and none of the personal data). Commit and push.
2. Build images: the new machine's, and an update for every machine that shares
   folders with it.
3. Install the new machine ([install-machine.md](install-machine.md)), typing
   `<hostname>` at the first-boot hostname prompt. Run `bin/update-system` on
   the others and reboot.

## Adding a phone

Phones make their own keys in the app.

1. Install Syncthing-Fork and copy its device ID (Settings → Show device ID)
   into `<name>: { phone: true, id: <device ID> }`. Commit and push.
2. Update the personal machines.
3. In the app, add one laptop's device ID and accept the folders it offers:
   `camera` send-only; `identity`, `obsidian` and `transfer` send-receive. The
   app's own settings aren't managed from the repo.

## Removing a device

Delete its registry entry and update the other machines. A removed laptop's ID
still derives from the seed: if the machine was lost rather than retired,
rotate the seed, and every laptop gets a new ID on its next update and first
login.
