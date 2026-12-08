# Plan: Inbound firewall and network surface reduction

References:
- nftables — `man nft`, <https://wiki.archlinux.org/title/Nftables>
- resolved — `man resolved.conf` (`LLMNR=`, `MulticastDNS=`)
- Unit network sandboxing — `man systemd.resource-control` (`IPAddressDeny=`),
  `man systemd.exec` (`RestrictAddressFamilies=`, `PrivateNetwork=`)
- Syncthing ports — <https://docs.syncthing.net/users/firewall.html>

Goal: on any network, nothing reachable from outside except what's deliberately
opened, and services that need no network can't open sockets.

Today nothing filters inbound traffic. Reachable on all interfaces: Syncthing
(22000/tcp+udp, 21027/udp) and resolved's LLMNR (5355) and mDNS (5353).

## 1. Default-drop inbound nftables ruleset

A new `firewall` role (matching how other features ship a preset):

```
ansible/roles/firewall/
  files/nftables.conf      -> /etc/nftables.conf
  files/80-firewall.preset -> /usr/lib/systemd/system-preset/  (enable nftables.service)
  tasks/main.yml
```

Add `nftables` to the package list in `mkosi/mkosi.conf`. Arch's
`nftables.service` loads `/etc/nftables.conf`; the package's default file is
replaced.

Ruleset:

```nft
#!/usr/bin/nft -f
# Own table only; never `flush ruleset`, which would wipe the tables tailscaled
# and podman manage when nftables.service restarts after them.
table inet filter
delete table inet filter

table inet filter {
  chain input {
    type filter hook input priority filter; policy drop;

    ct state established,related accept
    ct state invalid drop
    iifname "lo" accept

    # IPv6 doesn't work without neighbor discovery, RAs and PMTU.
    icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert,
                  packet-too-big, destination-unreachable, time-exceeded,
                  parameter-problem } accept
    icmp type { destination-unreachable, time-exceeded, parameter-problem } accept
    icmp type echo-request limit rate 5/second accept
    icmpv6 type echo-request limit rate 5/second accept

    # DHCP renewals arrive on the client ports (discovery uses raw sockets).
    udp dport 68 accept
    ip6 saddr fe80::/10 udp dport 546 accept

    # Syncthing sync and LAN discovery, on every network: peers are
    # authenticated by device ID.
    tcp dport 22000 accept
    udp dport { 21027, 22000 } accept
  }
}

# Other roles append input rules here.
include "/etc/nftables.d/*.nft"
```

No `forward` or `output` chains: the laptop doesn't route, and tailscale and
podman manage their own forwarding. Rootless podman's published ports are
served by pasta on the host, so they become local-only, which is what we want.

The role creates `/etc/nftables.d/`. A wildcard include that matches nothing
isn't an error, so hosts without fragments load cleanly.

### Tailscale fragment (`parallel` organization only)

Accepting in a second table wouldn't help: a drop in any base chain is final.
So the fragment appends to our chain instead. Ship
`ansible/roles/organizations/files/parallel/tailscale.nft` to
`/etc/nftables.d/tailscale.nft`:

```nft
# Tailscale peer-to-peer, and everything from the tailnet.
add rule inet filter input udp dport 41641 accept
add rule inet filter input iifname "tailscale0" accept
```

`iifname` matches by name at packet time, so the tailnet rule only applies
while `tailscale0` exists, i.e. while tailscale is up. The 41641 rule just
gives direct connections instead of DERP relays, and nothing listens there
when tailscale is down.

## 2. Turn off LLMNR (and maybe mDNS)

Add `mkosi/mkosi.extra/usr/lib/systemd/resolved.conf.d/10-no-multicast.conf`,
next to the existing `dns_servers.conf`:

```ini
[Resolve]
# Name resolution by local broadcast is spoofable on shared networks.
LLMNR=no
MulticastDNS=no
```

Firefox's own 5353 socket is for WebRTC mDNS candidates and isn't affected.

## 3. Restrict network access per unit

Most network-using things here are user units, and `IPAddressAllow=`/`Deny=`
needs BPF, which a user manager can't load. So use address-family
restrictions instead, which work in both:

| Unit | Kind | Change |
|---|---|---|
| `pass-credential@.service` | user | `RestrictAddressFamilies=AF_UNIX` (talks only to gpg-agent and its activation socket) |
| `pcscd-vsock-host.service` | system | `RestrictAddressFamilies=AF_UNIX AF_VSOCK`, `IPAddressDeny=any` |
| `ask-password-agent.service` | user | `RestrictAddressFamilies=AF_UNIX` if it only talks to the agent socket (to check) |

`restic-backup.service` and Syncthing need the general internet, so there's
nothing useful to restrict without pinning endpoints.

## Verification

1. `sudo nft -c -f ansible/roles/firewall/files/nftables.conf` on the host
   for syntax. Not a build-time `validate`: `nft -c` needs netlink, which the
   mkosi build sandbox doesn't grant.
2. In a VM built from the image: `nft list ruleset` shows our table alongside
   tailscale's; `ss -tulpn` no longer shows 5355/5353 from resolved.
3. From another host: `nmap -sS -sU -p 22,5353,5355,8384,21027,22000 <laptop>`
   shows only the Syncthing ports open.
4. On the laptop: DHCP lease renews, IPv6 gets an address, Syncthing connects
   directly (not via relay), Tailscale reaches peers directly
   (`tailscale ping` reports direct, not DERP).
5. `systemctl --user show pass-credential@restic_backup_password.service -p RestrictAddressFamilies`
   and a backup run still succeeds.

## Decisions

- Syncthing ports open on every network.
- mDNS and LLMNR off.
- Tailscale rules live only in the `parallel` organization role.
- Everything from `tailscale0` is trusted while tailscale is up.
- Rate-limited ping is answered.

## Open questions

1. `ask-password-agent.service`: confirm it only uses AF_UNIX before
   restricting it; otherwise leave it out.
2. `pcscd-vsock-host`'s socat may need `AF_NETLINK` or similar at startup;
   check in the VM and widen if it fails.
