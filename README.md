# Lantern

A reading space for learning notes. Design: [DESIGN.md](DESIGN.md).

`just install`, then `just ci`. The browser tests use Playwright's Chromium: if it is missing, `uv run playwright
install chromium` fetches it into your cache.

In a project:
- `lantern init [--write]` proposes a `lantern.yaml` and front matter for the project's notes.
- `lantern new "<title>" [--dir D] [--file F]` creates a note from the template.
- `lantern check [files…] [--json]` checks the notes against the format.
- `lantern publish [-m M] [--dry-run] [--takeover]` publishes them to the notes repo; `lantern unpublish --name N`
  takes a project out.

Once per machine: `lantern setup --repo <notes repo URL> [--site <site URL>]`, then `lantern auth`.
The notes repo needs a first commit on `main` holding `.lantern/meta.yaml` with `format: 1`
(DESIGN.md §15.3); publishing to an empty repo stops and says so.

The service (on the Legion, in its container): `lantern serve [--data DIR] [--host H] [--port P]` fetches the
notes repo named by `LANTERN_REPO_URL` every 2 minutes, builds each new commit into the site and serves it with
`/api/status` and the threads API (`/api/threads`; until build step 7 it has no GitHub behind it and answers
503, "this service has no forge"). It needs `lantern[serve]`; the `Dockerfile` builds the image. To try it locally:
`LANTERN_REPO_URL=<repo> just lantern serve --data /tmp/lantern-data`, then open `http://127.0.0.1:8080`.

Every site has the kit's gallery, one example of each component, at `/lantern/gallery/`.
