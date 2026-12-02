# shellcheck shell=bash
# Syncthing device IDs for the image's config.
#
# Laptop identities derive from one seed in pass and the hostname
# (ansible/roles/syncthing/files/syncthing-identity), so every laptop's device
# ID is known before it's installed. The build derives the IDs of every laptop
# in ansible/group_vars/all/syncthing.yml into a vars file in the staged source
# tree; the image ships it with the rest of the tree, and the postinst passes it
# to the playbook (which runs from the checkout) as extra vars. The IDs are public; the seed never enters the image.
SYNCTHING_PASS_SEED="syncthing/device-seed"

materialize_syncthing_device_ids() {
  # Write $ARCH_ANSIBLE_SRCTREE/ansible/group_vars/all/syncthing_device_ids.json.
  # Like the Secure Boot key, a seed that's missing or fails to decrypt is a
  # hard error: a build with another seed would ship IDs no real peer has.
  : "${ARCH_ANSIBLE_SRCTREE:?source bin/_cache_common.sh before _syncthing_common.sh}"
  : "${PASSWORD_STORE_DIR:=$HOME/.local/share/password-store}"

  local laptops seed ids
  laptops=$(python3 -c \
    "import yaml;print(' '.join(k for k, v in yaml.safe_load(open('ansible/group_vars/all/syncthing.yml'))['syncthing_devices'].items() if not (v or {}).get('phone')))")

  # Already decrypted elsewhere (the disaster-recovery container, container/dr-entrypoint).
  if [[ -n "${ARCH_ANSIBLE_SECRETS_DIR:-}" ]]; then
    if [[ ! -s "$ARCH_ANSIBLE_SECRETS_DIR/syncthing-device-seed" ]]; then
      echo "ERROR: $ARCH_ANSIBLE_SECRETS_DIR/syncthing-device-seed is missing or empty." >&2
      return 1
    fi
    seed=$(cat "$ARCH_ANSIBLE_SECRETS_DIR/syncthing-device-seed")
  elif [[ ! -f "$PASSWORD_STORE_DIR/$SYNCTHING_PASS_SEED.gpg" ]]; then
    echo "ERROR: $SYNCTHING_PASS_SEED not found in pass." >&2
    echo "  PASSWORD_STORE_DIR=$PASSWORD_STORE_DIR" >&2
    return 1
  elif ! seed=$(pass show "$SYNCTHING_PASS_SEED"); then
    echo "ERROR: $SYNCTHING_PASS_SEED exists in pass but failed to decrypt." >&2
    echo "  Is the YubiKey inserted and the GPG agent unlocked?" >&2
    echo "  PASSWORD_STORE_DIR=$PASSWORD_STORE_DIR" >&2
    return 1
  fi

  # shellcheck disable=SC2086 # one word per hostname
  ids=$(printf '%s\n' "$seed" \
    | python3 -I ansible/roles/syncthing/files/syncthing-identity device-ids $laptops)
  printf '{"syncthing_device_ids": %s}\n' "$ids" \
    > "$ARCH_ANSIBLE_SRCTREE/ansible/group_vars/all/syncthing_device_ids.json"
}
