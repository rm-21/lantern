---
name: ship-pr
description: Commits the work in hand with the next version, pushes it, opens a PR to main, merges it, tags and releases it, brings local main up to date and deletes every branch already merged into main. Run only when the user types /ship-pr.
argument-hint: "[what the change is, for the commit and PR title]"
disable-model-invocation: true
allowed-tools: Bash(git push:*), Bash(git fetch:*), Bash(git checkout main), Bash(git merge --ff-only:*), Bash(git branch -d:*), Bash(git tag:*), Bash(gh pr create:*), Bash(gh pr view:*), Bash(gh pr merge:*), Bash(gh release create:*), Bash(gh release view:*)
---

# Ship

The user typing `/ship-pr` is the request to commit, push, open a PR, merge it to `main` and release
it as the next version. Ask nothing on the way unless a step below says to stop.

Run each git and gh command as one simple command: no `cd`, no `&&`, no pipes, no redirects,
from the repo root. `git push`, `git fetch` and the `gh pr` commands need the network and the SSH
key. `git checkout main` and `git merge --ff-only` may rewrite files under `.claude/skills/`, and
`git branch -d` writes `.git/config`, both of which the sandbox blocks; `gh release` needs the gh
login, which the sandbox hides. The project's
`sandbox.excludedCommands` runs them outside the sandbox, and the `allowed-tools` above approve
them, but only when each stands alone. Never pass `dangerouslyDisableSandbox`: it asks the user.

1. **Look.** `git status --short`, `git branch --show-current`, `git log --oneline origin/main..HEAD`.
   Stop if there is nothing to ship: a clean tree and no commits ahead of `origin/main`.
2. **Check.** `just fmt`, then `just ci`. Stop and report if `just ci` fails.
3. **Branch.** On `main`, make a branch first: `git checkout -b <short-kebab-name-of-the-change>`.
   Never commit on `main`.
4. **Commit**, if the tree is not clean.
   - Bump the version to the next patch release (`0.1.8` → `0.1.9`): the `version` in
     `pyproject.toml`, the `lantern` package's `version` in `uv.lock`, and the tag in README.md's
     `uv tool install ...@v<version>` line. Skip this if the branch is itself a version bump, or if
     nothing a user installs changes: a change only to `.claude/`, `.github/`, tests or the repo's own
     tooling ships without a bump, and step 9 (Release) is skipped.
   - `git add -A`, then read `git diff --cached --stat` and the diff itself. Stop and ask if a
     staged file looks like a secret: an env file, a key, a token, or `.claude/settings.local.json`.
   - Write the message to a file in the scratchpad, then `git commit -F <file>`. The subject says
     what the change does, under 72 characters; the body names the version, says why, and the main facts (counts,
     decisions with their date). End with the commit attribution lines the session gives.
5. **Push.** `git push origin <branch>`. No `-u`: recording the upstream writes `.git/config`, which
   the sandbox blocks, and the branch is deleted on merge, so it needs no upstream. The empty, read-only
   `.git/config.lock` is the sandbox's own guard against that write, made by every sandboxed command:
   leave it; deleting it does nothing.
6. **PR.** Write the body to a file in the scratchpad, then
   `gh pr create --base main --head <branch> --title "<title>" --body-file <file>`. The body
   lists what changed and the checks run, and ends with the PR attribution lines the session
   gives.
7. **Merge.** `gh pr view <n> --json mergeable,mergeStateStatus`. If it is not `MERGEABLE` and
   `CLEAN`, stop and report why. Otherwise `gh pr merge <n> --merge --delete-branch`.
8. **Bring main up to date.** `git fetch --prune origin`, `git checkout main`,
   `git merge --ff-only origin/main`.
9. **Release.** Tag the merge commit and publish it:
   - `git tag v<version> <merge commit>`, then `git push origin v<version>`.
   - Write the notes to a file in the scratchpad: what changed for someone using Lantern, and any
     step an upgrade needs (a new token permission, a setting). Then
     `gh release create v<version> --verify-tag --title "v<version>: <what changed>" --notes-file <file>`.
   - Tell the user the version is out, to upgrade the CLI and the service.
10. **Delete merged branches**: every branch already merged into `main`, not only this one.
   - `git branch --merged origin/main`: run `git branch -d <name>` for each except `main`. Use
     `-d`, never `-D`, so git refuses a branch that is not merged. If it refuses, for example
     because the branch is checked out in another worktree, leave the branch and report it.
   - `git branch -r --merged origin/main`: run `git push origin --delete <name>` for each except
     `origin/main` and `origin/HEAD`.
   - Leave unmerged branches alone. `git branch -a` shows what is left.
11. **Report** in four lines: the PR link, the merge commit on `main`, the release link, and the
    branches deleted and the ones left. Name any step that was skipped or stopped.
