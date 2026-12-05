# Lantern

A reading space for learning notes. Design: [DESIGN.md](DESIGN.md).

`just install`, then `just ci`.

In a project:
- `lantern init [--write]` proposes a `lantern.yaml` and front matter for the project's notes.
- `lantern new "<title>" [--dir D] [--file F]` creates a note from the template.
- `lantern check [files…] [--json]` checks the notes against the format.
- `lantern publish [-m M] [--dry-run] [--takeover]` publishes them to the notes repo; `lantern unpublish --name N`
  takes a project out.

Once per machine: `lantern setup --repo <notes repo URL> [--site <site URL>]`, then `lantern auth`.
