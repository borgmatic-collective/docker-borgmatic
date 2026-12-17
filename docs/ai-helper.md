# AI helper

[`skills/borgmatic-docker`](../skills/borgmatic-docker/SKILL.md) is an [Agent Skill](https://agentskills.io/specification): instructions an AI coding agent reads when you ask it for help with this image, plus a script that checks your setup. It is not part of borgmatic itself.

## What you need

- Docker, which you already have for the image.
- An AI tool that reads Agent Skills and can run shell commands.

Nothing else is installed. The checker uses the Python and YAML library inside `ghcr.io/borgmatic-collective/borgmatic`.

## Install

Copy the folder into your tool's skills directory. For Claude Code:

```bash
d=$(mktemp -d) && git clone --depth 1 https://github.com/borgmatic-collective/docker-borgmatic.git "$d" && mkdir -p ~/.claude/skills && cp -r "$d/skills/borgmatic-docker" ~/.claude/skills/
```

Many other tools, including Codex, read `~/.agents/skills/` instead; check your tool's documentation. To update, remove the installed folder and copy it again. Then ask, for example, "check my borgmatic setup".

## The checker on its own

You can run it without any AI tool; the command and exit codes are in [SKILL.md](../skills/borgmatic-docker/SKILL.md#check-the-setup).

It reads files only, in a container with no network and no Docker socket, and does not print secret values. It reads your compose file rather than running it, so it can miss things: what a hook script builds at run time, profiles or override files you do not pass with `--compose`, or anything outside the folder you mount. It says `not checked:` when it knows it missed something.

## What it does not protect against

The safety rules in the skill are instructions to the agent, not a sandbox. Your agent runs commands with your permissions, so keep its permission prompts on and read what you approve. Whatever the agent reads goes to your AI provider, which includes config files and logs if you let it read them.

Two things were tested against borgmatic 2.2.2, and CI repeats the test when the skill or the image changes:

- `repo-list` and `config show` run your `commands:` hooks (so do `list` and `info`, checked by hand but not in CI). `--commands '[]'` skips the top-level ones, but not per-repository `commands:` or the old `before_actions`-style options.
- `config show` prints the passphrase.
