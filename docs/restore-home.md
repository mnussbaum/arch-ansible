# Restore a home from backup

Seeds a personal machine's home directory (aka user data) from the newest
restic backup snapshot in Backblaze, whichever machine made it. The machine
needs its own backup credentials first
([backup-credentials.md](backup-credentials.md)). Run this after the first
login, whether other machines are still syncing or every machine was lost:

```bash
restic-backup restore
```

The restore only adds files that are missing. It never deletes or overwrites
anything, so files Syncthing has already pulled from other machines, and work
done since, are left alone. A file deleted after the newest snapshot (at most
about a day old, since every personal machine backs up daily) comes back and
syncs out to the other machines; delete it again.

`restic-backup restore --help` lists options for restoring an older snapshot
or making paths match a snapshot exactly.
