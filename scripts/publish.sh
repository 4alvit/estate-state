#!/usr/bin/env bash
# Commit what this pass read, and nothing else.
#
# Two rules this script exists to keep:
#
# 1. **Only `state/` and `observations/` are ever published.** The read step may have
#    run from any branch — a `workflow_dispatch` names one — and a push of `HEAD:main`
#    from that checkout would carry the branch's *code* into the default branch. So the
#    commit is built in a scratch worktree of `origin/main` and only those two
#    directories are copied into it. The code on `main` changes only by pull request.
#
# 2. **A pass that failed may still publish.** A refused window stops the walk, keeps
#    the cursor's place and leaves a partial snapshot; that partial is the pass's work
#    and the next pass continues from it. A pass that wrote nothing publishes nothing
#    and says so, and the job is already red from the read step.
#
# `SINK_REF` is the branch the snapshot is pushed to, `main` unless a test says
# otherwise. A test of this script must never target the default branch: set it to a
# scratch branch and delete that branch afterwards.
#
#   publish.sh            (SINK_REF defaults to main)
set -euo pipefail

cd "$(dirname "$0")/.."

# Every git command here runs without the machine's own configuration. Two measured
# reasons: a `url.<base>.insteadOf` turns this repository's HTTPS URL into an SSH one
# and authenticates it with whoever's key is on the box, which makes the credential
# path untested and (on 2026-12-19) published to `main` during a test of a
# deliberately wrong token; and a personal credential helper would answer for a token
# that should have been refused.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null

if [[ ! -f state/manifest.json ]]; then
  echo "::notice title=Nothing to publish::this pass wrote no snapshot, so the branch is unchanged"
  exit 0
fi

# Before anything is staged: a snapshot that fails its own schema is not published,
# and the check reads every file the pass wrote rather than the one it remembers.
python3 scripts/verify_snapshot.py .

generated="$(python3 -c 'import json; print(json.load(open("state/manifest.json"))["generated_at"])')"
read_tree="$PWD"
base="$(git remote get-url origin)"
scratch="$(mktemp -d)/state"
trap 'rm -rf "$(dirname "$scratch")"' EXIT

# A fresh shallow clone of `main`, not a worktree of this checkout: a
# `workflow_dispatch` checks out one branch with `fetch-depth: 1`, where an
# `origin/main` reference may not exist at all (measured: exit 128 on run
# 50416739360), and the point of this step is that main is the only thing here.
git clone -q --depth 1 --branch main "$base" "$scratch"

mkdir -p "$scratch/state" "$scratch/observations/runs"
cp -a "$read_tree/state/." "$scratch/state/"
cp -a "$read_tree/observations/." "$scratch/observations/"
# A pruned partition is deleted here as well: the snapshot is the whole of what this
# repository says, and a day past its retention that survives on disk is a day a reader
# will find and believe.
rsync -a --delete "$read_tree/observations/runs/" "$scratch/observations/runs/"

cd "$scratch"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A state observations
if git diff --cached --quiet; then
  echo "::notice title=Unchanged::this pass read nothing the snapshot did not already carry"
  exit 0
fi

git commit -q -m "state: the snapshot as read at ${generated}"
# The checkout keeps no credentials, so the push carries its own grant for exactly
# this one command. The transport is forced: a machine with `url.https://github.com/.insteadOf` in
# its own config turns this push into an SSH one and authenticates it with the human's
# key, which makes a test of the credential path prove nothing — measured here on
# 2026-12-19, by publishing to `main` while testing a deliberately wrong token.
#
# The token is handed to git as a credential, never as part of a URL, so it cannot land
# in `.git/config`, in an error message or in a process listing. This helper is used
# instead of an `http.<url>.extraheader`: measured on run 50423586943, the header form
# left git with no credential at all (`fatal: could not read Username for
# 'https://github.com'`), and the failure said nothing about the token being fine.
# The username is the repository's owner, not `x-access-token`: measured here on
# 2026-12-19, a personal token pushes with its owner as the username and is rejected
# with `Invalid username or token` under `x-access-token`. It is derived rather than
# configured, so the same line serves a personal token and an App installation token.
owner="${GITHUB_REPOSITORY%%/*}"
askpass='!f() { echo "username=$owner"; echo "password=$SINK_TOKEN"; }; f'
# `GIT_CONFIG_GLOBAL=/dev/null` is part of the command, not a convenience: it is the
# only way to drop a `url.<base>.insteadOf` the machine may carry. An empty
# `insteadOf` does not mean "no rewrite" — it rewrites every URL with an empty prefix
# and produces `https://github.com/https://github.com/...`.
target="${SINK_REF:-refs/heads/main}"
if ! owner="$owner" git -c credential.helper="$askpass" push -q origin "HEAD:$target"; then
  echo "::error title=Push refused::main did not take the snapshot; a protected branch or a"
  echo "::error title=Push refused::token without contents: write is the usual reason"
  exit 1
fi
echo "::notice title=Published::the snapshot as read at ${generated}"
