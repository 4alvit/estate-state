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
- **A refused section is not a complete snapshot.** `coverage.complete` is derived:
  true only for an estate pass that names no unreached repository and no refused
  section. An organisation lever read that answers `403` publishes `complete: false`
  with the endpoint and the account that answered it.
- **It stops at its budget, per account.** `--api-budget` bounds a pass and each
  account gets an equal share of what is left, because a ceiling denominated in the
  pass's calls starves whoever is read last while the pass still reads like progress.
  The cursor keeps the place, so the next pass continues instead of starting again.
- **Its denominator covers every account it claims.** All four inventories are
  enumerated before the first run is read, so an estate pass that stops early says
  which repositories of which accounts it did not reach rather than publishing a
  smaller denominator that reads as completeness.
- **It is triggerable by its consumers.** A reader that finds the snapshot too old
  announces `repository_dispatch: estate-state` in its own repository; the cron is
  only a backstop, because this estate's schedules have delivered 3 events in 72 h
  against 21 expected.

The credential lives in this repository's own secrets and nowhere else. It is read-only
over the four accounts and is never written to a file, a log or a snapshot.

One shape, and no fallback. `ESTATE_TOKENS` — a JSON object of `account: token` — holds
one GitHub App installation token per owner, minted in the same job that spends it by
four unconditional `actions/create-github-app-token` steps and left to expire. A token
belongs to exactly one installation, so a repository is read with the token minted for
the account that owns it: the client refuses a `/repos/<other-owner>/` path outright,
and an owner with no token is a required read that fails the pass by name rather than a
repository that quietly never appears.

There is deliberately no `ESTATE_TOKEN` fallback. The secret may sit in the repository,
but nothing reads it: a pass that fell back to a personal token would spend its owner's
quota and meet its owner's secondary limit again — silently, on the run nobody was
watching — which is the whole defect the App removes.

`scripts/identity.py` runs before the read and asks the API whose identity it is:
`viewer { login }` and `/rate_limit` per owner. The expected answer is the App's bot
user (`alvit-estate-sink[bot]`), never a person; anything else fails the run.

The App needs, in the owner's own settings: repository permissions **Actions: read**
and **Metadata: read**, organization permission **Variables: read**, no webhook, and an
installation on each of `victron-venus`, `ha-homelab`, `open-ott-play` and `4alvit`.
