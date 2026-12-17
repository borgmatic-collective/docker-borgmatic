# Guides: Docker access, stop and start hooks, monitoring, snapshots, notifications

Short pointers for things borgmatic itself documents. Option names below were checked against the [borgmatic configuration reference](https://torsion.org/borgmatic/reference/configuration/); follow the links for the options inside each section.

## Docker access without the raw socket

Mounting `/var/run/docker.sock` into the container gives it control of the host's Docker (see [Docker CLI support](backup-run.md)). `DOCKERCLI=true` installs only the client, and the client honours `DOCKER_HOST`, so the socket can sit behind a filtering proxy instead:

```yaml
services:
  borgmatic:
    environment:
      - DOCKERCLI=true
      - DOCKER_HOST=tcp://socket-proxy:2375
  socket-proxy:
    image: tecnativa/docker-socket-proxy
    environment:
      - CONTAINERS=1   # list, stop and start containers
      - POST=1         # allow the stop/start calls (writes)
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
```

Check the proxy project's documentation for the exact variables your hook scripts need (`docker compose` calls need more than `docker stop`). Keep the proxy on a private network with no published port.

## Monitoring

borgmatic can report to monitoring services itself, with no extra tooling in the image. Each is a top-level config section; see [Monitor your backups](https://torsion.org/borgmatic/how-to/monitor-your-backups/):

| Service | Config section |
| --- | --- |
| Healthchecks.io | `healthchecks` |
| Uptime Kuma | `uptime_kuma` |
| ntfy | `ntfy` |
| Zabbix | `zabbix` |
| Cronitor | `cronitor` |
| PagerDuty | `pagerduty` |
| Loki | `loki` |
| Sentry | `sentry` |
| Apprise | `apprise` |

borgmatic has no Prometheus Pushgateway hook, so there is nothing to configure for that. The container itself can also be watched: see `HEALTHCHECK_MAX_AGE` in [options](options.md#health-check-and-last-success).

## Container stop and start hooks

The examples that stop containers use `before: configuration` and `after: configuration` hooks ([command hooks reference](https://torsion.org/borgmatic/reference/configuration/command-hooks/)):

- `when: [create]` limits both hooks to runs that back up, so `borgmatic repo-list` and other commands leave your containers alone.
- `states: [finish, fail]` on the start hook restarts them even if the backup or the stop hook fails.
- Containers stop once per config file and stay stopped until all its repositories and actions, including `prune`, `compact` and `check`, have finished.

To stop them only during `create`, use `before: action` / `after: action` instead. That stops and starts them once per repository. List any [soft failure](../README.md#soft-failure-for-intermittent-targets) check before the stop command: an exit code of 75 from an `action` hook skips the matching `after: action` hook.

Do not use `everything` hooks for this. If a `before: everything` hook fails, borgmatic exits without running the `after: everything` hooks.

## Notifications with a URL from the environment

borgmatic expands `${VAR}` in its config, so an Apprise URL can come from the container environment without a generated file:

```yaml
apprise:
  services:
    - url: ${APPRISE_URL}
      label: notify
  states: [fail]
```

```yaml
environment:
  - APPRISE_URL=ntfys://ntfy.example.com/backups
```

A dedicated `APPRISE_URLS` option that writes this block was considered and not added: a separate generated config file would run as its own backup config, and the alternative (injecting `--override` into every borgmatic call) would change every command line.

## Filesystem snapshots

borgmatic can back up from a snapshot (consistent copy of a live filesystem) with its `lvm`, `zfs` and `btrfs` sections: [Snapshot your filesystems](https://torsion.org/borgmatic/how-to/snapshot-your-filesystems/). Btrfs tools are in the image. For LVM or ZFS add the tools at startup and give the container the access they need (usually `privileged` or specific devices and capabilities; read the how-to first):

```yaml
environment:
  - EXTRA_PKGS=lvm2        # or: zfs
```

Only the userland tools come from `EXTRA_PKGS`; the ZFS kernel module and the pools live on the host.
