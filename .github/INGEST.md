# Read the estate once per hour, and publish what it read.

The readers in this estate are not cheap. Measured on 2026-12-18, from the ledger of
the budget publisher and from the red audit's own runs:

| reader | per pass | why |
| --- | --- | --- |
| `runner-budget.yml` | 1 092 listing calls, ~31 min | GitHub's runs listing has no cursor and 100 runs weigh 1.7 MB |
| `red-audit.yml` | ~1 700 calls | it re-derives what every open head is doing |
| `behind-head-updater.yml` | ~130 calls | pull-request state, again |
| a cold budget cache | +3 800 calls | one eviction restarts a month's walk |

So all of them ask GitHub the same questions and pay the hourly quota for the answers,
several times over. This workflow asks once.

- **Its own cursor.** `state/cursor.json` holds the newest run it has read in each
  repository, and a pass lists `created:>= that instant - 15 min`. It never walks a
  month it already holds.
- **A listing it cannot read is never an empty listing.** An unreadable repository or
  run listing stops the pass before anything is written; the previous snapshot stays
  the newest and its `generated_at` says how old it is.
- **A refused record publishes nothing.** Every record is typed and scrubbed by
  `scripts/estate_state.py`; one refusal stops the pass and names the field.
- **It stops at its budget.** `--api-budget` bounds a pass; the cursor keeps the
  place, so the next pass continues instead of starting again.
- **It is triggerable by its consumers.** A reader that finds the snapshot too old
  announces `repository_dispatch: estate-state` in its own repository; the cron is
  only a backstop, because this estate's schedules have delivered 3 events in 72 h
  against 21 expected.

The credential lives in this repository's own secrets and nowhere else. It is read-only
over the four accounts and is never written to a file, a log or a snapshot.

Two shapes, one code path. `ESTATE_TOKENS` — a JSON object of `account: token` — is
preferred and is what an App installation needs, because an installation token is
scoped to one owner. `ESTATE_TOKEN`, one personal token, remains the fallback and is
what a personal access token gives you; it also buys that account's shared secondary
limit, which is why a paced pass still gets refused. `ingest.yml` mints the map from
four `actions/create-github-app-token` steps gated on `vars.ESTATE_APP_ID`, so moving
from one shape to the other is adding secrets, not editing the workflow.

The App needs, in the owner's own settings: repository permissions **Actions: read**
and **Metadata: read**, organization permission **Variables: read**, no webhook, and an
installation on each of `victron-venus`, `ha-homelab`, `open-ott-play` and `4alvit`.
