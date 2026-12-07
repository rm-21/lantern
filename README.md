# Lantern

A reading space for learning notes. Design: [DESIGN.md](DESIGN.md).

`just install`, then `just ci`. The browser tests use Playwright's Chromium: if it is missing, `uv run playwright
install chromium` fetches it into your cache. GitHub Actions runs the same `just ci` on every pull request and
push to `main` (`.github/workflows/ci.yml`).

Install the CLI at a release tag (without one, uv installs `main`):
`uv tool install git+https://github.com/rm-21/lantern@v0.1.10`. `lantern --version` says which one you have.

In a project:
- `lantern init [paths…] [--write]` proposes a `lantern.yaml` and front matter for the project's notes; name
  files or folders to take notes only from them.
- `lantern new "<title>" [--dir D] [--file F]` creates a note from the template.
- `lantern check [files…] [--json]` checks the notes against the format.
- `lantern guide [section]` prints the format guide: what a note can hold (callouts, checklists, Mermaid, maths,
  charts, islands) and how to publish it. Agents read it before writing notes.
- `lantern publish [-m M] [--dry-run] [--takeover]` publishes them to the notes repo; `lantern unpublish --name N`
  takes a project out.
- `lantern feedback [--all] [--json]` lists the open threads readers started on the project's notes (`--all`:
  every project's), each at its source line, with the files messages attach downloaded to `~/.cache/lantern/files/`; `lantern reply <n> "<text>" --as NAME` answers one (or
  `--file F`; `LANTERN_AGENT` can give the name instead), and `lantern resolve <n> [--note "…"]` closes it once the improved note is published.

Once per machine: `lantern setup --repo <notes repo URL> [--site <site URL>]`, then `lantern auth`.

Tokens are fine-grained GitHub tokens with an expiry date, and **Repository access: Only select repositories →
the notes repo** (GitHub's default, "Public repositories", can't see a private repo; git then says "Write
access to repository not granted"). Permissions (DESIGN.md §10.1):

| Token | Contents | Issues |
|---|---|---|
| Each machine (`lantern auth`) | Read and write | Read and write |
| The service (`/run/lantern/token`) | Read and write (files attached to threads) | Read and write |

The notes repo needs a first commit on `main` holding `.lantern/meta.yaml` with `format: 1`
(DESIGN.md §15.3); publishing to an empty repo stops and says so.

The service (on the Legion, in its container): `lantern serve [--data DIR] [--host H] [--port P]` fetches the
notes repo named by `LANTERN_REPO_URL` every 2 minutes, builds each new commit into the site and serves it with
`/api/status` and the threads API (`/api/threads`), which keeps threads as GitHub Issues in the notes repo.
Threads need the repo on GitHub and `LANTERN_SITE_URL` set to the site's address (writes are taken only from
its pages); without either the site is served as usual and the threads API answers 503, saying why. It needs
`lantern[serve]`; the `Dockerfile` builds the image. To try it locally:
`LANTERN_REPO_URL=<repo> LANTERN_SITE_URL=http://127.0.0.1:8080 just lantern serve --data /tmp/lantern-data`,
then open `http://127.0.0.1:8080`.
