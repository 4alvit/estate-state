#!/usr/bin/env bash
# Commit what this pass read, and nothing else.
#
# The snapshot is written by one workflow and read by everyone, so the commit is the
# publish step: a pass that changes nothing makes no commit, and a pass that failed
# never reaches here. Only `state/` and `observations/` are staged — a file that
# appears anywhere else in this repository was put there by a person.
#
#   publish.sh
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -d state || ! -d observations ]]; then
  echo "::error title=Nothing to publish::this pass wrote neither state/ nor observations/"
  exit 1
fi

# Before anything is staged: a snapshot that fails its own schema is not published,
# and the check reads every file the pass wrote rather than the one it remembers.
python3 scripts/verify_snapshot.py .

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

git add state observations
if git diff --cached --quiet; then
  echo "::notice title=Unchanged::this pass read nothing the snapshot did not already carry"
  exit 0
fi

generated="$(python3 -c 'import json; print(json.load(open("state/manifest.json"))["generated_at"])')"
git commit -q -m "state: the snapshot as read at ${generated}"
# The checkout keeps no credentials, so the push carries its own grant for exactly
# this one command. The token travels in a header, never in the remote URL, so it
# cannot land in `.git/config`, in an error message or in a process listing.
git -c credential.helper= \
    -c "http.https://github.com/.extraheader=Authorization: Bearer ${SINK_TOKEN:?SINK_TOKEN is unset}" \
    push -q origin HEAD:main
echo "::notice title=Published::the snapshot as read at ${generated}"
