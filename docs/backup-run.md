# A backup run

## One scheduled run

`crond` starts `borgmatic-start`, a small wrapper that runs borgmatic in the background and waits for it. Before borgmatic starts, the image checks [SSH host keys](ssh-host-keys.md); with `SSH_HOST_KEY_CHECK=fail` a problem ends the run with exit 78 and no hooks. borgmatic then works through the hooks and actions you configured. Which hooks run is entirely your borgmatic config: the shipped [`data/borgmatic.d/config.yaml`](../data/borgmatic.d/config.yaml) only echoes text, and the Docker stop/start scripts are examples you opt into ([hook scripts](../README.md#hook-scripts)).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/run-lifecycle-dark.svg">
  <img src="diagrams/run-lifecycle.svg" alt="Sequence diagram of one scheduled backup run. crond starts borgmatic-start, which runs borgmatic in the background. borgmatic stops labelled containers through the Docker socket, pings monitoring, dumps databases and creates the archive, then sends a finish ping or failure alerts, starts the containers again and returns its exit code." width="960">
</picture>

Optional parts are dashed. Steps 3, 4, 6 and 7 only happen if you configured them.

| Step | What happens | Evidence |
| :---: | --- | --- |
| 1 | `crond` runs the schedule. The default command is `borgmatic-start --stats -v 0 2>&1` | `svc-cron/run:75,91`, `svc-cron/run:138` |
| 2 | `borgmatic-start` starts `borgmatic "$@"` in the background and `wait`s for it | `root/usr/local/bin/borgmatic-start:66-68` |
| 3 | A `before: everything` hook runs `docker-stop.sh`, which stops every running container labelled `backup` (60 s per container) | `data/borgscripts/docker-stop.sh:29-30`, README "docker-stop.sh" |
| 4 | borgmatic sends the Healthchecks "start" ping. **Dotted: the order relative to step 3 is not shown by any file here** | README "Healthchecks.io", [upstream hook order](https://torsion.org/borgmatic/reference/configuration/command-hooks/#order-of-execution) |
| 5 | Database dumps (`postgresql_databases` and friends) and `borg create`, then prune and check as configured | README "Native database backup", [upstream backup your databases](https://torsion.org/borgmatic/how-to/backup-your-databases/) |
| 6 | On success: a finish ping, plus Apprise if `states` includes `finish` | README "Healthchecks.io" and "Notifications with Apprise" |
| 7 | On error: a fail ping and Apprise alerts, plus any `after: everything` hook with `states: [fail]` | README "Notifications with Apprise", `data/borgscripts/docker-start.sh:12-19` |
| 8 | `after: everything` with `states: [finish, fail]` runs `docker-start.sh`, which restarts the compose stack with `docker compose start` | `data/borgscripts/docker-start.sh:12-19,30` |
| 9 | borgmatic exits and `borgmatic-start` ends with borgmatic's exit status (and records the success time for `HEALTHCHECK_MAX_AGE`) | `root/usr/local/bin/borgmatic-start:66-83` |

Upstream owns the hook semantics: the [command hooks reference](https://torsion.org/borgmatic/reference/configuration/command-hooks/) lists the order of execution and the `states` filter, and [monitor your backups](https://torsion.org/borgmatic/how-to/monitor-your-backups/) and the [Healthchecks reference](https://torsion.org/borgmatic/reference/configuration/monitoring/healthchecks/) cover the pings.

### Where failure goes

- A failure during the backup (steps 5-7) sends the fail ping and runs `after` hooks whose `states` include `fail`. That is why the shipped example wires `docker-start.sh` to `[finish, fail]`: containers must not stay stopped after a failed backup.
- **A failing `before: everything` hook is different.** Upstream documents that errors in `everything` hooks "do not trigger error hooks or the fail state in monitoring hooks". `docker-stop.sh` runs with `set -euo pipefail` (`docker-stop.sh:26`), so if `docker container stop` fails, borgmatic errors but Healthchecks receives no fail ping. A missing success ping then has to be what alerts you. Whether the `after: everything` start hook still runs in that case is not shown by any file here; check upstream before relying on it.
- Soft failure: a `before` hook that exits 75 skips the run without raising an error (README "Soft failure for intermittent targets").

## What `docker stop` does

`docker stop` (or `docker compose down`, or a host shutdown) sends SIGTERM to the container's PID 1, which is s6-overlay's `/init`. s6 stops `svc-cron`, and since the 2026-12-12 change its `finish` script then signals `borgmatic-start` and holds shutdown until it has exited. `borgmatic-start` forwards the TERM to borgmatic and itself waits for borgmatic to exit, so a running backup can finish and release its repository lock. `stop_grace_period` is the deadline.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/stop-sequence-dark.svg">
  <img src="diagrams/stop-sequence.svg" alt="Sequence diagram of docker stop. Docker sends SIGTERM to s6-overlay, which stops cron. The cron finish script sends TERM to borgmatic-start and waits. borgmatic-start forwards it to borgmatic, which exits; borgmatic-start returns the exit status and s6 finishes shutdown. Docker only kills PID 1 itself if stop_grace_period runs out." width="960">
</picture>

| Step | What happens | Evidence |
| :---: | --- | --- |
| 1 | Docker sends SIGTERM to PID 1 and starts the `stop_grace_period` timer (`10m` in the example compose file) | `docker-compose.yml:54` |
| 2 | s6 stops `svc-cron`; `finish` logs `crond stopped by S6 shutdown (signal 15)` and keeps the container exit code | `svc-cron/finish:3-9` |
| 3 | If a `borgmatic-start` process is running, `finish` sends it TERM (`pkill`) and polls until it has gone. `timeout-down` and `timeout-finish` are `0`, so s6 imposes no time limit of its own | `svc-cron/finish:10-21`, `svc-cron/timeout-down`, `svc-cron/timeout-finish` |
| 4 | `borgmatic-start` forwards TERM to borgmatic | `borgmatic-start:10-16` |
| 5 | borgmatic releases its lock and exits. **Dotted: that is borgmatic and Borg behaviour, not shown by a file here** | README "Signal handling" |
| 6 | `borgmatic-start` waits again if its first `wait` was interrupted by the signal, then exits with borgmatic's status | `borgmatic-start:68-83` |
| 7 | `finish` sees no `borgmatic-start`, prints `borgmatic finished.` and exits 0, so shutdown completes | `svc-cron/finish:17-21` |
| 8 | Docker kills PID 1 itself when `stop_grace_period` runs out. **Dotted: Docker behaviour, see [`docker stop`](https://docs.docker.com/reference/cli/docker/container/stop/)** | `docker-compose.yml:54` |

### History: older images

Images built before 2026-12-12 behaved differently (see the `CHANGELOG.md` entry of that date). This was measured on the image before the fix: with a stand-in `borgmatic` script that trapped TERM and needed 2 s to finish, `docker stop -t 120` returned after 3.15 s and the stand-in was killed without seeing the signal; after the fix it returned after 5.17 s, with the stand-in finishing cleanly. One observation on one machine, not a benchmark. The cause was s6-overlay's default `S6_KILL_GRACETIME` of 3000 ms ([s6-overlay README](https://github.com/just-containers/s6-overlay#customizing-s6-overlay-behaviour)), because `crond`'s children are not supervised by s6. The fix does not change `S6_KILL_GRACETIME`: it makes `svc-cron/finish` wait for the backup instead. If you are on an older image, pull a newer one before relying on `stop_grace_period`.

An idle container still stops in about 3 s. A backup that outlasts `stop_grace_period` is killed by Docker, and Borg then leaves a stale lock; see [Secrets and restores](secrets-and-restores.md#restore-paths) for clearing it.

## Docker CLI support

`DOCKERCLI=true` installs `docker-cli` and `docker-cli-compose` at container start (`init-custom-packages/run:37-43`), and the version banner reports them (`svc-cron/run:24-30`). The CLI only works if you also mount `/var/run/docker.sock` (`docker-compose.yml:21-22`). Mounting that socket gives the container control of the host's Docker, so enable it only if you use the stop/start hooks.

Labelled containers are found by `docker ps -q -f label=backup` (`docker-stop.sh:21,29`). The start script runs `docker compose --project-directory "$COMPOSE_DIR" start`, which restarts only containers that already exist and does not recreate or pull (`docker-start.sh:8-10,30`). Without the CLI, the README shows talking to the socket API directly.

Using borgmatic's own hooks and variables is upstream behaviour; see [add preparation and cleanup steps](https://torsion.org/borgmatic/how-to/add-preparation-and-cleanup-steps-to-backups/).
