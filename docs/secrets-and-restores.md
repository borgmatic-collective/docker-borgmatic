# Secrets and restores

## Two secret-file mechanisms

The image has two ways to read a secret from a file. Both are handled by the `init-envfile` oneshot (`init-envfile/run`), the first service to start, so the value exists before init scripts, `crond`, `docker exec` sessions or a one-shot command can look for it.

| | `FILE__NAME=/path` | `BORG_NAME_FILE=/path` (also `YOUR_*`) |
| --- | --- | --- |
| Applies to | Any variable name | Variables starting `BORG` or `YOUR` whose name ends in `_FILE` |
| Writes the value to | `/run/s6/container_environment/NAME` | `/run/s6/container_environment/BORG_NAME` |
| Removes the pointer variable | Yes (`FILE__NAME`) | Yes (`BORG_NAME_FILE`) |
| Visible to init scripts, `crond` and scheduled backups | Yes | Yes |
| Visible to `docker exec <c> /command/with-contenv ...` | Yes | Yes |
| Visible to the command of `docker run IMAGE <command>` | Yes (`Dockerfile:49`, `S6_CMD_ARG0=/command/with-contenv`) | Yes |
| Overwrites an existing variable | Yes | Yes, and logs a note |
| Missing or empty file | Warning, skipped | Error logged, variable left as it was |

History: before 2026-12-12 `BORG_*_FILE` was expanded by `svc-cron` and reached only `crond`; a later change published it to `with-contenv`, but a one-shot `docker run IMAGE borgmatic ...` could still start before it ran. Both forms now run in `init-envfile`, and `S6_CMD_WAIT_FOR_SERVICES=1` (`Dockerfile:47`) makes s6 start the command only after the init services are up, so that gap is closed.

`DEBUG_SECRETS=true` logs, for each of `BORG_PASSPHRASE`, `BORG_PASSPHRASE_FILE`, `YOUR_PASSPHRASE` and `YOUR_PASSPHRASE_FILE`, whether it is set and how many characters it has, before and after expansion. It never logs the value.

Upstream borgmatic has its own credential mechanisms (container secrets, systemd credentials, KeePassXC and others). See [provide your passwords](https://torsion.org/borgmatic/how-to/provide-your-passwords/) and the [KeePassXC credential reference](https://torsion.org/borgmatic/reference/configuration/credentials/keepassxc/). This image adds a KeePassXC shim as an optional init script (`data/borgscripts/init-keepassxc-cli.sh`), because the real `keepassxc` package pulls in Qt.

## Restore paths

Restores run in the separate `borgmaticrestore` service from [`docker-compose.restore.yml`](../docker-compose.restore.yml), not in the scheduled container. A table fits better than a diagram here: the three paths differ by privilege and command, not by sequence.

| Need | Command | Service needs | Evidence |
| --- | --- | --- | --- |
| Restore known paths | `docker compose -f docker-compose.yml -f docker-compose.restore.yml run --rm borgmaticrestore borgmatic extract --archive latest --path mnt/source/... --destination /mnt/restore` | `/mnt/restore` mount (`BORG_RESTORE`). **No FUSE** | README "Extract (no FUSE)", `docker-compose.restore.yml:12` |
| Browse an archive, copy selectively | Open a shell in `borgmaticrestore`, then `borgmatic mount --archive latest --mount-point /tmp/restore`, copy, `borgmatic umount` | `cap_add: SYS_ADMIN`, `/dev/fuse`, `apparmor:unconfined`, `label:disable` | README "Browse an archive (FUSE)", `docker-compose.restore.yml:17-23,29` |
| Clear a stale lock | `borg break-lock /mnt/borg-repository` | The repository mount only | README "Stale lock", `docker-compose.restore.yml:11` |
| Restore a database dump | `borgmatic restore`, not `extract` | The database reachable from the container | README "Extract (no FUSE)", [`restore` action](https://torsion.org/borgmatic/reference/command-line/actions/restore/) |

Details that are specific to the container:

- Archive names include the hostname by default, so `--archive latest` only finds archives made under the same hostname. The restore service sets `hostname: borgmatic` to match the main service (`docker-compose.restore.yml:9`); the main service does the same (`docker-compose.yml:8`).
- The restore service sets `CRON=false` so it never schedules backups (`docker-compose.restore.yml:28`). `command: /bin/bash` makes `run` open a shell (`docker-compose.restore.yml:29`).
- Mount archives somewhere other than `/mnt/restore` (the README uses `/tmp/restore`), because `/mnt/restore` is already the bind-mounted destination.
- A stale lock is what an interrupted backup leaves behind. Stopping the container with a backup still running longer than `stop_grace_period` is one way that happens, see [what `docker stop` does](backup-run.md#what-docker-stop-does). borgmatic also has a `break-lock` action ([reference](https://torsion.org/borgmatic/reference/command-line/actions/break-lock/)); break a lock only when you are sure no backup is running.

For how extraction works, how to extract single files and what the flags mean, use the upstream [extract a backup](https://torsion.org/borgmatic/how-to/extract-a-backup/) guide and [inspect your backups](https://torsion.org/borgmatic/how-to/inspect-your-backups/) for listing and mounting.
