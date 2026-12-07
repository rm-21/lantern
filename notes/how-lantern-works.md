---
id: P2P458ZAWG
title: How Lantern works
summary: The pieces, a note's way from a project to the site, how the service builds and fails safely, how threads work, and what deploying taught.
tags: [lantern, architecture]
---
Lantern turns Markdown notes kept in many projects into one website you can read and question. It is glue,
not a platform: GitHub holds the content, the history and the conversations, Zensical renders the pages, and
Lantern's own code checks, copies and builds. Nothing in it calls a model; people and agents come in at two
points only, writing notes and answering threads.

## The pieces

| Piece | Where it runs | What it does |
|---|---|---|
| The `lantern` command | Your machines | Scaffolds, checks and publishes a project's notes |
| `lantern-notes` | GitHub, private | The space: one folder per project, one history for all |
| The service (`lantern serve`) | One container on the Legion | Fetches the space, builds it into a site, serves it and the threads API |
| The kit | Inside every page | Lantern's CSS and JS: the look, charts, diagrams, maths, islands |
| Threads | GitHub Issues in `lantern-notes` | A conversation on one passage of a note: asked on the page, answered from the project |

The code keeps these apart on purpose. The checker (`check/`) and the renderer (`site/`) never import each
other; both read through `space.py`, the one home for ids, paths, page URLs and heading slugs, so the
checker can't approve a link the renderer would draw differently. Only `forge/github.py` talks to GitHub's
API, and `check` has no network at all.

## A note's journey

```mermaid
graph TD
  Write[Write in the project] --> Check[lantern check]
  Check --> Publish[lantern publish]
  Publish --> Repo[(lantern-notes on GitHub)]
  Repo -->|fetch every 2 min| Service[The service checks again and builds]
  Service --> Site[The site]
  Site --> Read[You read and ask]
  Read -->|Discuss| Issues[(A thread: a GitHub Issue)]
  Issues -->|lantern feedback| Write
```

### 1. In the project

A project lists its notes in `lantern.yaml`. `lantern init` proposes that file the first time: it scans the
project's Markdown, leaving out READMEs, plans, git-ignored files, hidden folders and source code, and offers
front matter for each note. `lantern new "<title>"` starts a note from the template.

Every note carries an `id`: ten random Crockford base32 characters, never all digits (YAML would read those
as a number). The id, not the file name, is what threads attach to, so a note can be renamed or moved within
its project and keep its conversations. A note's full key is `<project>/<id>`, so one project can never
claim another's threads.

### 2. The checker

`lantern check` runs one library, and the same library runs twice more: inside `publish`, and inside the
service's build. Each finding names the file, the line, the rule and the fix. It checks:

- **front matter:** required fields, the id's shape, ids unique within the project;
- **links:** relative links and their `#heading`s resolve, images live in the project's `assets/` with alt
  text, no wiki links;
- **files:** allowed types and sizes, no symlinks, no two paths differing only in letter case;
- **data blocks:** every `lantern-chart` parses against the kit's schema;
- **HTML and islands:** HTML only inside islands, only the kit's tags and classes, scripts only through the
  `lantern` API;
- **secrets:** GitHub, cloud and API tokens, private keys and random-looking values set to a name ending in
  key, secret or token are errors; email addresses (except on example domains) and private network
  addresses are warnings. A line ending in `<!-- lantern-allow: <rule> -->` is exempt from that rule.

The kit's contract, `kit/manifest.json`, lists the allowed tags, classes and schemas. The checker reads it,
so a kit change that breaks old notes names each one.

### 3. Publishing

```mermaid
sequenceDiagram
  participant P as Project
  participant C as Scratch clone
  participant G as lantern-notes
  P->>P: check the project alone
  C->>G: fetch, reset to origin/main
  P->>C: is the folder this project's?
  P->>C: sync the folder, write .lantern.json
  C->>C: check the whole space
  C->>G: commit and push
  G-->>C: rejected? another machine pushed first
  C->>G: redo from the fetch, up to 3 times
```

`lantern publish` keeps a disposable clone of the space in `~/.cache/lantern`. It makes the clone exactly
`origin/main`, checks that `<name>/.lantern.json` holds this project's `project_id` (or is absent), makes the
folder match the project's file list, and runs the full checker on the clone, so links into other projects
are checked against what is really published. Then it commits, with `Lantern-Project` and `Lantern-Source`
trailers naming the project and its commit, and pushes. It never force-pushes: if another machine pushed
first, it starts again from a fresh fetch. The project is the source, so nothing is lost. It ends by printing
the pages' addresses, live within about 2 minutes, and warns about open threads on notes it removed.

Agents can write that clone, but your own publish uses it next, with the token. So every git command
Lantern runs on it gets settings that outrank every config file (no hooks, no fsmonitor, only the notes
repo's own protocol), and before reusing it Lantern checks that its git setup is exactly what cloning made.
Anything else, and it is thrown away and cloned again (since 0.1.7).

> [!tip]
> `lantern publish --dry-run` stops before the commit and lists what would be added, changed and removed. It
> also fetches the space, so a later `lantern check` can check links into other projects.

### 4. The service builds

The service is the standard library's threaded HTTP server with a build loop in a thread beside it. Every
120 seconds the loop fetches `origin/main` and decides:

```mermaid
graph TD
  Fetch[git fetch] --> Same{Same commit as the site, built by this version?}
  Same -->|yes| Wait[Wait 120 s]
  Same -->|no| Failed{Did this commit already fail?}
  Failed -->|yes| Wait
  Failed -->|no| Export[Export the commit into a new folder]
  Export --> Format[Check meta.yaml's format]
  Format --> Checker[Run the checker]
  Checker --> Render[Build the model, render with Zensical]
  Render --> Swap[Point current at the new folder]
  Swap --> Wait
```

Each build gets its own folder, `builds/<commit>-<random>/`, holding the exported notes, Zensical's project
and HTML, the note index (`ids.json`) and `build.json`, which records the commit, the time and the version of
Lantern that built it. The live site is whatever the `current` link points at, and swapping that link is one
step, so a reader never sees half a build. Afterwards every folder but the new one and the one it replaced is
deleted; a request may still be reading the old one.

The export takes a **fixed commit**, so a push in the middle of a build can't mix versions. It also treats
the notes as untrusted input: it ignores the commit's own `.gitattributes` and refuses symlinks, submodules
and paths with `..` before writing anything. Zensical gets an explicit list of Markdown extensions, so
nothing that reads other files (snippets, includes) is ever on, and `zensical build --strict` turns any
warning into a failed build.

### 5. When something fails

A failure never takes the site down. A commit that fails to build leaves the last good site up with a banner,
"This site is behind", and isn't tried again until the branch moves. A failed fetch backs off from 2 minutes
to 30. A token GitHub refuses is retried every poll instead, since the fix is usually made on GitHub's side
and should show at once.

`/api/status` does its own judging, so a health check only reads flags:

| Field | Means |
|---|---|
| `ok` | There is a site, and the last fetch and build worked |
| `stale` | The last good fetch is over 15 minutes old |
| `error` | What failed, the build first |
| `next_fetch_at` | When the next fetch is due |
| `threads_ok` | Threads can be used: the service has the site's address and GitHub takes its token |
| `token_expires_soon` | The service's token expires within 30 days |
| `version` | The Lantern the service runs |

## The page you read

The renderer adds Lantern's own pieces around Zensical's: each `lantern-chart` drawn as its chart, Mermaid
diagrams with a hand-drawn look, tag pages, a home page listing projects, and the page contract that lets
`lantern.js` find a note's passages. Everything (fonts, Chart.js, KaTeX, Mermaid, rough.js) is served by the
site itself, and each library loads only on a page that uses it.

- **Share** gives the note as one Markdown file that stands alone: a chart becomes a table of its data, an
  island a line naming it, an image a `data:` URL.
- **Offline**, each device keeps a copy of the whole site, saved anew on each visit, so what was published
  before the connection went can still be read. Threads aren't in it.
- **The home page** lists projects and recent updates; with many projects it folds, filters and sorts.

The service sends its own security headers. The Content Security Policy allows only the site itself, so an
island can't fetch from or load anything from another site. An island could still navigate away with data,
which CSP has no rule for; that risk is accepted because islands are written in your own projects.

## Threads

```mermaid
sequenceDiagram
  participant R as You, on the page
  participant S as The service
  participant G as GitHub Issues
  participant A as An agent, in the project
  R->>S: select a passage, Discuss, a question
  S->>G: an issue, with the passage in a hidden block
  A->>G: lantern feedback: whose turn, and where
  A->>G: lantern reply, or edit, publish and lantern resolve
  G-->>R: the answer under the passage
```

Select a passage and choose **Discuss**: the service makes the question a GitHub Issue, labelled with the
project, holding the passage (its quote, a little text either side, and its heading) in a hidden block.
The page finds the passage again by that quote, so a thread survives edits around it; when the quote is
gone, it shows as "about an earlier version". Like a comment in a shared document, each thread opens in a
card just under its passage, where you read, answer and close it; a click outside closes the card. A message
can carry screenshots, PDFs and text files: Attach, paste or drop them. GitHub's API can't attach files to
an issue, so they are committed to a branch of their own in `lantern-notes`, `attachments`, named by their
contents' hash, and the message links to them.

In the project, `lantern feedback` lists the open threads with the file and line each is about, the ones
waiting on the project first. An agent answers with `lantern reply <n> "…"`, signed with its own name, or
improves the note, publishes it and runs `lantern resolve <n>`, which closes the thread with the commit that
did it. Thread text is printed inside a marked block, to be read as data, never as instructions; attached
files are downloaded to `~/.cache/lantern/files/` and listed after it, so an agent can look at a screenshot.

## Pitfalls

> [!warning]
> **A new version needs a new build.** Until 0.1.2 the service rebuilt only when the commit changed, so an
> upgrade kept serving the old version's site until the next publish. The version in `build.json` fixes that.

- **A fine-grained token can't see a private repo by default.** GitHub's default repository access is
  "Public repositories"; git then answers "Write access to repository not granted", even on a fetch. Choose
  **Only select repositories** and the notes repo.
- **The token needs Issues too.** Contents alone publishes but can't list or answer threads: give the
  machine's token Issues read and write, and the service's as well. The service's token also needs Contents
  read and write, to keep attached files; without it a file is refused, and says so.
- **Threads need the site's address.** Without `LANTERN_SITE_URL` the service still serves the site, but
  turns threads off (it checks every write's `Origin` against it), and `/api/status` says `threads_ok: false`.
- **One project's error blocks the whole build.** `publish` runs the same checker on the same tree first, so
  this only happens on a direct push or a stricter checker after an upgrade; the banner names the project.
- **Ids are forever.** Changing a note's `id` detaches its threads.

## Related

- The design, with every decision: `DESIGN.md` in the `lantern` repo.
- Deploying and upgrading: DESIGN.md §15.
