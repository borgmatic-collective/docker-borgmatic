# Change Log
All notable changes to this project will be documented in this file.
 
The format is based on [Keep a Changelog](http://keepachangelog.com/).

## Unreleased

### Changed

- A cron job that calls `borgmatic` now runs `borgmatic-start`, so `docker stop` handling, `HEALTHCHECK_MAX_AGE`, `BORGMATIC_LOCK`, `CRON_JITTER`, `NICE` and `IONICE` apply to it. A warning is logged, and any successful run of such a job, `list` or `check` included, now counts for `HEALTHCHECK_MAX_AGE`; `docker exec`, one-shot commands and calls by full path are unchanged.

### Added

- `STRICT_INIT` (boolean): a failed package install, invalid `CRON`/`EXTRA_CRON` schedule, missing secret file or failing custom init script stops the container with exit code 1. Off by default. See `docs/options.md`.
- SSH host key warnings: at startup and before every `borgmatic` run, a warning when strict host key checking is off for a remote repository, or when the server's host key does not match `known_hosts`. The container turns unhealthy until a later check passes (`SSH_HOST_KEY_HEALTHCHECK=false` to opt out), and `SSH_HOST_KEY_NOTIFY_URL` sends an Apprise message. Backups still run unless `SSH_HOST_KEY_CHECK=fail`. **Upgrading:** a container that has host key checking turned off now reports unhealthy. See `docs/ssh-host-keys.md`.
- Startup checks that only log: `TZ` not a known zone, `CRON_COMMAND` set without `CRON`, multi-line `CRON_COMMAND`, `EXTRA_CRON` lines without a valid schedule.
- `apk add` is tried three times before giving up.
- Image `HEALTHCHECK`: healthy while `crond` runs. Optional `HEALTHCHECK_MAX_AGE` (for example `25h`) also requires a successful `borgmatic-start` run within that time; the time is stored in `/root/.local/state/borgmatic/last-success`.
- `BORGMATIC_LOCK=true`: a `borgmatic-start` run exits 75 instead of overlapping a still-running one.
- `CRON_JITTER` (random delay in seconds), `NICE` and `IONICE` for borgmatic runs started by `borgmatic-start`.
- `INIT_REPO=true` (with `ENCRYPTION`, default `repokey-blake2`): `borgmatic repo-create` at startup. `BACKUP_ON_START=true`: one backup when the container starts.
- `borgmatic config validate` runs at startup and logs errors (on by default, log only; `VALIDATE_CONFIG=false` skips it). A warning appears when the hostname looks like a random container ID and the archive name will contain it.
- `GENERATE_SSH_KEY`, `SSH_KNOWN_HOSTS`, `SSH_KEYSCAN_HOSTS` (SSH helpers) and `EXTRA_PIP`.
- New init services `init-ssh` and `init-borgmatic`.
- `docs/guides.md`: Docker socket proxy with `DOCKER_HOST`, borgmatic's native monitoring hooks, an Apprise URL from the environment, and `lvm2`/`zfs` for borgmatic's snapshot support.
- CI: a test of the real `docker stop` path with a backup running.

### Changed

- Container stop/start examples use `before: configuration` / `after: configuration` with `when: [create]`, so `borgmatic repo-list` and other non-backup commands no longer restart containers. If you copied the old `everything` hooks, update your config: they also leave containers stopped when the stop hook fails.
- One boolean parser for every on/off option: `true`, `1`, `yes`, `on`, any case. `DOCKERCLI` used to accept only `true`, and `DEBUG_SECRETS` only `true` or `1`; both now accept the full set. Values that were off stay off.
- An empty `CRON=` (for example `CRON=${CRON}` in a compose file) is now treated as unset and gets the default schedule; it used to write an invalid crontab line.
- `CRON=false` is matched case-insensitively.

### Fixed

- `config.full.yaml.example` did not validate: `borg_remote_path` is now `remote_path`.
- A failing `EXTRA_PKGS` install (bad name, no network) used to leave the container running with no `crond`, so no backup ever ran. It is now logged as an error and cron starts (or, with `STRICT_INIT`, the container stops).
- An unavailable Docker CLI no longer breaks the version banner.
- Unquoted `$EXTRA_PKGS` in `svc-cron/run` (ShellCheck SC2086); CI no longer excludes SC2086.

## 2026-12-12

### Added

- `docs/`: pages on the image build and startup order, a scheduled backup run, `docker stop` behaviour, the two secret-file mechanisms and the restore paths, each with an evidence table naming the file and line behind every claim. Upstream behaviour links to https://torsion.org/borgmatic/ instead of repeating it.
- `docs/diagrams/`: three SVG diagrams with dark twins (backup run, `docker stop`, what the container touches).
- README: "How a backup run works" section embedding the run diagram and linking to `docs/`.

### Fixed (image)

- README trimmed under Docker Hub's 25,000-byte description limit (the image PR's README changes took it to 25,432 bytes).
- `docker stop` killed a running backup about 3 s after SIGTERM whatever `stop_grace_period` was (S6's default `S6_KILL_GRACETIME` is 3000 ms and crond's children are not supervised by S6). `svc-cron/finish` now sends SIGTERM to `borgmatic-start` and waits until it has exited; `svc-cron/timeout-down` and the new `timeout-finish` are 0 (no S6 limit), so Docker's `stop_grace_period` is the only deadline.
- `borgmatic-start`: waits for borgmatic again after forwarding a signal (it used to exit immediately) and returns borgmatic's own exit status.
- `*_FILE` secrets (`BORG_*_FILE`, `YOUR_*_FILE`) are now expanded by `init-envfile`, together with `FILE__*`, instead of by `svc-cron/run`. Init scripts, `docker exec ... /command/with-contenv ...` and one-shot `docker run IMAGE borgmatic ...` commands all see them. `S6_CMD_WAIT_FOR_SERVICES=1` is set so that `S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0` takes effect and a command waits for init to finish.
- `Dockerfile`: `TARGETARCH` is redeclared in the final stage (the apk cache id was `apk-` without it) and the unused `TARGETVARIANT` is gone.
- `docker-compose.yml`: `container_name` is `borgmatic`, as the README's `docker exec borgmatic ...` commands assume. `.env.template` uses `TZ=Europe/London` like the README, and the restore compose uses `${TZ}`.

### Security

- s6-overlay tarballs are downloaded with `ADD --checksum`. `scripts/update-s6-checksums.sh` rewrites the hashes after a version bump; CI (`scripts/check-s6-checksums.sh`) fails if they no longer match the release.
- `DEBUG_SECRETS` no longer prints secret values: it logs whether each passphrase variable is set and its length.
- Added `.dockerignore` so a local build does not send `.git` or a repository under `data/` to the daemon.
- Added `org.opencontainers.image.*` labels (`REVISION` build arg), explicit `openssh-client`, and removed the unused `logrotate` package.
- `docker-compose.yml`: `no-new-privileges`, and a commented Docker secret example using `BORG_PASSPHRASE_FILE`.

### Changed

- README: "Signal handling", "Secret files" and "Manual commands with secrets" updated; the example configs, hook templates and `borgscripts/` are described as part of the repository, not the image.
- CI: `CI.yml` has least-privilege `permissions`, `concurrency` cancel-in-progress, actions pinned by commit SHA, a Trivy scan job, an s6 checksum check and a one-shot secret test. `.trivyignore` lists two findings the repo cannot fix, each with a reason and an expiry.

## 2026-12-02

### Added

- README: "KeePassXC credential support" section covering the opt-in `init-keepassxc-cli.sh` shim.
- KeePassXC credential support via opt-in init script (`data/borgscripts/init-keepassxc-cli.sh`). Installs a `pykeepass`-backed shim at `/usr/local/bin/keepassxc-cli` that implements the exact CLI interface borgmatic calls, with no image bloat (~2 MB vs ~150 MB for the Alpine Qt6 package). See `data/borgscripts/KEEPASSXC-CLI.md` for setup.

### Changed

- CI: the Build job now waits for the Lint job as well as the package availability check.
- `Dockerfile`: `UV_VERSION` 0.13.10 to 0.13.12.

### Fixed

- README: `borgmatic init` replaced with `borgmatic repo-create` in the first-run example.
- `init-keepassxc-cli.sh`: renamed the single-entry variable `entries` to `entry`, and added a missing trailing newline (also in `KEEPASSXC-CLI.md`).

## 2026-10-31

### Fixed

- README "FUSE restore": use the `borgmaticrestore` service (the plain `borgmatic` service lacks the FUSE privileges), document `BORG_RESTORE` as the host restore destination, mount archives at `/tmp/restore` instead of over the `/mnt/restore` bind mount, correct the shell (`/bin/bash`) and container name (`Borg-restore`), and add a no-FUSE `borgmatic extract` restore example plus `borgmatic mount`/`umount`. Section renamed "Restoring files". Restore compose now sets `hostname: borgmatic` and `CRON=false`; the one-shot example uses `--hostname` and `-e CRON=false`. Documented `archive_hostname` as the way to make archive lookup independent of the container hostname.

### Fixed (image)

- `svc-cron/finish`: no longer overwrites the container exit code when S6 stops crond with SIGTERM at shutdown. Previously every one-shot command (`docker run IMAGE borgmatic ...`) exited 143 whatever borgmatic returned; the command's own exit code is now kept. `docker stop` now exits 0 instead of 143. A crond crash from any other signal still sets the exit code.
- `Dockerfile`: `S6_CMD_ARG0=/command/with-contenv` so a command given on the command line (`docker run IMAGE borgmatic ...`, `docker compose run ...`, the restore shell) receives the container environment, including `BORG_PASSPHRASE` and values injected via `FILE__*`. Previously S6 did not pass it and borgmatic failed with "Cannot acquire a passphrase".

## 2026-06-27 (continued 8)

### Changed

- `borgmatic` is now a thin wrapper around `borgmatic.bin` (the pip-installed binary), allowing the entrypoint to be intercepted cleanly without any behaviour change for users.

## 2026-06-27 (continued 7)

### Changed

- Reorder Dockerfile layers for better cache utilisation: `apk` packages now install before S6 overlay is added, and S6 is extracted in its own `RUN` step. Previously a S6 version bump invalidated the entire apk + pip chain; now each concern caches independently.
- Use `--mount=type=cache,id=apk-${TARGETARCH}` for the `apk` step (consistent with the existing pip cache mount).

## 2026-06-27 (continued 6)

### Fixed

- `renovate.json`: add `versioningTemplate: "loose"` to the S6 overlay custom manager. S6 uses 4-part version numbers (`3.2.0.2`) which aren't valid semver — without `loose` versioning Renovate silently skips S6 updates.

### Changed

- S6 overlay updated from `3.2.0.2` to `3.2.3.0`.

## 2026-06-27 (continued 5)

### Fixed

- `renovate.json`: constrain `PYTHON_VERSION` updates to major.minor only (`/^\d+\.\d+$/`), same as `ALPINE_VERSION`. Prevents Renovate proposing pre-release or Windows-variant tags like `3.15.0b3-windowsservercore-ltsc2025` which don't exist as valid Alpine-based Python images.

## 2026-06-27 (continued 4)

### Fixed

- `.drone.yml`: Drone tags file now written as a single comma-separated line (`latest,2.1.6-1.4.4`) rather than one tag per line. `thegeeklab/drone-docker-buildx` treated the entire file content as one string, causing an invalid tag error (`latest\n2.1.6-1.4.4`).

## 2026-06-27 (continued 3)

### Added

- `data/borgscripts/docker-stop.sh`: stops containers carrying a configurable label (`backup` by default) before a borgmatic run. Configurable label key and stop timeout. Requires `DOCKERCLI=true` and `docker.sock` mounted.
- `data/borgscripts/docker-start.sh`: starts a single compose stack after a borgmatic run using `docker compose start` (not `up -d`, so no unintended recreates). Configurable compose project directory. Requires `DOCKERCLI=true` and `docker.sock` mounted.
- `data/borgscripts/redis-backup.sh`: triggers `BGSAVE` on a Redis container and polls until the save completes before borgmatic runs. Configurable container name and timeout. The resulting `dump.rdb` is then included in borgmatic's normal source directory sweep.
- README: new "Example borgscripts" section covering all three scripts — configuration variables, label setup, borgmatic wiring, Docker requirements, and a note on AOF mode. New "Native database backup" section covering borgmatic's built-in PostgreSQL, MariaDB, MongoDB, and SQLite support.

## 2026-06-27 (continued 2)

### Added

- End-to-end CI tests that run borgmatic against a real Borg repository: full backup/restore cycle (repo-create → create → list → extract → verify file contents), `${VAR}` env var expansion in borgmatic config, and `encryption_passcommand` via a mounted secrets file.
- CI test that `borgmatic config validate` rejects invalid config with a non-zero exit code.

### Changed

- `base-fullbuild/` directory removed — all contents moved to repo root (`Dockerfile`, `requirements.txt`, `.env.template`, `data/`, `root/`) to match upstream structure. All CI, Drone, Renovate, and README references updated.
- `sync-drone-tags.yml` GitHub Actions workflow removed — redundant since `.drone.yml` now generates tags dynamically from `requirements.txt` at build time.
- Drone lint step removed — Hadolint and ShellCheck already run in GitHub Actions CI on every PR.

## 2026-06-27 (continued)

### Added

- `init-envfile` S6 oneshot service — processes `FILE__VARNAME` environment variables (LinuxServer.io convention) by reading the referenced file and writing its content into the S6 container environment before any other service starts. Complements the existing `BORG_PASSPHRASE_FILE` / `*_FILE` expansion. Dependency chain is now: `init-envfile → init-custom-packages → init-custom-scripts → init-config-end → svc-cron`.
- Renovate tracking for `ALPINE_VERSION` and `PYTHON_VERSION` — base image versions extracted as `ARG`s so Renovate can open PRs for each independently.
- Log rotation example (`logging: driver: local`) added to `docker-compose.yml` comments.
- `.gitignore` excluding `.claude` directory.

### Changed

- Base image updated from `python:3.14-alpine3.23` to `python:3.14-alpine3.24`.
- `S6_CMD_WAIT_FOR_SERVICES_MAXTIME` reverted to `0` (unlimited) — 30s could abort startup when `EXTRA_PKGS` installs large packages on a slow network.
- `docker-compose.restore.yml` — `/RestoreMount` renamed to `/mnt/restore` (consistent with main compose and README); `BORG_PASSPHRASE` added (required to decrypt repo when mounting archives); shell changed from `/bin/sh` to `/bin/bash`.
- `VOLUME_RESTORE` renamed to `BORG_RESTORE` in restore compose and `.env.template` (consistent with `BORG_*` naming convention).
- `docker-compose.yml` — expanded commented examples covering `BORG_SOURCE_*`, `BORG_REPO`, `BORG_HEALTHCHECK_URL`, `CRON`/`CRON_COMMAND`, `EXTRA_CRON` multi-line syntax, borgscripts volume, docker.sock, and `custom-cont-init.d`.
- Borgmatic config examples (`config.yaml`, `config.yaml.example`, `config.full.yaml.example`) updated to borgmatic 2.x format — deprecated `location:`, `storage:`, `retention:`, `consistency:` sections removed; all keys promoted to top level; `repositories:` now uses `{path:, label:}` objects; `checks:` uses `{name:, frequency:}` objects.
- All hook examples updated from deprecated `before_everything`/`after_everything`/`on_error` keys to the borgmatic 2.x `commands:` syntax with `before:`/`after:` timing levels and `states:` filters.
- Hook script examples (`before-backup.example`, `after-backup.example`, `failed-backup.example`) rewritten — label-based container selection (`docker ps -f label=backup | xargs --no-run-if-empty docker stop`), `docker compose start` for restart, `#!/bin/bash` shebangs replacing `with-contenv sh`.
- README — added Configuration section (example files table, env var expansion, Healthchecks.io integration); Hook scripts section (label-based stop pattern, borgscripts volume, backing up Docker compose files); log rotation under Logging; expanded restore section with shell access walkthrough. All hook examples updated to `commands:` syntax.
- `.drone.yml` — tags now generated dynamically from `requirements.txt` via a prepare step writing a `.tags` file; `no_cache: false` and `compress: true` removed; `PUSHRM_SHORT` updated.

## 2026-06-27

### Added

- `borgmatic-start` wrapper script — forwards SIGTERM/INT/HUP to borgmatic when the container is stopped, allowing in-progress backups to exit cleanly and release repository locks. The default cron command now uses `borgmatic-start` instead of `borgmatic` directly. A warning is printed at startup if the active crontab calls `borgmatic` directly.
- `/custom-cont-init.d/` support — mount a directory of `.sh` scripts that run after package installation but before cron starts, in filename order. Was previously documented but not wired up.
- `svc-cron-log` S6 logging pipeline — prefixes every log line from crond and borgmatic with an ISO timestamp before writing to Docker's log driver.
- `init-custom-scripts` S6 oneshot service — the new service that executes custom init scripts, inserted between `init-custom-packages` and `init-config-end` in the dependency chain.
- `svc-cron/timeout-down` — tells S6 to wait 5 seconds for crond to exit after SIGTERM before escalating to SIGKILL.
- Renovate tracking for `S6_OVERLAY_VERSION` — automatic update PRs when new S6 releases drop.
- `stop_grace_period: 10m` added to `docker-compose.yml`.
- State volume (`/root/.local/state/borgmatic`) added to `docker-compose.yml` and `.env.template`.
- `restart: unless-stopped` added to `docker-compose.yml`.
- `version:` field removed from both compose files (deprecated in Compose v2).

### Changed

- `svc-cron/run` — `compgen -e` replaces `set | grep` for safe secret variable expansion (immune to multi-line values); indirect expansion `${!var}` replaces `eval`; `EXTRA_CRON` append now uses `printf` to guarantee a leading newline; debug labels corrected to show "Before"/"After"; `debug_secrets()` function deduplicated; dead `CRON="${CRON:-...}"` branch removed (S6 treats empty env vars as unset).
- Default cron fallback — when no `CRON` env var and no `crontab.txt` is present, the container now falls back to a default schedule of `0 1 * * *` with a log message, rather than silently failing to open `crontab.txt`.
- `init-custom-packages/run` — `EXTRA_PKGS` now split via `read -ra` to avoid fragile unquoted word splitting; `--no-cache` added to both `apk add` calls.
- `svc-cron/finish` — now distinguishes clean stop, error exit, and signal crash with a specific log message for each.
- `Dockerfile` — removed `TERM=xterm` from baked-in `ENV`; `S6_CMD_WAIT_FOR_SERVICES_MAXTIME` raised from `0` (infinite) to `30000` ms; S6 tarballs cleaned up after extraction; `bash-doc` removed; redundant second `apk upgrade` removed.
- README rewritten to reflect current architecture, S6 features, signal handling, secret files, scheduling modes, Apprise notifications, and restore procedure.
- `.env.template` — removed deprecated `VOLUME_DOT_BORGMATIC`; added `VOLUME_BORGMATIC_STATE`.

### Fixed

- CI expanded from a bare build check to a full test suite covering binary versions, config validation, S6/cron configuration, secret file expansion, custom init scripts, timestamped logging, and SIGTERM signal forwarding.
