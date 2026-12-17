#!/usr/bin/env bash
# Tests for the borgmatic-docker skill.
# (a) Runs skills/borgmatic-docker/scripts/check.py on fixture projects:
#     one good project and bad ones for checks A-D, and checks that no
#     planted secret shows up in its output.
# (b) Checks the hook facts the skill documents against a real local
#     repository, then does a create, list and extract round trip.
# Everything runs in throwaway containers with --network none. No sudo
# and no Docker socket in the containers.
# Usage: test-skill.sh <image-tag>
set -euo pipefail
set +x

if (($# != 1)) || [[ -z "$1" ]]; then
  echo "Usage: $0 <image-tag>" >&2
  exit 2
fi
image="$1"

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
helper="$repo_root/skills/borgmatic-docker/scripts"
failures=0
current_stage=""

in_ci() {
  [[ -n "${GITHUB_ACTIONS:-}" ]]
}

stage() {
  end_stage
  current_stage="$1"
  if in_ci; then
    echo "::group::$1"
  else
    echo
    echo "==== $1 ===="
  fi
}

end_stage() {
  if [[ -n "$current_stage" ]] && in_ci; then
    echo "::endgroup::"
  fi
  current_stage=""
}

err() {
  failures=$((failures + 1))
  if in_ci; then
    echo "::error title=test-skill::$1"
  else
    echo "ERROR: $1" >&2
  fi
}

workdir="$(mktemp -d "${TMPDIR:-/tmp}/borgmatic-skill-test.XXXXXX")"

cleanup() {
  local rc=$?
  rm -rf -- "$workdir"
  exit "$rc"
}
trap cleanup EXIT

if ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "Image $image not found locally. Build or pull it first." >&2
  exit 1
fi

# Planted secrets: none may appear in any checker output.
secret_pass="PASSPHRASE-marker-7f3a"
secret_apprise="APPRISE-marker-91c2"
secret_rsh="RSH-marker-55d0"
secret_hook="HOOKTEXT-marker-0b6e"
secret_broken="BROKEN-marker-c4e8"
secret_token="TOKEN-marker-3e19"
secrets=("$secret_pass" "$secret_apprise" "$secret_rsh" "$secret_hook" "$secret_broken" "$secret_token")

# ---- (a) checker fixtures ------------------------------------------------

# make_good <dir>: a project shaped like docker-compose.yml and
# config.yaml.example, with a Docker stop/start hook done right.
make_good() {
  local d="$1"
  mkdir -p "$d/data/borgmatic.d/common" "$d/data/borgscripts" "$d/data/.ssh" \
    "$d/data/repository" "$d/source" "$d/stack/shared"
  cat >"$d/docker-compose.yml" <<'EOF'
services:
  borgmatic:
    image: ghcr.io/borgmatic-collective/borgmatic
    hostname: borgmatic
    volumes:
      - ${VOLUME_SOURCE}:/mnt/source:ro
      - ${VOLUME_TARGET}:/mnt/borg-repository
      - ${VOLUME_ETC_BORGMATIC}:/etc/borgmatic.d/
      - ${VOLUME_SSH}:/root/.ssh
      - ./data/borgscripts:/borgscripts:ro
      - type: bind
        source: ./stack
        target: /opt/stack
        read_only: true
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      - TZ=${TZ}
      - BORG_PASSPHRASE=${BORG_PASSPHRASE}
      - BORG_RSH=${BORG_RSH}
      - DOCKERCLI=true
EOF
  cat >"$d/.env" <<EOF
TZ=Etc/UTC
BORG_PASSPHRASE=$secret_pass
BORG_RSH="ssh -i /root/.ssh/$secret_rsh -o StrictHostKeyChecking=accept-new"
VOLUME_SOURCE=./source
VOLUME_TARGET=./data/repository
VOLUME_ETC_BORGMATIC=./data/borgmatic.d
VOLUME_SSH=./data/.ssh
EOF
  # Includes go in a subfolder: borgmatic loads every *.yaml in
  # /etc/borgmatic.d itself (not recursively).
  cat >"$d/data/borgmatic.d/common/common.yaml" <<EOF
keep_daily: 7
apprise:
    services:
        - url: "mailtos://user:$secret_apprise@mail.example.invalid"
          label: mail
EOF
  cat >"$d/data/borgmatic.d/config.yaml" <<EOF
<<: !include common/common.yaml
source_directories:
    - /mnt/source
repositories:
    - path: /mnt/borg-repository
      label: local
keep_weekly: !retain 4
ssh_command: ssh -i /root/.ssh/id_ed25519
commands:
    - before: configuration
      when:
          - create
      run:
          - echo "$secret_hook"
          - /borgscripts/docker-stop.sh
    - after: configuration
      when:
          - create
      states:
          - finish
          - fail
      run:
          - /borgscripts/docker-start.sh
    - after: everything
      states:
          - fail
      run:
          - echo "Error while creating a backup."
EOF
  cat >"$d/data/borgscripts/docker-stop.sh" <<'EOF'
#!/bin/bash
set -euo pipefail
docker ps -q -f "label=backup" | xargs --no-run-if-empty docker container stop -t 60
EOF
  cat >"$d/data/borgscripts/docker-start.sh" <<'EOF'
#!/bin/bash
set -euo pipefail
COMPOSE_DIR="/opt/stack"   # compose project directory
docker compose --project-directory "${COMPOSE_DIR}" start
EOF
  chmod +x "$d/data/borgscripts/"*.sh
  cat >"$d/stack/compose.yaml" <<'EOF'
include:
  - shared/db.yaml
  - path: shared/cache.yaml
    env_file: shared/cache.env
services:
  app:
    image: alpine
    env_file: app.env
    extends:
      file: shared/base.yaml
      service: base
    labels:
      - backup
EOF
  printf 'services:\n  db:\n    image: alpine\n' >"$d/stack/shared/db.yaml"
  printf 'services:\n  cache:\n    image: alpine\n' >"$d/stack/shared/cache.yaml"
  printf 'services:\n  base:\n    image: alpine\n' >"$d/stack/shared/base.yaml"
  printf 'A=1\n' >"$d/stack/app.env"
  printf 'B=1\n' >"$d/stack/shared/cache.env"
  printf 'Host backup\n    StrictHostKeyChecking accept-new\n' >"$d/data/.ssh/config"
}

# new_case <name>: copy the good project; print its path.
new_case() {
  local d="$workdir/fixtures/$1"
  mkdir -p "$d"
  cp -a "$workdir/fixtures/good/." "$d/"
  echo "$d"
}

# set_commands <dir>: replace the config's commands with stdin
# (top-level keys, so legacy options work too).
set_commands() {
  local cfg="$1/data/borgmatic.d/config.yaml"
  sed -i '/^commands:/,$d' "$cfg"
  cat >>"$cfg"
}

# run_check <dir> [args...]: run the checker, set out and rc.
out=""
rc=0
run_check() {
  local d="$1"
  shift
  rc=0
  out="$(docker run --rm --network none --entrypoint python3 \
    -v "$d:/project:ro" -v "$helper:/helper:ro" \
    "$image" /helper/check.py /project "$@" 2>&1)" || rc=$?
  local s
  for s in "${secrets[@]}"; do
    if grep -qF -- "$s" <<<"$out"; then
      err "Checker output contains a planted secret ($s)."
    fi
  done
  if grep -qE 'Traceback|File "' <<<"$out"; then
    err "Checker output contains a traceback."
  fi
}

# expect <case> <dir> <rc> <fixed string> [checker args...]
expect() {
  local name="$1" d="$2" want_rc="$3" want_text="$4"
  shift 4
  run_check "$d" "$@"
  if [[ "$rc" != "$want_rc" ]]; then
    err "$name: exit code $rc, wanted $want_rc."
    echo "$out"
  elif [[ -n "$want_text" ]] && ! grep -qF -- "$want_text" <<<"$out"; then
    err "$name: output lacks '$want_text'."
    echo "$out"
  else
    echo "OK: $name (exit $rc)."
  fi
}

stage "Checker: good project"
make_good "$workdir/fixtures/good"
expect "good project" "$workdir/fixtures/good" 0 "No problems found"
if ! grep -qF "note [E] service borgmatic: BORG_PASSPHRASE" <<<"$out"; then
  err "good project: no informational note about BORG_PASSPHRASE."
fi
echo "$out"

stage "Checker: A, stop hook runs for non-backup commands"
d="$(new_case a-no-when)"
set_commands "$d" <<'EOF'
commands:
    - before: configuration
      run:
          - /borgscripts/docker-stop.sh
    - after: configuration
      run:
          - /borgscripts/docker-start.sh
EOF
expect "A: before configuration without when" "$d" 1 \
  "PROBLEM [A] data/borgmatic.d/config.yaml commands[0] (before: configuration): stops containers (via /borgscripts/docker-stop.sh); it has no 'when'"

d="$(new_case a-action-when)"
set_commands "$d" <<'EOF'
commands:
    - before: action
      when: [create, prune]
      run:
          - docker stop app
    - after: action
      when: [create, prune]
      run:
          - docker start app
EOF
expect "A: before action with when including prune" "$d" 1 \
  "its 'when' includes prune"

d="$(new_case a-everything-api)"
set_commands "$d" <<'EOF'
commands:
    - before: everything
      run:
          - curl -s --unix-socket /var/run/docker.sock -X POST http://localhost/containers/app/stop
    - after: everything
      run:
          - curl -s --unix-socket /var/run/docker.sock -X POST http://localhost/containers/app/start
EOF
expect "A: Docker socket API stop at everything level" "$d" 1 \
  "commands[0] (before: everything): stops containers; it has no 'when'"

d="$(new_case a-legacy-actions)"
set_commands "$d" <<'EOF'
before_actions:
    - /borgscripts/docker-stop.sh
after_actions:
    - /borgscripts/docker-start.sh
EOF
expect "A: legacy before_actions" "$d" 1 \
  "before_actions: stops containers (via /borgscripts/docker-stop.sh); legacy before_actions runs for every action"

d="$(new_case a-legacy-check)"
set_commands "$d" <<'EOF'
before_check:
    - docker compose --project-directory /opt/stack stop
after_check:
    - docker compose --project-directory /opt/stack start
EOF
expect "A: legacy before_check" "$d" 1 "before_check: stops containers; its 'when' includes check"

d="$(new_case a-in-include)"
cat >>"$d/data/borgmatic.d/common/common.yaml" <<'EOF'
commands:
    - before: repository
      run:
          - docker compose -p stack stop
EOF
expect "A: stop hook in an included file" "$d" 1 \
  "(before: repository): stops containers; it has no 'when'"

d="$(new_case a-per-repository)"
sed -i '/^      label: local$/r /dev/stdin' "$d/data/borgmatic.d/config.yaml" <<'EOF'
      commands:
          - before: repository
            run:
                - /borgscripts/docker-stop.sh
EOF
expect "A: per-repository hook" "$d" 1 \
  "repositories[0].commands[0] (before: repository): stops containers (via /borgscripts/docker-stop.sh); it has no 'when'"
if ! grep -qF "repositories[0].commands[0] (before: repository): stops containers (via /borgscripts/docker-stop.sh), but a failed run leaves them stopped" <<<"$out"; then
  err "A: per-repository hook: B problem not reported."
  echo "$out"
fi

d="$(new_case legacy-backup-ok)"
set_commands "$d" <<'EOF'
before_backup:
    - /borgscripts/docker-stop.sh
after_backup:
    - /borgscripts/docker-start.sh
EOF
expect "legacy before_backup with after_backup is fine" "$d" 0 "No problems found"

d="$(new_case a-wrapper-options)"
set_commands "$d" <<'EOF'
commands:
    - before: action
      when: [create]
      run:
          - ionice -c 3 nice -n 10 docker stop app
    - before: action
      when: [create]
      run:
          - bash -o pipefail /borgscripts/docker-stop.sh
EOF
expect "Stop behind wrapper options is seen" "$d" 1 \
  "commands[0] (before: action): stops containers, but no after hook starts them again"
if ! grep -qF "commands[1] (before: action): stops containers (via /borgscripts/docker-stop.sh), but no after hook" <<<"$out"; then
  err "Stop behind shell options (bash -o pipefail) not seen."
  echo "$out"
fi

stage "Checker: B, containers left stopped"
d="$(new_case b-no-fail)"
set_commands "$d" <<'EOF'
commands:
    - before: configuration
      when: [create]
      run:
          - /borgscripts/docker-stop.sh
    - after: configuration
      when: [create]
      states: [finish]
      run:
          - /borgscripts/docker-start.sh
EOF
expect "B: after hook without fail" "$d" 1 "lacks 'fail' in states"

d="$(new_case b-level)"
set_commands "$d" <<'EOF'
commands:
    - before: configuration
      when: [create]
      run:
          - /borgscripts/docker-stop.sh
    - after: action
      when: [create]
      states: [finish, fail]
      run:
          - /borgscripts/docker-start.sh
EOF
expect "B: after hook at an inner level" "$d" 1 "is at an inner level"

d="$(new_case b-none)"
set_commands "$d" <<'EOF'
commands:
    - before: repository
      when: [create]
      run:
          - docker compose -f /opt/stack/compose.yaml down
EOF
expect "B: no after hook" "$d" 1 "no after hook starts them again"

d="$(new_case b-legacy-error-only)"
set_commands "$d" <<'EOF'
before_backup:
    - /borgscripts/docker-stop.sh
on_error:
    - /borgscripts/docker-start.sh
EOF
expect "B: legacy on_error only" "$d" 1 "only an error hook starts them"

d="$(new_case b-everything)"
set_commands "$d" <<'EOF'
commands:
    - before: everything
      when: [create]
      run:
          - docker pause app
    - after: everything
      when: [create]
      run:
          - docker unpause app
EOF
expect "B: stop at the everything level" "$d" 1 \
  "commands[0] (before: everything): stops containers at the everything level"

d="$(new_case b-legacy-everything)"
set_commands "$d" <<'EOF'
before_everything:
    - docker pause app
after_everything:
    - docker unpause app
EOF
expect "B: legacy before_everything" "$d" 1 \
  "before_everything: stops containers at the everything level"

stage "Checker: C, things the borgmatic container cannot see"
d="$(new_case c-project-unmounted)"
sed -i 's|/opt/stack"|/opt/elsewhere"|' "$d/data/borgscripts/docker-start.sh"
expect "C: compose project not mounted (script variable)" "$d" 1 \
  "via /borgscripts/docker-start.sh: compose project <a path set by a variable> is not mounted"

d="$(new_case c-stack-compose-file)"
printf 'COMPOSE_FILE=compose.yaml:../shared-out/extra.yml\n' >"$d/stack/.env"
expect "C: stack .env COMPOSE_FILE not mounted" "$d" 1 \
  "/opt/shared-out/extra.yml (compose file used by"

d="$(new_case c-stack-override)"
printf 'services:\n  app:\n    env_file: /srv/over.env\n' >"$d/stack/compose.override.yaml"
expect "C: override file beside the compose file" "$d" 1 \
  "/srv/over.env (env_file of service app"

d="$(new_case c-no-leak)"
# shellcheck disable=SC2016
sed -i 's|      - DOCKERCLI=true|      - DOCKERCLI=true\n      - HC_TOKEN=${HC_TOKEN}|' "$d/docker-compose.yml"
printf 'HC_TOKEN=%s\n' "$secret_token" >>"$d/.env"
set_commands "$d" <<'EOF'
commands:
    - before: configuration
      when: [create]
      run:
          - 'sh -ec "curl -fsS -u a:${HC_TOKEN} https://hc.example.invalid/ping"'
          - 'bash -eo pipefail -c "echo ${HC_TOKEN}"'
          - ~/bin/ping-${HC_TOKEN}.sh
          - /opt/ping-${HC_TOKEN}.sh
EOF
expect "C: variable paths are not printed" "$d" 1 \
  "run[3]: runs <a path set by a variable>, which is not mounted"

d="$(new_case c-include-unmounted)"
cat >>"$d/stack/compose.yaml" <<'EOF'
  extra:
    image: alpine
    env_file:
      - path: /srv/secrets/extra.env
        required: true
      - path: /srv/optional.env
        required: false
EOF
sed -i 's|^  - shared/db.yaml|  - /srv/shared/db.yaml|' "$d/stack/compose.yaml"
expect "C: include not mounted" "$d" 1 "/srv/shared/db.yaml (compose file used by"
if ! grep -qF "/srv/secrets/extra.env (env_file of service extra" <<<"$out"; then
  err "C: unmounted env_file not reported."
  echo "$out"
fi
if grep -qF "/srv/optional.env" <<<"$out"; then
  err "C: optional env_file reported."
fi

d="$(new_case c-script-unmounted)"
set_commands "$d" <<'EOF'
commands:
    - before: configuration
      when: [create]
      run:
          - /scripts/stop.sh
    - after: configuration
      when: [create]
      run:
          - bash /scripts/start.sh
EOF
expect "C: hook script not mounted" "$d" 1 \
  "commands[0] (before: configuration) run[0]: runs /scripts/stop.sh, which is not mounted"

d="$(new_case c-no-dockercli)"
sed -i '/DOCKERCLI=true/d' "$d/docker-compose.yml"
expect "C: DOCKERCLI missing" "$d" 1 "DOCKERCLI is not set to true"

d="$(new_case c-no-socket)"
sed -i '\|/var/run/docker.sock:/var/run/docker.sock|d' "$d/docker-compose.yml"
expect "C: Docker socket missing" "$d" 1 "mounts no Docker socket and sets no DOCKER_HOST"

stage "Checker: D, SSH host key checking off"
d="$(new_case d-borg-rsh)"
sed -i 's|StrictHostKeyChecking=accept-new|StrictHostKeyChecking=no|' "$d/.env"
expect "D: BORG_RSH" "$d" 1 "PROBLEM [D] service borgmatic: BORG_RSH turns off SSH host key checking"

d="$(new_case d-ssh-command)"
sed -i 's|^ssh_command: .*|ssh_command: ssh -o UserKnownHostsFile=/dev/null -oStrictHostKeyChecking=off|' \
  "$d/data/borgmatic.d/config.yaml"
expect "D: ssh_command" "$d" 1 "config.yaml: ssh_command turns off SSH host key checking"

d="$(new_case d-ssh-config)"
printf 'Host *\n    StrictHostKeyChecking no\n' >"$d/data/.ssh/config"
expect "D: ssh config file" "$d" 1 "data/.ssh/config (mounted at /root/.ssh/config) turns off"

d="$(new_case d-ssh-config-tab)"
printf 'Host *\n\tStrictHostKeyChecking\tno\n' >"$d/data/.ssh/config"
expect "D: ssh config file with a tab" "$d" 1 "data/.ssh/config (mounted at /root/.ssh/config) turns off"

d="$(new_case d-repo-ssh-command)"
sed -i 's|^      label: local$|      label: local\n      ssh_command: ssh -o StrictHostKeyChecking=no|' \
  "$d/data/borgmatic.d/config.yaml"
expect "D: per-repository ssh_command" "$d" 1 \
  "config.yaml: repositories[0].ssh_command turns off SSH host key checking"

stage "Checker: notes, not checked and safe errors"
d="$(new_case e-literal)"
sed -i "s|^ssh_command:|encryption_passphrase: \"$secret_pass\"\nssh_command:|" \
  "$d/data/borgmatic.d/config.yaml"
expect "E: literal encryption_passphrase is a note only" "$d" 0 \
  "note [E] data/borgmatic.d/config.yaml: encryption_passphrase"

# A reused anchor makes ruamel warn, quoting the source line.
d="$(new_case reused-anchor)"
printf 'encryption_passphrase: &dup "%s"\nunused_option: &dup other\n' "$secret_pass" \
  >>"$d/data/borgmatic.d/config.yaml"
expect "Parser warnings are not printed" "$d" 0 "note [E] data/borgmatic.d/config.yaml"

d="$(new_case broken-yaml)"
printf 'extra: [unclosed %s\nkeep_monthly: 1\n' "$secret_broken" \
  >>"$d/data/borgmatic.d/config.yaml"
expect "Broken YAML gives file and line only" "$d" 2 "config.yaml: YAML error at line"

d="$(new_case symlink-out)"
ln -s /etc/hostname "$d/data/borgmatic.d/outside.yaml"
expect "Symlink out of the project is not followed" "$d" 2 \
  "not checked: data/borgmatic.d/outside.yaml: points outside the project folder"

d="$(new_case unset-var)"
sed -i '/^VOLUME_ETC_BORGMATIC=/d' "$d/.env"
expect "Unset volume variable is not checked" "$d" 2 \
  "not checked: service borgmatic volumes[2]: unset variable(s) VOLUME_ETC_BORGMATIC"

d="$(new_case missing-include)"
sed -i 's|^<<: !include common/common.yaml|<<: !include /etc/borgmatic.d/nope.yaml|' \
  "$d/data/borgmatic.d/config.yaml"
expect "Missing !include is not checked" "$d" 2 "!include /etc/borgmatic.d/nope.yaml"

d="$(new_case host-dir)"
sed -i 's|^VOLUME_ETC_BORGMATIC=.*|VOLUME_ETC_BORGMATIC=/srv/borg/data/borgmatic.d|' "$d/.env"
expect "Absolute host path without --host-dir" "$d" 2 "pass --host-dir"
expect "Absolute host path with --host-dir" "$d" 0 "No problems found" --host-dir /srv/borg

expect "No compose file" "$workdir/fixtures/good/data" 2 "no compose file found"

# ---- (b) documented borgmatic facts ---------------------------------------

stage "borgmatic: hooks, --commands [], config show and a round trip"
facts="$workdir/facts.txt"
# Runs inside the image. Prints result lines only, never the passphrase.
# shellcheck disable=SC2016
inner='
set -euo pipefail
pass="$1"
mkdir -p /src/sub /cfg /restore
echo "skill round trip" >/src/sub/file.txt
cat >/cfg/config.yaml <<EOF
source_directories: [/src]
repositories:
    - path: /repo
      label: local
encryption_passphrase: "$pass"
archive_name_format: "skilltest-{now:%Y%m%dT%H%M%S}"
commands:
    - before: everything
      run: ["echo everything >>/tmp/hooks.log"]
    - before: configuration
      run: ["echo configuration >>/tmp/hooks.log"]
    - before: repository
      run: ["echo repository >>/tmp/hooks.log"]
    - before: action
      run: ["echo action >>/tmp/hooks.log"]
before_actions:
    - echo legacy_actions >>/tmp/hooks.log
before_everything:
    - echo legacy_everything >>/tmp/hooks.log
EOF
bm() { borgmatic -c /cfg/config.yaml "$@"; }
hooks() { echo "HOOKS $1: $(sort -u /tmp/hooks.log 2>/dev/null | tr "\n" " ")"; rm -f /tmp/hooks.log; }
step() { local n="$1"; shift; if "$@" >/tmp/out 2>&1; then echo "RC $n 0"; else echo "RC $n $?"; tail -5 /tmp/out | sed "s/$pass/<redacted>/g"; fi; }
step repo-create bm repo-create --encryption repokey; hooks repo-create
step repo-list bm repo-list; hooks repo-list
step validate bm config validate; hooks validate
step override bm repo-list --commands "[]"; hooks override
if bm config show 2>/dev/null | grep -qF -- "$pass"; then echo "SHOW passphrase"; else echo "SHOW clean"; fi
hooks show
step create bm create; hooks create
if bm list 2>/dev/null | grep -q "^skilltest-"; then echo "LIST ok"; else echo "LIST missing"; fi
step extract bm extract --archive latest --destination /restore
if cmp -s /src/sub/file.txt /restore/src/sub/file.txt; then echo "EXTRACT ok"; else echo "EXTRACT differs"; fi
# Per-repository hooks are not cleared by overriding top-level commands.
mkdir -p /cfg2
cat >/cfg2/config.yaml <<EOF
source_directories: [/src]
repositories:
    - path: /repo
      label: local
      commands:
          - before: repository
            run: ["echo per_repo >>/tmp/hooks.log"]
encryption_passphrase: "$pass"
EOF
rm -f /tmp/hooks.log
step per-repo borgmatic -c /cfg2/config.yaml repo-list --commands "[]"; hooks per-repo
'
docker run --rm --network none --entrypoint bash "$image" \
  -c "$inner" _ "$secret_pass" >"$facts" 2>&1 || err "Fact run exited non-zero."
if grep -qF -- "$secret_pass" "$facts"; then
  err "Fact run printed the passphrase."
fi
cat "$facts"

all="action configuration everything legacy_actions repository "
# check_line <exact line> <message>
check_line() {
  if grep -qxF -- "$1" "$facts"; then
    echo "OK: $2"
  else
    err "$2: wanted line '$1'."
  fi
}
for step_name in repo-create repo-list create; do
  check_line "RC $step_name 0" "borgmatic $step_name succeeded"
done
check_line "HOOKS repo-list: $all" "repo-list runs hooks at every level, legacy before_actions too, not before_everything"
check_line "HOOKS validate: " "config validate runs no hooks"
check_line "RC override 0" "repo-list --commands [] succeeded"
check_line "HOOKS override: legacy_actions " "--commands [] stops all hooks but legacy before_actions"
check_line "SHOW passphrase" "config show prints the passphrase"
check_line "HOOKS show: $all" "config show runs hooks"
check_line "HOOKS create: action configuration everything legacy_actions legacy_everything repository " \
  "create runs every hook, legacy before_everything too"
check_line "LIST ok" "list shows the archive"
check_line "RC extract 0" "extract succeeded"
check_line "EXTRACT ok" "extracted file matches the source"
check_line "RC per-repo 0" "repo-list with a per-repository hook succeeded"
check_line "HOOKS per-repo: per_repo " "--commands [] does not clear a per-repository hook"

end_stage
if ((failures > 0)); then
  echo "Skill test failed with $failures error(s)."
  exit 1
fi
echo "Skill test passed."
