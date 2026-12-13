# Environment options

Every variable this image reads. For Borg and borgmatic's own environment variables see the [Borg](https://borgbackup.readthedocs.io/) and [borgmatic](https://torsion.org/borgmatic/) documentation; they pass through unchanged.

**Booleans** (`DOCKERCLI`, `DEBUG_SECRETS`, `STRICT_INIT` and the other on/off options) are parsed by one function (`root/usr/local/lib/docker-borgmatic/common.sh`, `is_true`): `true`, `1`, `yes` or `on`, in any case, means on. Anything else, including unset and empty, means off. Exception: `CRON=false` is a schedule value, not a boolean, and only `false` (any case) disables.

| Variable | Read by | Behaviour |
| --- | --- | --- |
| `TZ` | `svc-cron/run` | Container time zone, default `Europe/London`. A name that is not in `/usr/share/zoneinfo` (and is not a POSIX string such as `CET-1CEST`) logs a warning and cron runs in UTC |
| `BORG_PASSPHRASE`, `BORG_PASSPHRASE_FILE`, `FILE__*` | `init-envfile/run` | See [Secrets and restores](secrets-and-restores.md). A missing file is logged; with `STRICT_INIT` it stops the container |
| `BORG_RSH` | Borg | Passed through unchanged; not validated |
| `CRON` | `svc-cron/run` | Schedule (five fields or an `@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly`, `@reboot` macro). `false` disables the default schedule. Empty counts as unset. An invalid value is logged as an error, because `crond` would silently ignore the line |
| `CRON_COMMAND` | `svc-cron/run` | Command for the `CRON` entry, default `borgmatic-start --stats -v 0 2>&1`. One line only. Ignored, with a warning, unless `CRON` is set |
| `EXTRA_CRON` | `svc-cron/run` | Extra crontab lines appended verbatim, also when `CRON=false`; each line's schedule is checked |
| `DOCKERCLI` | `init-custom-packages/run` | Boolean. Installs `docker-cli` and `docker-cli-compose` at every start (needs network) |
| `EXTRA_PKGS` | `init-custom-packages/run` | Space-separated Alpine packages, installed at every start. Entries starting with `-` are rejected |
| `DEBUG_SECRETS` | `init-envfile/run` | Boolean. Logs whether passphrase variables are set and their length, never the values |
| `STRICT_INIT` | `common.sh` | Boolean. Turns the logged errors below into a stop with exit code 1 |
| `HEALTHCHECK_MAX_AGE` | `healthcheck` | Seconds, or with a suffix `s`, `m`, `h`, `d` (`25h`). The image health check then also fails when no `borgmatic-start` run has succeeded within that time. Counted from container start until the first success. Off when unset |
| `BORGMATIC_LOCK` | `borgmatic-start` | Boolean. A run that finds another `borgmatic-start` still running logs a line and exits 75 instead of starting a second borgmatic. Per container: Borg's own repository lock still guards shared repositories |
| `CRON_JITTER` | `borgmatic-start` | Seconds. Sleeps a random 0 to N seconds before borgmatic starts. Skipped when stdin is a terminal (`docker exec -it`) |
| `NICE` | `borgmatic-start` | `nice` value for borgmatic, for example `10` |
| `IONICE` | `borgmatic-start` | `idle`, `best-effort[:0-7]` or `realtime[:0-7]`, using BusyBox `ionice` |

## Health check and "last success"

The image has a `HEALTHCHECK` (`Dockerfile:115-118`, script `root/usr/local/bin/healthcheck`): every 60 s it passes while `crond` runs. The five-minute start period covers package installs. With `HEALTHCHECK_MAX_AGE` it also fails when the last successful `borgmatic-start` run (a timestamp in `/root/.local/state/borgmatic/last-success`, on the state volume) is older than the limit. Any `borgmatic-start` invocation that exits 0 counts, including `list`; use one dedicated cron job per kind of work if that matters. A stale or absent container-wide health status only matters if something reads it (Compose `depends_on: condition: service_healthy`, autoheal tools, monitoring).

The shared option behaviours (lock, jitter, nice) only apply to commands that go through `borgmatic-start`, which is the default cron command. A one-shot `docker run IMAGE borgmatic ...` calls `borgmatic` directly and is unaffected. Variables are read from the container environment, so set them on the container, not with `docker exec -e`.

## Failure handling and `STRICT_INIT`

Without `STRICT_INIT`, init problems are logged as `ERROR` lines and the container carries on, so scheduled backups still run when, say, a package mirror is down. With `STRICT_INIT=true` the container stops with exit code 1 instead, so an orchestrator notices:

- `apk add` for `DOCKERCLI` or `EXTRA_PKGS` fails after three attempts (before this change a failing `EXTRA_PKGS` left the container running with no `crond`, so no backup ever ran, and nothing said so)
- `CRON` or an `EXTRA_CRON` line has an invalid schedule, or `CRON_COMMAND` has several lines
- `DOCKERCLI` is set but the Docker CLI is missing
- a `*_FILE` or `FILE__*` secret points at a missing or empty file
- a `/custom-cont-init.d/*.sh` script exits non-zero

## Reviewed, no change

`S6_LOGGING=1`, `S6_VERBOSITY=0`, `S6_CMD_WAIT_FOR_SERVICES=1` and `S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0` stay as they are (`Dockerfile:43-50`): the zero maximum wait is what lets a slow `apk add` finish before a one-shot command runs. `S6_KILL_GRACETIME` keeps its default; see [what `docker stop` does](backup-run.md#what-docker-stop-does). `crond` keeps running with `CRON=false`: a one-shot command and the image health check expect it, and an idle `crond` costs nothing.
