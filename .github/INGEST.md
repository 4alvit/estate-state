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

The token lives in this repository's own `ESTATE_TOKEN` secret and nowhere else. It is
read-only over the four accounts and is never written to a file, a log or a snapshot.
