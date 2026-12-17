#!/usr/bin/env python3
"""Static, read-only check of a borgmatic-docker compose project.

Run it inside the image, with the project mounted read-only:

  docker run --rm --network none --entrypoint python3 \\
    -v <project>:/project:ro -v <skill>/scripts:/helper:ro \\
    ghcr.io/borgmatic-collective/borgmatic /helper/check.py /project

It only reads files inside the project folder. Output names files,
paths, keys, hook positions and services, never values or hook text.

Exit codes: 0 no problems, 1 problems found, 2 could not check
(usage, unreadable, or some parts not checked and no problems).
"""

import argparse
import os
import re
import shlex
import sys
import warnings

# Parser warnings (e.g. ruamel's ReusedAnchorWarning) quote source lines.
warnings.simplefilter("ignore")

try:
    import ruamel.yaml
    from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode
except ImportError:  # pragma: no cover
    print("error: ruamel.yaml is missing; run this inside the image.")
    sys.exit(2)

try:  # borgmatic's own merge rules for "<<: !include"
    from borgmatic.config.load import deep_merge_nodes
except Exception:  # noqa: BLE001
    deep_merge_nodes = None

COMPOSE_NAMES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)
MAX_READ = 2 * 1024 * 1024
MAX_DEPTH = 8

ALL_ACTIONS = frozenset(
    "repo-create transfer prune compact create recreate check delete "
    "extract config export-tar mount umount repo-delete restore "
    "repo-list list repo-info info break-lock key diff browse borg".split()
)
# Outer levels wrap inner ones, so an outer "after" also runs on a
# failure inside.
LEVEL_RANK = {
    "everything": 0,
    "configuration": 1,
    "repository": 2,
    "action": 3,
    "data_source_dumps": 4,
}
LEGACY_SECTIONS = ("location", "storage", "retention", "consistency", "output", "hooks")

DOCKER_SUBS = set(
    "container compose stop kill pause start unpause restart exec run ps "
    "logs inspect cp rm images image pull push network volume system info "
    "version events wait top stats update create build tag save load "
    "attach port rename commit diff export import login logout search "
    "context swarm service stack node secret config plugin buildx".split()
)
DOCKER_OPT_ARG = {"-H", "--host", "-c", "--context", "--config", "-l", "--log-level"}
COMPOSE_SUBS = set(
    "stop down kill pause start up restart unpause exec run ps logs pull "
    "push config ls rm create build images port top events cp wait "
    "watch attach scale stats version".split()
)
STOP_SUBS = {"stop", "kill", "pause"}
START_SUBS = {"start", "unpause", "restart"}
COMPOSE_STOP = {"stop", "down", "kill", "pause"}
COMPOSE_START = {"start", "up", "restart", "unpause"}
API_RE = re.compile(r"/containers/[^/\s\"']+/(stop|kill|pause|start|unpause|restart)\b")
SHELLS = {"sh", "bash", "ash", "dash", "zsh"}
WRAPPERS = {
    "sudo", "exec", "env", "time", "command", "nice", "nohup", "timeout",
    "xargs", "then", "else", "elif", "do", "if", "while", "until",
    "builtin", "setsid", "stdbuf", "ionice", "!",
}
# Wrapper options that take a separate value.
WRAPPER_OPT_ARG = {
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a"},
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-U", "-r", "-t", "-D", "-R", "-T"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e"},
}
# Shell options that take a separate value.
SHELL_OPT_ARG = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
SAFE_PATH_RE = re.compile(r"[A-Za-z0-9_./-]+")
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "{", "}", ";;", "|&"}
ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SCRIPT_VAR_RE = re.compile(
    r"^\s*(?:export\s+|local\s+|readonly\s+|declare\s+(?:-\w+\s+)*)?"
    r"([A-Za-z_][A-Za-z0-9_]*)=(.*)$"
)
VAR_RE = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}]*))?\}"
    r"|([A-Za-z_][A-Za-z0-9_]*)|(\$))"
)
SSH_KEYCHECK_RE = re.compile(r"StrictHostKeyChecking[\"']?(?:\s*=\s*|\s+)[\"']?(no|off)\b", re.I)
SSH_KNOWNHOSTS_RE = re.compile(r"UserKnownHostsFile[\"']?(?:\s*=\s*|\s+)[\"']?/dev/null\b", re.I)
TRUE_WORDS = {"true", "1", "yes", "on"}
SOCKET_TARGETS = {"/var/run/docker.sock", "/run/docker.sock"}


def interp(text, env, dollar_escape=True):
    """Expand ${VAR}, ${VAR:-x} and $VAR. Return (text, missing names)."""
    missing = []

    def rep(m):
        if m.group(5):
            return "$" if dollar_escape else "$$"
        name = m.group(1) or m.group(4)
        op, arg = m.group(2), m.group(3) or ""
        val = env.get(name)
        if op == ":-":
            return val if val else arg
        if op == "-":
            return val if val is not None else arg
        if op == ":+":
            return arg if val else ""
        if op == "+":
            return arg if val is not None else ""
        if val is None or (op == ":?" and val == ""):
            missing.append(name)
            return ""
        return val

    return VAR_RE.sub(rep, text), missing


def parse_env_text(text):
    """Parse a .env or env_file body into a dict."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, val = line.partition("=")
        key = key.strip()
        if not sep or not re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", key):
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].rstrip()
        out[key] = val
    return out


def yaml_line(err):
    for attr in ("problem_mark", "context_mark"):
        mark = getattr(err, attr, None)
        if mark is not None and getattr(mark, "line", None) is not None:
            return mark.line + 1
    return None


def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


class Mount:
    def __init__(self, target, kind, source=None, local=None, reason=None):
        self.target = target
        self.kind = kind
        self.source = source
        self.local = local
        self.reason = reason


class Hook:
    def __init__(self, cfg, label, prep, level, when, states, run):
        self.cfg = cfg
        self.label = label
        self.prep = prep
        self.level = level
        self.when = when
        self.states = states
        self.run = run
        self.stops = []
        self.starts = False
        self.uses_cli = False
        self.uses_api = False


class Report:
    def __init__(self):
        self.problems = []
        self.notes = []
        self.unchecked = []

    @staticmethod
    def _add(bucket, msg):
        if msg not in bucket:
            bucket.append(msg)

    def problem(self, check, msg):
        self._add(self.problems, f"PROBLEM [{check}] {msg}")

    def note(self, check, msg):
        self._add(self.notes, f"note [{check}] {msg}")

    def skip(self, msg):
        self._add(self.unchecked, f"not checked: {msg}")


class Checker:
    def __init__(self, root, host_dir, report):
        self.root = root
        self.host_dir = host_dir.rstrip("/") if host_dir else None
        self.r = report
        self.mounts = []
        self.env = {}
        self.env_unknown = set()
        self.seen_scripts = set()
        self.seen_compose = set()
        self.tainted = set()

    # ---- files ----------------------------------------------------------

    def safe(self, path):
        """Return path if it stays inside the project folder, else None."""
        real = os.path.realpath(path)
        if real == self.root or real.startswith(self.root + os.sep):
            return path
        return None

    def disp(self, local):
        rel = os.path.relpath(local, self.root)
        return rel if not rel.startswith("..") else local

    def read(self, local):
        """Read a text file inside the project; None if not possible."""
        if self.safe(local) is None or not os.path.isfile(local):
            return None
        try:
            with open(local, "rb") as fh:
                data = fh.read(MAX_READ + 1)
        except OSError:
            return None
        if len(data) > MAX_READ or b"\0" in data:
            return None
        return data.decode("utf-8", errors="replace")

    def load_yaml(self, local, label, include_ctx=None):
        """Parse YAML. Errors are reported by file and line only."""
        text = self.read(local)
        if text is None:
            self.r.skip(f"{label}: could not read it")
            return None
        yaml = ruamel.yaml.YAML(typ="safe", pure=True)
        yaml.Constructor = make_constructor(self, local, include_ctx)
        try:
            return yaml.load(text)
        except ruamel.yaml.YAMLError as err:
            line = yaml_line(err)
            where = f" at line {line}" if line else ""
            self.r.skip(f"{label}: YAML error{where}")
        except RecursionError:
            self.r.skip(f"{label}: includes nest too deeply")
        except Exception as err:  # noqa: BLE001
            self.r.skip(f"{label}: could not parse it ({type(err).__name__})")
        return None

    # ---- volumes --------------------------------------------------------

    def host_to_local(self, src):
        if src.startswith("~"):
            return None, "a home-relative host path"
        if os.path.isabs(src):
            hd = self.host_dir
            if hd and (src == hd or src.startswith(hd + "/")):
                path = os.path.join(self.root, os.path.relpath(src, hd))
            else:
                return None, "an absolute host path outside the project (pass --host-dir)"
        else:
            path = os.path.join(self.root, src)
        path = os.path.normpath(path)
        if self.safe(path) is None:
            return None, "a host path outside the project folder"
        return path, None

    def find_mount(self, cpath):
        best = None
        for m in self.mounts:
            t = m.target
            if cpath == t or cpath.startswith(t.rstrip("/") + "/") or t == "/":
                if best is None or len(t) > len(best.target):
                    best = m
        return best

    def to_local(self, cpath):
        """Map a container path to a readable local path, or (None, why)."""
        m = self.find_mount(cpath)
        if m is None:
            return None, "not mounted"
        if m.local is None:
            return None, m.reason or f"{m.kind} mount"
        rel = cpath[len(m.target):].lstrip("/")
        path = os.path.normpath(os.path.join(m.local, rel))
        if self.safe(path) is None:
            return None, "outside the project folder"
        return path, None

    def add_volumes(self, svc_name, volumes, env):
        for idx, vol in enumerate(as_list(volumes)):
            where = f"service {svc_name} volumes[{idx}]"
            if isinstance(vol, str):
                text, missing = interp(vol, env)
                if missing:
                    self.r.skip(f"{where}: unset variable(s) {', '.join(sorted(set(missing)))} (add them to .env)")
                    continue
                parts = text.split(":")
                if len(parts) == 1:
                    self.mounts.append(Mount(parts[0].rstrip("/") or "/", "anonymous volume"))
                    continue
                src, target = parts[0], parts[1]
                kind = "bind" if (src.startswith((".", "/", "~")) or "/" in src) else "volume"
            elif isinstance(vol, dict):
                kind = str(vol.get("type", "volume"))
                src, m1 = interp(str(vol.get("source", "") or ""), env)
                target, m2 = interp(str(vol.get("target", "") or ""), env)
                if m1 or m2:
                    self.r.skip(f"{where}: unset variable(s) {', '.join(sorted(set(m1 + m2)))}")
                    continue
            else:
                continue
            target = os.path.normpath(target) if target else ""
            if not target.startswith("/"):
                self.r.skip(f"{where}: unclear target path")
                continue
            if kind == "bind":
                local, why = self.host_to_local(src)
                self.mounts.append(Mount(target, kind, src, local, why))
            else:
                self.mounts.append(Mount(target, f"{kind} '{src}'" if src else kind))

    # ---- hooks ----------------------------------------------------------

    def analyse_text(self, text, hook, origin, depth, vars_):
        vars_ = dict(vars_)
        lines = text.replace("\\\n", " ").splitlines()
        for line in lines:
            m = SCRIPT_VAR_RE.match(line)
            if m:
                try:
                    toks = shlex.split(m.group(2), comments=True)
                except ValueError:
                    toks = m.group(2).split()
                raw = toks[0] if toks else ""
                val, missing = interp(raw, vars_, dollar_escape=False)
                if missing:
                    vars_.pop(m.group(1), None)
                else:
                    vars_[m.group(1)] = val
        cwd = None
        for line in lines:
            if API_RE.search(line):
                for act in API_RE.findall(line):
                    if act in STOP_SUBS:
                        hook.stops.append(origin)
                    else:
                        hook.starts = True
                hook.uses_api = True
            for seg in segments(line):
                cwd = self.analyse_segment(seg, hook, origin, depth, vars_, cwd)

    def expand(self, token, vars_):
        if "$" not in token:
            return token
        val, missing = interp(token, vars_, dollar_escape=False)
        if missing or "$" in val:
            return None
        self.taint(val)
        return val

    def taint(self, val):
        """Remember a value built from variables; it is never printed."""
        if val:
            self.tainted.add(val)
            self.tainted.add(os.path.normpath(val))

    def show(self, path):
        """A hook-derived path, or a placeholder if it may hold a secret."""
        if not SAFE_PATH_RE.fullmatch(path) or any(t in path for t in self.tainted):
            return "<a path set by a variable>"
        return path

    def analyse_segment(self, seg, hook, origin, depth, vars_, cwd):
        idx = command_index(seg)
        if idx is None:
            return cwd
        raw = seg[idx]
        args = seg[idx + 1:]
        cmd = self.expand(raw, vars_)
        if cmd is None:
            self.r.skip(f"{origin}: runs a command named by an unknown variable")
            return cwd
        base = os.path.basename(cmd)
        if base == "cd":
            target = self.expand(args[0], vars_) if args else None
            return os.path.normpath(target) if target and target.startswith("/") else None
        if base in ("docker", "docker-compose"):
            self.analyse_docker(base, args, hook, origin, vars_, cwd)
            return cwd
        if base in SHELLS:
            # Flags may be combined (-ec) or take a value (-o pipefail).
            c_mode, operand, i = False, None, 0
            while i < len(args):
                a = args[i]
                if a == "--":
                    operand = args[i + 1] if i + 1 < len(args) else None
                    break
                if a in SHELL_OPT_ARG:
                    i += 2
                    continue
                if a.startswith("--"):
                    i += 1
                    continue
                if len(a) > 1 and a[0] in "-+":
                    if a[0] == "-" and "c" in a[1:]:
                        c_mode = True
                    i += 2 if a[-1] in "oO" else 1
                    continue
                operand = a
                break
            if operand is None:
                return cwd
            if c_mode:
                self.analyse_text(operand, hook, origin, depth, vars_)
            else:
                self.follow_script(operand, hook, origin, depth, vars_)
            return cwd
        if base in ("source", "."):
            if args:
                self.follow_script(args[0], hook, origin, depth, vars_)
            return cwd
        if cmd.startswith("/") or cmd.startswith("./") or cmd.startswith("~"):
            self.follow_script(cmd, hook, origin, depth, vars_)
        return cwd

    def follow_script(self, token, hook, origin, depth, vars_):
        path = self.expand(token, vars_)
        if path is None:
            self.r.skip(f"{origin}: runs a script named by an unknown variable")
            return
        if not path.startswith("/"):
            self.r.skip(f"{origin}: runs a script by a relative path")
            return
        path = os.path.normpath(path)
        mount = self.find_mount(path)
        if mount is None:
            # Not mounted: fine if the image ships it, else it is missing.
            if not os.path.exists(path):
                self.r.problem("C", f"{origin}: runs {self.show(path)}, which is not mounted in the borgmatic container")
            return
        local, why = self.to_local(path)
        if local is None:
            self.r.skip(f"{origin}: script {self.show(path)} ({why})")
            return
        if not os.path.exists(local):
            self.r.problem("C", f"{origin}: runs {self.show(path)}, but {self.show(self.disp(local))} does not exist in the mounted folder")
            return
        key = (path, hook.label, hook.cfg)
        if key in self.seen_scripts or depth >= MAX_DEPTH:
            return
        self.seen_scripts.add(key)
        text = self.read(local)
        if text is None:
            self.r.skip(f"{origin}: could not read script {self.show(path)}")
            return
        first = text.split("\n", 1)[0]
        if first.startswith("#!") and not any(s in first for s in SHELLS):
            self.r.skip(f"{origin}: script {self.show(path)} is not a shell script")
            return
        self.analyse_text(text, hook, f"{origin} via {self.show(path)}", depth + 1, vars_)

    def analyse_docker(self, base, args, hook, origin, vars_, cwd):
        hook.uses_cli = True
        words = list(args)
        if base == "docker":
            i, sub = 0, None
            while i < len(words):
                w = words[i]
                if w in DOCKER_OPT_ARG:
                    i += 2
                    continue
                if w.startswith("-") or w not in DOCKER_SUBS:
                    i += 1
                    continue
                if w == "container":
                    i += 1
                    continue
                sub = w
                break
            if sub is None:
                return
            if sub != "compose":
                if sub in STOP_SUBS:
                    hook.stops.append(origin)
                elif sub in START_SUBS:
                    hook.starts = True
                return
            words = words[i + 1:]
        files, envfiles, pdir, name, sub = [], [], None, None, None
        i = 0
        while i < len(words):
            w = words[i]
            opt, eq, val = w.partition("=")
            if opt in ("-f", "--file", "--project-directory", "--env-file", "-p", "--project-name"):
                if not eq:
                    val = words[i + 1] if i + 1 < len(words) else ""
                    i += 1
                val = self.expand(val, vars_)
                if val is None:
                    self.r.skip(f"{origin}: docker compose path or name uses an unknown variable")
                    return
                if opt in ("-f", "--file"):
                    files.append(val)
                elif opt == "--env-file":
                    envfiles.append(val)
                elif opt == "--project-directory":
                    pdir = val
                else:
                    name = val
            elif w in COMPOSE_SUBS:
                sub = w
                break
            i += 1
        if sub in COMPOSE_STOP:
            hook.stops.append(origin)
        elif sub in COMPOSE_START:
            hook.starts = True
        if not files and "COMPOSE_FILE" in vars_:
            files = [f for f in vars_["COMPOSE_FILE"].split(":") if f]
            for f in files:
                self.taint(f)
        base_dir = pdir or cwd
        if base_dir and not base_dir.startswith("/"):
            base_dir = os.path.normpath(os.path.join(cwd, base_dir)) if cwd else None
        if not files and not base_dir:
            if not name:
                self.r.skip(f"{origin}: docker compose without --project-directory, -f or cd")
            return
        resolved = []
        for f in files:
            if not f.startswith("/"):
                if not base_dir:
                    self.r.skip(f"{origin}: relative compose file with no known directory")
                    return
                f = os.path.join(base_dir, f)
            resolved.append(os.path.normpath(f))
        self.check_compose_project(origin, base_dir, resolved, envfiles)

    # ---- check C: compose projects used by hooks ---------------------------

    def check_compose_project(self, origin, pdir, files, envfiles):
        if pdir and self.find_mount(pdir) is None:
            self.r.problem("C", f"{origin}: compose project {self.show(pdir)} is not mounted in the borgmatic container")
            return
        for ef in envfiles:
            self.needed_file(ef if ef.startswith("/") else os.path.join(pdir or "/", ef),
                             f"--env-file of {origin}")
        if files:
            for f in files:
                self.check_compose_file(f, origin, 0)
            return
        local, why = self.to_local(pdir)
        if local is None:
            self.r.skip(f"{origin}: contents of compose project {self.show(pdir)} ({why})")
            return
        if not os.path.isdir(local):
            self.r.skip(f"{origin}: compose project {self.show(pdir)} maps to {self.show(self.disp(local))}, which is not in the checked folder")
            return
        # The stack's own .env may set COMPOSE_FILE.
        dotenv = parse_env_text(self.read(os.path.join(local, ".env")) or "")
        if dotenv.get("COMPOSE_FILE"):
            sep = dotenv.get("COMPOSE_PATH_SEPARATOR") or ":"
            for f in dotenv["COMPOSE_FILE"].split(sep):
                if f:
                    self.check_compose_file(f if f.startswith("/") else os.path.join(pdir, f), origin, 0)
            return
        for name in COMPOSE_NAMES:
            if os.path.isfile(os.path.join(local, name)):
                self.check_compose_file(os.path.join(pdir, name), origin, 0)
                stem, ext = os.path.splitext(name)
                for oext in (ext, ".yml" if ext == ".yaml" else ".yaml"):
                    if os.path.isfile(os.path.join(local, f"{stem}.override{oext}")):
                        self.check_compose_file(os.path.join(pdir, f"{stem}.override{oext}"), origin, 0)
                        break
                return
        self.r.problem("C", f"{origin}: no compose file in {self.show(pdir)} inside the borgmatic container")

    def needed_file(self, cpath, what):
        cpath = os.path.normpath(cpath)
        if self.find_mount(cpath) is None:
            self.r.problem("C", f"{self.show(cpath)} ({what}) is not mounted in the borgmatic container")
            return False
        return True

    def check_compose_file(self, cpath, origin, depth):
        cpath = os.path.normpath(cpath)
        if cpath in self.seen_compose or depth >= MAX_DEPTH:
            return
        self.seen_compose.add(cpath)
        if not self.needed_file(cpath, f"compose file used by {origin}"):
            return
        local, why = self.to_local(cpath)
        if local is None:
            self.r.skip(f"{origin}: compose file {self.show(cpath)} ({why})")
            return
        if not os.path.isfile(local):
            self.r.skip(f"{origin}: compose file {self.show(cpath)} maps to {self.show(self.disp(local))}, which is not in the checked folder")
            return
        data = self.load_yaml(local, f"compose file {self.show(cpath)}")
        if not isinstance(data, dict):
            return
        cdir = os.path.dirname(cpath)
        dotenv = parse_env_text(self.read(os.path.join(os.path.dirname(local), ".env")) or "")

        def resolve(p, what):
            val, missing = interp(str(p), dotenv)
            if missing:
                self.r.skip(f"{what} in compose file {self.show(cpath)}: unset variable(s) {', '.join(sorted(set(missing)))}")
                return None
            return os.path.normpath(val if val.startswith("/") else os.path.join(cdir, val))

        for item in as_list(data.get("include")):
            paths, envs = [], []
            if isinstance(item, str):
                paths = [item]
            elif isinstance(item, dict):
                paths = as_list(item.get("path"))
                envs = as_list(item.get("env_file"))
            for p in paths:
                full = resolve(p, "include")
                if full:
                    self.check_compose_file(full, origin, depth + 1)
            for e in envs:
                full = resolve(e, "include env_file")
                if full:
                    self.needed_file(full, f"include env_file in compose file {self.show(cpath)}")
        services = data.get("services")
        if not isinstance(services, dict):
            return
        for sname, svc in services.items():
            if not isinstance(svc, dict):
                continue
            for e in as_list(svc.get("env_file")):
                if isinstance(e, dict):
                    if e.get("required") is False:
                        continue
                    e = e.get("path")
                if not e:
                    continue
                full = resolve(e, f"env_file of service {sname}")
                if full:
                    self.needed_file(full, f"env_file of service {sname} in compose file {self.show(cpath)}")
            ext = svc.get("extends")
            if isinstance(ext, dict) and ext.get("file"):
                full = resolve(ext["file"], f"extends of service {sname}")
                if full:
                    self.check_compose_file(full, origin, depth + 1)

    # ---- config files ---------------------------------------------------

    def include_file(self, name, from_local):
        """Load a borgmatic !include target; return data or {}."""
        label = f"!include {name} in {self.disp(from_local)}"
        if os.path.isabs(name):
            local, why = self.to_local(os.path.normpath(name))
            if local is None:
                self.r.skip(f"{label} ({why})")
                return {}
        else:
            local = os.path.normpath(os.path.join(os.path.dirname(from_local), name))
            if self.safe(local) is None:
                self.r.skip(f"{label} (outside the project folder)")
                return {}
        if not os.path.isfile(local):
            self.r.skip(f"{label} (file not found in the checked folder)")
            return {}
        data = self.load_yaml(local, self.disp(local), include_ctx=True)
        return data if data is not None else {}

    def config_files(self, overrides):
        if overrides:
            return overrides
        found = []
        m = self.find_mount("/etc/borgmatic.d")
        subs = [x for x in self.mounts if x.target.startswith("/etc/borgmatic.d/")]
        if m is None and not subs:
            self.r.skip("no borgmatic config is mounted at /etc/borgmatic.d")
            return []
        if m is not None and m.target == "/etc/borgmatic.d":
            local, why = self.to_local("/etc/borgmatic.d")
            if local is None:
                self.r.skip(f"config folder /etc/borgmatic.d ({why})")
            elif os.path.isfile(local):
                found.append(local)
            elif os.path.isdir(local):
                for name in sorted(os.listdir(local)):
                    p = os.path.join(local, name)
                    if not name.endswith((".yaml", ".yml")):
                        continue
                    if self.safe(p) is None:
                        self.r.skip(f"{self.disp(p)}: points outside the project folder")
                    elif os.path.isfile(p):
                        found.append(p)
            else:
                self.r.skip(f"config folder /etc/borgmatic.d maps to {self.disp(local)}, which is not in the checked folder")
        for sub in subs:
            if sub.target.endswith((".yaml", ".yml")):
                local, why = self.to_local(sub.target)
                if local and os.path.isfile(local):
                    found.append(local)
                else:
                    self.r.skip(f"config file {sub.target} ({why or 'not in the checked folder'})")
        if not found and not self.r.unchecked:
            self.r.skip("no *.yaml config files in /etc/borgmatic.d")
        return found

    def hooks_of(self, cfg_label, cfg, prefix=""):
        """Return hooks, with legacy options mapped as borgmatic 2 does."""
        hooks = []
        for i, item in enumerate(as_list(cfg.get("commands"))):
            if not isinstance(item, dict):
                continue
            prep = "before" if "before" in item else "after" if "after" in item else None
            if prep is None:
                continue
            level = str(item.get(prep))
            when = item.get("when")
            states = item.get("states")
            hooks.append(Hook(
                cfg_label, f"{prefix}commands[{i}] ({prep}: {level})", prep, level,
                frozenset(map(str, when)) if isinstance(when, list) else None,
                frozenset(map(str, states)) if isinstance(states, list) else None,
                as_list(item.get("run")),
            ))
        if prefix:
            return hooks
        for prep in ("before", "after"):
            key = f"{prep}_actions"
            if cfg.get(key):
                hooks.append(Hook(cfg_label, key, prep, "repository", None, None, as_list(cfg[key])))
            for action in ("create", "prune", "compact", "check", "extract"):
                key = f"{prep}_{'backup' if action == 'create' else action}"
                if cfg.get(key):
                    hooks.append(Hook(cfg_label, key, prep, "action", frozenset([action]), None, as_list(cfg[key])))
            key = f"{prep}_everything"
            if cfg.get(key):
                hooks.append(Hook(cfg_label, key, prep, "everything", frozenset(["create"]), None, as_list(cfg[key])))
        if cfg.get("on_error"):
            hooks.append(Hook(cfg_label, "on_error", "after", "error",
                              frozenset(["create", "prune", "compact", "check"]), None,
                              as_list(cfg["on_error"])))
        return hooks

    def check_config(self, local):
        label = self.disp(local)
        cfg = self.load_yaml(local, label, include_ctx=True)
        if cfg is None:
            return
        if not isinstance(cfg, dict):
            self.r.skip(f"{label}: not a mapping")
            return
        for section in LEGACY_SECTIONS:
            if isinstance(cfg.get(section), dict):
                for k, v in cfg[section].items():
                    cfg.setdefault(k, v)
        env_vars = {k: v for k, v in self.env.items() if v is not None}
        top = self.hooks_of(label, cfg)
        # A repository's own "commands:" replace the top-level ones for
        # that repository (repository and action levels). Overrides of
        # the top-level "commands" do not clear them.
        repo_scopes = []
        for ri, repo in enumerate(as_list(cfg.get("repositories"))):
            if isinstance(repo, dict) and isinstance(repo.get("commands"), list):
                repo_scopes.append(self.hooks_of(label, repo, f"repositories[{ri}]."))
        hooks = top + [h for scope in repo_scopes for h in scope]
        for hook in hooks:
            for j, cmd in enumerate(hook.run):
                origin = f"{label} {hook.label} run[{j}]"
                self.analyse_text(str(cmd), hook, origin, 0, env_vars)
        self.check_a_b(top)
        outer = [h for h in top if h.level in ("everything", "configuration", "error")]
        for scope in repo_scopes:
            self.check_a_b(outer + scope)
        self.check_docker_access(hooks)
        # D: ssh_command, top level and per repository
        ssh_opts = [("ssh_command", cfg.get("ssh_command"))]
        for ri, repo in enumerate(as_list(cfg.get("repositories"))):
            if isinstance(repo, dict):
                ssh_opts.append((f"repositories[{ri}].ssh_command", repo.get("ssh_command")))
        for key, ssh in ssh_opts:
            if not isinstance(ssh, str):
                continue
            val, missing = interp(ssh, env_vars, dollar_escape=False)
            if missing:
                self.r.skip(f"{label}: {key} uses unset variable(s) {', '.join(sorted(set(missing)))}")
            elif SSH_KEYCHECK_RE.search(val) or SSH_KNOWNHOSTS_RE.search(val):
                self.r.problem("D", f"{label}: {key} turns off SSH host key checking")
        # E: literal passphrase
        pw = cfg.get("encryption_passphrase")
        if pw is not None and not (isinstance(pw, str) and "${" in pw):
            self.r.note("E", f"{label}: encryption_passphrase is written in the config; `borgmatic config show` prints it")

    def check_a_b(self, hooks):
        stoppers = [h for h in hooks if h.prep == "before" and h.stops]
        starters = [h for h in hooks if h.prep == "after" and h.starts]
        for h in stoppers:
            where = f"{h.cfg} {h.label}"
            via = sorted({o for o in h.stops if " via " in o})
            via_txt = f" (via {', '.join(o.split(' via ', 1)[1] for o in via)})" if via else ""
            # A: fires for non-backup commands?
            if h.level in LEVEL_RANK and h.level != "data_source_dumps":
                actions = h.when if h.when is not None else ALL_ACTIONS
                extra = sorted(actions - {"create"})
                if extra:
                    if h.label == "before_actions":
                        why = ("legacy before_actions runs for every action, "
                               "and --commands '[]' does not turn it off")
                    elif h.when is None:
                        why = "it has no 'when', so repo-list, list, info, borg and config show also run it"
                    else:
                        why = f"its 'when' includes {', '.join(extra)}"
                    if h.label.startswith("repositories["):
                        why += "; --commands '[]' does not clear per-repository hooks"
                    self.r.problem("A", f"{where}: stops containers{via_txt}; {why}. Limit it to when: [create].")
            # B: in 2.2.2 a failed before-everything hook returns
            # without running any after-everything hook.
            if h.level == "everything":
                self.r.problem("B", f"{where}: stops containers{via_txt} at the everything level; "
                               "if a before-everything hook fails, borgmatic runs no after hook, "
                               "so they stay stopped. Use before: configuration with when: [create].")
                continue
            # B: something starts them again, also on failure?
            need = h.when if h.when is not None else ALL_ACTIONS
            rank = LEVEL_RANK.get(h.level, 3)

            def covers(s):
                return s.when is None or need <= s.when

            fail_ok = finish_ok = False
            reasons = set()
            for s in starters:
                if not covers(s):
                    reasons.add("actions")
                    continue
                if s.level == "error":
                    if rank >= 1:
                        fail_ok = True
                    continue
                if s.states is None or "finish" in s.states:
                    finish_ok = True
                if s.states is not None and "fail" not in s.states:
                    reasons.add("states")
                elif LEVEL_RANK.get(s.level, 9) > rank:
                    reasons.add("level")
                else:
                    fail_ok = True
            if not starters:
                self.r.problem("B", f"{where}: stops containers{via_txt}, but no after hook starts them again")
            elif not fail_ok:
                if "states" in reasons:
                    why = "the after hook that starts them lacks 'fail' in states"
                elif "level" in reasons:
                    why = (f"the after hook that starts them is at an inner level, "
                           f"so a failure outside it skips it (use after: {h.level})")
                else:
                    why = "no after hook that starts them runs for the same actions"
                self.r.problem("B", f"{where}: stops containers{via_txt}, but a failed run leaves them stopped: {why}")
            elif not finish_ok:
                self.r.problem("B", f"{where}: stops containers{via_txt}, but only an error hook starts them; a good run leaves them stopped")

    def check_docker_access(self, hooks):
        cli = [h for h in hooks if h.uses_cli]
        api = [h for h in hooks if h.uses_api]
        if not cli and not api:
            return
        socket = any(m.target in SOCKET_TARGETS for m in self.mounts) or bool(self.env.get("DOCKER_HOST"))
        if not socket and "DOCKER_HOST" not in self.env_unknown:
            first = (cli or api)[0]
            self.r.problem("C", f"{first.cfg} {first.label}: uses Docker, but the borgmatic service mounts no Docker socket and sets no DOCKER_HOST")
        if cli:
            val = self.env.get("DOCKERCLI")
            if "DOCKERCLI" in self.env_unknown:
                self.r.skip("DOCKERCLI value comes from the shell environment")
            elif (val or "").strip().lower() not in TRUE_WORDS:
                self.r.problem("C", f"{cli[0].cfg} {cli[0].label}: runs docker, but DOCKERCLI is not set to true on the borgmatic service")


def make_constructor(checker, from_local, include_ctx):
    """A safe constructor that tolerates borgmatic and compose tags."""

    class Constructor(ruamel.yaml.SafeConstructor):
        def flatten_mapping(self, node):
            if include_ctx:
                rep = ruamel.yaml.representer.SafeRepresenter()
                for i, (k, v) in enumerate(node.value):
                    if k.tag == "tag:yaml.org,2002:merge" and v.tag == "!include":
                        node.value[i] = (k, rep.represent_data(self.construct_object(v)))
            super().flatten_mapping(node)
            if include_ctx and deep_merge_nodes is not None:
                node.value = deep_merge_nodes(node.value)

    def any_tag(loader, _suffix, node):
        if isinstance(node, MappingNode):
            return loader.construct_mapping(node, deep=True)
        if isinstance(node, SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_scalar(node)

    def include(loader, node):
        if isinstance(node, ScalarNode):
            return checker.include_file(str(node.value), from_local)
        if isinstance(node, SequenceNode):
            return [checker.include_file(str(n.value), from_local)
                    for n in reversed(node.value) if isinstance(n, ScalarNode)]
        checker.r.skip(f"{checker.disp(from_local)}: !include with an unexpected value")
        return {}

    Constructor.add_multi_constructor("!", any_tag)
    if include_ctx:
        Constructor.add_constructor("!include", include)
    return Constructor


def segments(line):
    """Split a shell line into simple commands (lists of words)."""
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = line.split()
    out, cur = [], []
    for t in tokens:
        if t in SEPARATORS or set(t) <= set(";&|()"):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def command_index(seg):
    i = 0
    while i < len(seg):
        t = seg[i]
        if ASSIGN_RE.match(t):
            i += 1
            continue
        base = os.path.basename(t)
        if base in WRAPPERS:
            i += 1
            takes_arg = WRAPPER_OPT_ARG.get(base, set())
            while i < len(seg) and seg[i].startswith("-"):
                if seg[i] in takes_arg:
                    i += 1
                i += 1
            if base == "timeout" and i < len(seg):
                i += 1
            continue
        return i
    return None


def load_compose(checker, files, dotenv):
    """Merge services from compose files and their includes."""
    services = {}

    def merge(name, svc, origin):
        cur = services.setdefault(name, {"volumes": {}, "env": {}, "env_file": [], "origin": origin})
        if "image" in svc:
            cur["image"] = svc["image"]
        if "extends" in svc:
            cur["extends"] = True
        for vol in as_list(svc.get("volumes")):
            key = vol.split(":")[1] if isinstance(vol, str) and ":" in vol else (
                vol.get("target") if isinstance(vol, dict) else vol)
            cur["volumes"][str(key)] = vol
        env = svc.get("environment")
        if isinstance(env, dict):
            for k, v in env.items():
                cur["env"][str(k)] = None if v is None else str(v)
        else:
            for item in as_list(env):
                k, sep, v = str(item).partition("=")
                cur["env"][k] = v if sep else None
        cur["env_file"].extend(as_list(svc.get("env_file")))

    def load(local, depth):
        if depth > MAX_DEPTH:
            return
        data = checker.load_yaml(local, checker.disp(local))
        if not isinstance(data, dict):
            return
        for item in as_list(data.get("include")):
            paths = [item] if isinstance(item, str) else as_list(item.get("path")) if isinstance(item, dict) else []
            for p in paths:
                p, missing = interp(str(p), dotenv)
                if missing:
                    checker.r.skip(f"include in {checker.disp(local)}: unset variable(s)")
                    continue
                inc = os.path.normpath(os.path.join(os.path.dirname(local), p))
                if checker.safe(inc) and os.path.isfile(inc):
                    load(inc, depth + 1)
                else:
                    checker.r.skip(f"include {p} in {checker.disp(local)}: not in the checked folder")
        svcs = data.get("services")
        if isinstance(svcs, dict):
            for name, svc in svcs.items():
                if isinstance(svc, dict):
                    merge(str(name), svc, checker.disp(local))

    for f in files:
        load(f, 0)
    return services


def run_service(root, args, report, name, svc, dotenv, configs):
    ck = Checker(root, args.host_dir, report)
    if svc.get("extends"):
        report.skip(f"service {name} uses extends; its inherited settings were not read")
    vols = list(svc["volumes"].values())
    ck.add_volumes(name, vols, dotenv)
    # Service environment: env_file first, then environment.
    for idx, ef in enumerate(svc["env_file"]):
        required = True
        if isinstance(ef, dict):
            required = ef.get("required", True) is not False
            ef = ef.get("path")
        if not ef:
            continue
        ef, missing = interp(str(ef), dotenv)
        local = None if missing else ck.safe(os.path.normpath(os.path.join(root, ef)))
        text = ck.read(local) if local else None
        if text is None:
            if required:
                report.skip(f"service {name} env_file[{idx}]: could not read it")
            continue
        ck.env.update(parse_env_text(text))
    for key, val in svc["env"].items():
        if val is None:
            if key in dotenv:
                ck.env[key] = dotenv[key]
            else:
                ck.env_unknown.add(key)
            continue
        out, missing = interp(val, dotenv)
        if missing:
            ck.env_unknown.add(key)
            ck.env.pop(key, None)
        else:
            ck.env[key] = out
    # D: BORG_RSH and ssh config
    rsh = ck.env.get("BORG_RSH")
    if "BORG_RSH" in ck.env_unknown:
        report.skip(f"service {name}: BORG_RSH value is not known")
    elif rsh and (SSH_KEYCHECK_RE.search(rsh) or SSH_KNOWNHOSTS_RE.search(rsh)):
        report.problem("D", f"service {name}: BORG_RSH turns off SSH host key checking")
    if ck.find_mount("/root/.ssh/config"):
        local, why = ck.to_local("/root/.ssh/config")
        if local is None:
            report.skip(f"ssh config at /root/.ssh ({why})")
        else:
            text = ck.read(local) if os.path.exists(local) else ""
            if text is None:
                report.skip(f"could not read ssh config {ck.disp(local)}")
            else:
                if SSH_KEYCHECK_RE.search(text) or SSH_KNOWNHOSTS_RE.search(text):
                    report.problem("D", f"{ck.disp(local)} (mounted at /root/.ssh/config) turns off SSH host key checking")
                if re.search(r"^\s*Include\s", text, re.M | re.I):
                    report.skip(f"{ck.disp(local)}: Include lines were not followed")
    # E: inline BORG_PASSPHRASE
    if ck.env.get("BORG_PASSPHRASE"):
        report.note("E", f"service {name}: BORG_PASSPHRASE is plain text in compose/.env and shows in docker inspect; BORG_PASSPHRASE_FILE with a secret avoids that")
    files = []
    for c in configs:
        p = os.path.normpath(os.path.join(root, c))
        if ck.safe(p) and os.path.isfile(p):
            files.append(p)
        else:
            report.skip(f"config {c}: not found in the project folder")
    if not configs:
        files = ck.config_files(None)
    for f in files:
        ck.check_config(f)
    return [ck.disp(f) for f in files]


def main(argv):
    parser = argparse.ArgumentParser(description="Static check of a borgmatic-docker compose project.")
    parser.add_argument("project", help="project folder (e.g. /project)")
    parser.add_argument("--compose", action="append", default=[], metavar="FILE",
                        help="compose file, relative to the project (repeatable)")
    parser.add_argument("--config", action="append", default=[], metavar="PATH",
                        help="borgmatic config file, relative to the project (repeatable)")
    parser.add_argument("--host-dir", metavar="DIR",
                        help="real host path of the project, to read absolute host paths under it")
    args = parser.parse_args(argv)

    root = os.path.realpath(args.project)
    if not os.path.isdir(root):
        print(f"error: {args.project} is not a folder")
        return 2
    if args.host_dir and not os.path.isabs(args.host_dir):
        print("error: --host-dir must be an absolute path")
        return 2
    report = Report()
    probe = Checker(root, args.host_dir, report)

    if args.compose:
        compose = []
        for c in args.compose:
            p = os.path.normpath(os.path.join(root, c))
            if probe.safe(p) is None or not os.path.isfile(p):
                print(f"error: compose file {c} not found in the project folder")
                return 2
            compose.append(p)
    else:
        compose = []
        for name in COMPOSE_NAMES:
            p = os.path.join(root, name)
            if os.path.isfile(p):
                compose.append(p)
                stem, ext = os.path.splitext(name)
                for oext in (ext, ".yml" if ext == ".yaml" else ".yaml"):
                    o = os.path.join(root, f"{stem}.override{oext}")
                    if os.path.isfile(o):
                        compose.append(o)
                        break
                break
        if not compose:
            print(f"error: no compose file found in {args.project} (use --compose)")
            return 2
    dotenv = parse_env_text(probe.read(os.path.join(root, ".env")) or "")
    services = load_compose(probe, compose, dotenv)
    picked = {}
    for name, svc in services.items():
        image, _ = interp(str(svc.get("image", "")), dotenv)
        if "borgmatic" in image:
            picked[name] = svc

    print(f"Project: {args.project}")
    print(f"Compose: {', '.join(probe.disp(c) for c in compose)}")
    if not picked:
        for line in report.unchecked:
            print(line)
        print("error: no service with a borgmatic image found")
        return 2
    for name, svc in picked.items():
        cfgs = run_service(root, args, report, name, svc, dotenv, args.config)
        print(f"Service: {name}; config: {', '.join(cfgs) or 'none'}")

    for line in report.problems + report.notes + report.unchecked:
        print(line)
    p, u = len(report.problems), len(report.unchecked)
    print(f"Result: {p} problem(s), {len(report.notes)} note(s), {u} not checked.")
    if p:
        return 1
    if u:
        print("Not all clear: some parts were not checked (see above).")
        return 2
    print("No problems found in what was checked.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        # Never print a traceback: it can quote file content.
        tb, line = exc.__traceback__, "?"
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == __file__:
                line = tb.tb_lineno
            tb = tb.tb_next
        print(f"error: internal error ({type(exc).__name__}, check.py line {line}); nothing was fully checked")
        sys.exit(2)
