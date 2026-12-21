# docker-borgmatic docs

The [project README](../README.md) is the quick reference. These pages go deeper on how the Docker image behaves. For anything that is borgmatic or Borg behaviour, they link to the [upstream borgmatic documentation](https://torsion.org/borgmatic/) instead of repeating it.

| Page | Covers |
| --- | --- |
| [Image and startup](image-and-startup.md) | How the image is built, what starts in what order, scheduling, and what the container touches (diagram) |
| [Environment options](options.md) | Every variable the image reads, boolean parsing, `STRICT_INIT` and failure handling |
| [SSH host key warnings](ssh-host-keys.md) | What is checked, the three settings, and what to do when a server's key changes |
| [A backup run](backup-run.md) | One scheduled run in time order (diagram), hooks, Docker CLI support, failure handling, and what `docker stop` really does (diagram) |
| [Secrets and restores](secrets-and-restores.md) | The two secret-file mechanisms and where each one is visible, plus the restore paths |
| [Guides](guides.md) | Docker socket proxy, container stop and start hooks, borgmatic's monitoring hooks, Apprise from the environment, snapshot tooling |

Each diagram is an SVG with a dark twin, in [`diagrams/`](diagrams/). Every arrow is numbered and each page with a diagram has an evidence table naming the file and line it comes from. A dotted arrow means no file in this repository shows it, so it is inferred. Line numbers refer to the repository at the commit this page was written.
