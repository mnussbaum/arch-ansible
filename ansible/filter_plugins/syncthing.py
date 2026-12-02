"""Resolve group_vars/all/syncthing.yml into one image's Syncthing config.

An image's class comes from its organizations: none makes it personal, any
makes it an organization device, which shares only the folders marked
all_organizations and none of the user's other data. The result lists the
folders that class gets, each with the IDs of every device that shares it, and
the devices those IDs belong to.
"""

import posixpath

from ansible.errors import AnsibleFilterError

DEFAULT_KEEP_VERSIONS = 30


def device_gets(device, folder):
    if device.get("phone"):
        return bool(folder.get("phones"))

    if not device.get("organizations"):
        return True

    return bool(folder.get("all_organizations"))


def device_id(name, device, derived_ids):
    if device.get("phone"):
        if not device.get("id"):
            raise AnsibleFilterError(f"phone {name} has no id in syncthing_devices")
        return device["id"]

    if name not in derived_ids:
        raise AnsibleFilterError(
            f"no derived Syncthing device ID for {name}; bin/build-image derives them"
        )

    return derived_ids[name]


def is_inside(inner, outer):
    return inner.startswith(outer.rstrip("/") + "/")


def ignores(folder_id, folders):
    path = folders[folder_id]["path"]
    nested = [
        "/" + posixpath.relpath(other["path"], path)
        for other_id, other in folders.items()
        if other_id != folder_id and is_inside(other["path"], path)
    ]

    return sorted(nested) + list(folders[folder_id].get("ignores", []))


def image_config(devices, folders, image_organizations, derived_ids):
    image = {"organizations": list(image_organizations)}
    image_folders = {
        folder_id: folder
        for folder_id, folder in folders.items()
        if device_gets(image, folder)
    }

    resolved_folders = []
    used_devices = {}
    for folder_id in sorted(image_folders):
        folder = image_folders[folder_id]
        peers = sorted(
            name for name, device in devices.items() if device_gets(device, folder)
        )
        for name in peers:
            used_devices[name] = device_id(name, devices[name], derived_ids)

        resolved_folders.append(
            {
                "id": folder_id,
                "path": folder["path"],
                "devices": [used_devices[name] for name in peers],
                "ignores": ignores(folder_id, image_folders),
                "keep_versions": folder.get("keep_versions", DEFAULT_KEEP_VERSIONS),
            }
        )

    resolved_devices = [
        {"name": name, "id": used_devices[name]} for name in sorted(used_devices)
    ]

    return {"folders": resolved_folders, "devices": resolved_devices}


def backup_paths(folders):
    """Home-relative paths of the folders restic backs up: every folder unless
    it sets backup: false, minus those inside another backed-up folder."""
    paths = [
        folder["path"] for folder in folders.values() if folder.get("backup", True)
    ]

    return [
        path for path in paths if not any(is_inside(path, other) for other in paths)
    ]


class FilterModule:
    def filters(self):
        return {
            "syncthing_image_config": image_config,
            "syncthing_backup_paths": backup_paths,
        }
