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

## Failure handling and `STRICT_INIT`

Without `STRICT_INIT`, init problems are logged as `ERROR` lines and the container carries on, so scheduled backups still run when, say, a package mirror is down. With `STRICT_INIT=true` the container stops with exit code 1 instead, so an orchestrator notices:

- `apk add` for `DOCKERCLI` or `EXTRA_PKGS` fails after three attempts (before this change a failing `EXTRA_PKGS` left the container running with no `crond`, so no backup ever ran, and nothing said so)
- `CRON` or an `EXTRA_CRON` line has an invalid schedule, or `CRON_COMMAND` has several lines
- `DOCKERCLI` is set but the Docker CLI is missing
- a `*_FILE` or `FILE__*` secret points at a missing or empty file
- a `/custom-cont-init.d/*.sh` script exits non-zero

## Reviewed, no change

`S6_LOGGING=1`, `S6_VERBOSITY=0`, `S6_CMD_WAIT_FOR_SERVICES=1` and `S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0` stay as they are (`Dockerfile:43-50`): the zero maximum wait is what lets a slow `apk add` finish before a one-shot command runs. `S6_KILL_GRACETIME` keeps its default; see [what `docker stop` does](backup-run.md#what-docker-stop-does). `crond` keeps running with `CRON=false`: a one-shot command and the image health check expect it, and an idle `crond` costs nothing.
