# SSH host key warnings

With `StrictHostKeyChecking no`, ssh connects even when the server's host key has changed, and backups keep succeeding with only `Remote:` lines in the log. For every `ssh://` or `user@host:path` repository in your borgmatic config, the image checks two things:

- **Checking is off**: ssh's effective settings (`ssh -G`, so `~/.ssh/config`, `ssh_command` and `BORG_RSH` all count) have `StrictHostKeyChecking no`, or `accept-new` with `known_hosts` on `/dev/null`.
- **The key changed**: a connection with checking forced on, which does not log in, finds a key that does not match `known_hosts`. This runs even when checking is off.

## When it runs and what happens

It runs at startup and before every run that goes through `borgmatic`, including cron jobs that call `borgmatic` directly. Reading your config for the check runs none of your command hooks. A problem is logged as `[ssh-check] WARNING`, sent to `SSH_HOST_KEY_NOTIFY_URL` if set, and makes the [health check](options.md#health-check-and-last-success) fail until a later check passes. To re-check after fixing it: `docker exec borgmatic ssh-host-key-check`.

Backups are not stopped. With `SSH_HOST_KEY_CHECK=fail`, a run with a problem exits 78 and borgmatic is not started, so borgmatic's own `fail` hooks do not fire: use the notification URL or monitor the health check. `INIT_REPO` is not blocked. Startup never stops the container, with or without `STRICT_INIT`.

## Settings

| Variable | Default | Behaviour |
| --- | --- | --- |
| `SSH_HOST_KEY_CHECK` | `warn` | `warn`, `fail` or `off` |
| `SSH_HOST_KEY_NOTIFY_URL` | unset | [Apprise](https://github.com/caronc/apprise/wiki) URL(s), space separated |
| `SSH_HOST_KEY_HEALTHCHECK` | on | `false` keeps the warnings without making the container unhealthy |

## When a key has changed

A changed key can be a planned rotation or someone intercepting the connection, so check before you accept it.

1. Get the new fingerprint from whoever runs the server, over another channel (their website, control panel or a support reply).
2. Compare it with the `SHA256:` value in the warning. If they differ, stop and ask them.
3. Remove the old line. The warning names the file and line number after `Offending`; `ssh-keygen -R` does it by host name, with `[host]:port` for a port other than 22:

   ```bash
   docker exec borgmatic ssh-keygen -R '[backup.example.com]:2222' -f /root/.ssh/known_hosts
   ```

4. Add the new one: put the provider's published line in `SSH_KNOWN_HOSTS` and recreate the container. If you pin keys there already, replace the old value, or it is added back at the next start.
5. Run `docker exec borgmatic ssh-host-key-check`. No output means it is fixed, and the health check passes again.

## Turning checking back on

The fix for a disabled check is `StrictHostKeyChecking accept-new` (or `yes`, with the key pinned through `SSH_KNOWN_HOSTS`). ssh then refuses a changed key, the backup fails and your borgmatic `fail` hooks run.

## Limits

- Each check opens one extra connection per repository. The server may log it as a connection closed before authentication.
- A key change cannot be detected when the server cannot be reached (an earlier finding still counts) or has no entry in `known_hosts` yet. The checking-off warning still appears.
- After an upgrade, a container with checking off turns unhealthy. With a tool that restarts unhealthy containers that becomes a restart loop (and `BACKUP_ON_START` backs up each time): fix the SSH setting or set `SSH_HOST_KEY_HEALTHCHECK=false`.
- An SSH command other than plain `ssh` (`sshpass`, a script) is not checked, and a note says so. Jump hosts are not checked.
- Only repositories in the config are checked, not one given just on the command line. `--config`, `--override` and `--ssh-command` are followed; other per-option flags are not.
