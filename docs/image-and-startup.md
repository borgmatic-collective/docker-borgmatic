# Image and startup

## How the image is built

The [`Dockerfile`](../Dockerfile) is multi-stage and multi-arch (`linux/amd64`, `linux/arm64`).

| Step | What happens | Source |
| --- | --- | --- |
| Base | `python:<PYTHON_VERSION>-alpine<ALPINE_VERSION>`, with `uv` copied in from `ghcr.io/astral-sh/uv` for the install step only | `Dockerfile:3-9` |
| Architecture | A per-arch stage sets `S6_OVERLAY_ARCH` (`x86_64` or `aarch64`) and the SHA-256 of that architecture's s6 tarballs; the final stage is chosen from `TARGETARCH` | `Dockerfile:14-28` |
| System packages | Borg runtime libraries, database clients (MariaDB, PostgreSQL, MongoDB, SQLite), `fuse`, `sshfs`, `btrfs-progs`, `openssh-client`, `curl` and others, in their own cacheable layer | `Dockerfile:52-77` |
| S6 overlay | Four tarballs downloaded with `ADD --checksum` (the build fails if a download does not match the pinned SHA-256) and unpacked over `/`. `scripts/update-s6-checksums.sh` rewrites the hashes after a version bump | `Dockerfile:79-94` |
| Python packages | `requirements.txt` installed with `uv pip install --require-hashes`. Then `borgmatic-bash-completion` is added and the borgmatic entry point is renamed to `borgmatic.bin` | `Dockerfile:96-107` |
| Overlay files | `root/` copied over `/` with mode `744`. This supplies the s6 services, `borgmatic-start`, `ssh-host-key-check`, the cron-only `cron-bin/borgmatic` redirect, and a small `borgmatic` wrapper that runs that check and then `exec`s `borgmatic.bin` | `Dockerfile:109`, `root/usr/local/bin/borgmatic` |
| Volumes and entrypoint | Three `VOLUME`s (borgmatic state, Borg config, Borg cache), `ENTRYPOINT ["/init"]`, and a `HEALTHCHECK` | `Dockerfile:111-121` |

The image carries `org.opencontainers.image.*` labels (`Dockerfile:37-41`); `REVISION` is a build arg for the commit. S6 behaviour is tuned by `ENV` at `Dockerfile:43-50`. `S6_KILL_GRACETIME` and `S6_SERVICES_GRACETIME` keep their s6-overlay defaults (3000 ms each); [what `docker stop` does](backup-run.md#what-docker-stop-does) explains how a running backup is waited for anyway.

Publishing is done by GitHub Actions: after the "Docker CI" workflow succeeds on `master`, [`build_latest.yml`](../.github/workflows/build_latest.yml) pushes `latest` for both architectures to Docker Hub and GHCR; pushing a git tag runs [`build_new_version.yml`](../.github/workflows/build_new_version.yml), which pushes the version tags, and [`auto_release.yml`](../.github/workflows/auto_release.yml) creates that tag and release when borgmatic is bumped. [`CI.yml`](../.github/workflows/CI.yml) lints the Dockerfile, runs the functional tests and a Trivy scan (fixable HIGH/CRITICAL findings fail it). It does not run for changes under `docs/` or to `README.md`. `REVISION` defaults to `unknown`; the publish workflows do not set it.

## What starts, in what order

`/init` is s6-overlay. It starts the `user` bundle, whose members and dependencies are plain files under `root/etc/s6-overlay/s6-rc.d/`.

| Order | Service | Type | What it does | Source |
| :---: | --- | --- | --- | --- |
| 1 | `init-envfile` | oneshot | Resolves secret files: for every `FILE__NAME=/path` and every `BORG_*_FILE` / `YOUR_*_FILE`, writes the file content to `/run/s6/container_environment/` and removes the pointer variable. Handles `DEBUG_SECRETS` | `init-envfile/run` |
| 2 | `init-custom-packages` | oneshot | With `DOCKERCLI`, runs `apk add docker-cli docker-cli-compose`. With `EXTRA_PKGS`, installs those too, and with `EXTRA_PIP` runs `pip install` (`run:54-63`). Three attempts each; a failure is logged and startup continues, unless `STRICT_INIT` halts it | `init-custom-packages/run:37-68`, `dependencies.d/init-envfile` |
| 3 | `init-ssh` | oneshot | Opt-in: `GENERATE_SSH_KEY`, `SSH_KNOWN_HOSTS`, `SSH_KEYSCAN_HOSTS`. Does nothing when none is set | `init-ssh/run`, `dependencies.d/init-custom-packages` |
| 4 | `init-custom-scripts` | oneshot | Runs `/custom-cont-init.d/*.sh` in filename order. A non-zero exit logs a warning (fatal with `STRICT_INIT`) | `init-custom-scripts/run:5-26`, `dependencies.d/init-ssh` |
| 5 | `init-borgmatic` | oneshot | `borgmatic config validate` (log only, fatal with `STRICT_INIT`; `VALIDATE_CONFIG=false` skips), a warning for random container hostnames, [SSH host key warnings](ssh-host-keys.md), and with `INIT_REPO` a `borgmatic repo-create` | `init-borgmatic/run`, `dependencies.d/init-custom-scripts` |
| 6 | `init-config-end` | oneshot | Empty marker that ends init | `init-config-end/up:1`, `dependencies.d/{base,init-borgmatic,init-custom-scripts}` |
| 7 | `svc-cron` | longrun | Prints versions, writes the crontab, starts the `BACKUP_ON_START` backup if asked, then `exec`s `crond -f`. Its `finish` script holds shutdown until a running backup exits | `svc-cron/run`, `svc-cron/finish`, `dependencies.d/init-config-end` |
| 7 | `svc-cron-log` | longrun | Prefixes every line of `svc-cron` output with a timestamp. Everything goes to Docker's log driver | `svc-cron-log/run:3-5`, `svc-cron/producer-for` |

`DOCKERCLI=true` therefore installs the Docker CLI **at every container start**, not at build time. The container needs network access to an Alpine mirror at that moment.

## Scheduling

`svc-cron/run` decides the crontab in this order (the README's [Scheduling](../README.md#scheduling) section has the user-facing version):

1. `CRON=false` (any case) writes a comment-only crontab: no scheduled backups. `crond` still runs, because a one-shot command and the healthcheck expect it. `EXTRA_CRON` jobs still apply (`svc-cron/run:66-74`).
2. `CRON` set and non-empty (an empty `CRON=` counts as unset): `<CRON> <CRON_COMMAND>` becomes the only entry. `CRON_COMMAND` defaults to `borgmatic-start --stats -v 0 2>&1` (`svc-cron/run:75-84`).
3. Otherwise `/etc/borgmatic.d/crontab.txt` if present, else `0 1 * * *` plus the default command (`svc-cron/run:85-93`).
4. `EXTRA_CRON` is appended whichever branch ran, and each line is checked for a valid schedule (`svc-cron/run:95-103`).

The schedule is checked for five fields or an `@macro`; an invalid one is logged as an error (fatal with `STRICT_INIT`). `CRON_COMMAND` must be one line, and it is ignored (with a warning) unless `CRON` is set.

A cron job that calls `borgmatic` runs `borgmatic-start` instead: cron jobs (and `BACKUP_ON_START`) have `/usr/local/lib/docker-borgmatic/cron-bin` first on `PATH`. A warning is logged on each run, and at startup if the crontab names `borgmatic`. A call by full path is not redirected. The cron expression syntax itself is BusyBox `crond`, not borgmatic.

## What the container touches

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/architecture-dark.svg">
  <img src="diagrams/architecture.svg" alt="Architecture diagram. The borgmatic container reads mounted source data, hook scripts, secret files and an optional KeePassXC database, uses the config, Borg state and repository mounts, and calls the optional Docker socket, Healthchecks.io and Apprise. A separate restore container uses the repository and writes to a restore target." width="960">
</picture>

The diagram shows one container that mostly reads from the host and writes only to the repository and Borg state, plus the separate restore run. Dashed boxes are optional, `RO` marks a read-only mount, `EXT` marks a service outside your host.

| Arrow | Meaning | Evidence |
| :---: | --- | --- |
| 1 | Source data mounted read-only at `/mnt/source` | `docker-compose.yml:10` |
| 2 | Hook scripts, optional, mounted read-only at `/borgscripts` | `docker-compose.yml:17-18` (commented), README "Hook scripts" |
| 3 | Secret files: `*_FILE` and `FILE__*` variables point at files | `init-envfile/run`, README "Secret files" |
| 4 | KeePassXC database and shim, optional, mounted read-only | `data/borgscripts/init-keepassxc-cli.sh:1-17`, README "KeePassXC credential support" |
| 5 | Docker socket, only useful with `DOCKERCLI=true` | `init-custom-packages/run:37-43`, `docker-compose.yml:21-22` (commented) |
| 6 | Healthchecks.io ping URL | README "Healthchecks.io" |
| 7 | Apprise notification targets | README "Notifications with Apprise" |
| 8 | Config directory with config files and `crontab.txt` | `docker-compose.yml:12`, `svc-cron/run:86-88` |
| 9 | Borg config, cache, SSH keys and borgmatic state | `docker-compose.yml:13-16` |
| 10 | Repository | `docker-compose.yml:11` |
| 11 | The restore container uses the same repository mount | `docker-compose.restore.yml:11` |
| 12 | Restore target `BORG_RESTORE` mounted at `/mnt/restore`, with FUSE privileges | `docker-compose.restore.yml:12,17-23` |

The restore container also shares the config, Borg config, SSH and cache mounts (`docker-compose.restore.yml:13-16`); only the repository edge is drawn to keep the picture readable.
