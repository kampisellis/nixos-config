# Homelab NixOS & Storage Safety Rules

Permanent operational boundaries for agents working in `/etc/nixos` or on `homelab`:

## NixOS Deploy & Bootloader
- Always run `just check` (and `just lint` / `just diff homelab`), then `just test homelab` before `just switch homelab`.
- Never run `bootctl` (`boot.loader.efi.canTouchEfiVariables = false` — Gigabyte B660M safeguard).
- Never read, print, or commit plaintext secrets or `/var/lib/secrets/*`.

## Web Radio (`muega.cc`)
- For any request to add, remove, or modify a station or station badge (e.g. `NEW`) on `muega.cc`, strictly and autonomously follow `~/Projects/radio-stack/docs/ADD_STATION.md` end-to-end (verification, commits/pushes, live `homelab` deploy, and live `curl` checks).
- Never modify `hosts/laptop/default.nix` during radio station provisioning.

## ZFS Storage, Snapshots & Protected Paths
- **72% ZFS capacity brake**: Stop non-essential writes and investigate if `tank` or `backup` reaches **72%** usage.
- **Snapshots**: Never delete ZFS `autosnap_*` snapshots. Create manual checkpoints on `tank` only; never modify `backup` snapshots directly.
- **Immich**: Never touch `/mnt/nas-data/Giannis/Apps/Immich`.
- **Ownership**: Never run `chown -R /mnt/nas-data`; keep NAS user/library files owned by `gkampisellis:users`.
- **Backups**: Never write to or modify the `gdrive:` rclone remote (`backup` nightly window `02:15–08:00`).

## Audio Library (`dj-sync`)
- Run all `dj-sync` commands, taggers, and `music_catalog.db` SQLite operations natively on `homelab` via SSH — never open SQLite DBs over SMB.
- Keep `Music/` (`_tools/crates_schema.json`) 100% synced with `music_catalog.db`; stage removals in `_Trash_Review/` before permanent deletion.
