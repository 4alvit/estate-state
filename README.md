# estate-state

A typed, append-only snapshot of alvit's GitHub estate: run and job records, provider
usage and budget levers, published once an hour so that CI jobs read a file instead of
spending API quota re-deriving it.

## What this repository is

Every workflow in the estate that wants to know what the estate has been doing — the
budget publisher, the red audit, the behind-head updater — asks GitHub for the answer
and pays the hourly REST quota for it, several times over. Measured on 2026-12-18: the
publisher spends 1 092 listing calls and ~31 minutes per pass re-listing a month it
already knows, the audit ~1 700 calls per pass, and one `actions/cache` eviction costs
another 3 800 calls.

This repository asks once and publishes the answer. A consumer reads

```
https://raw.githubusercontent.com/4alvit/estate-state/main/state/manifest.json
https://raw.githubusercontent.com/4alvit/estate-state/main/observations/runs/<YYYY-MM-DD>.json.gz
```

anonymously: **no token, no quota, no runner**. There is nothing here a consumer has to
be given to read.

### A 404 is not evidence of absence

The address above is a CDN, and a CDN caches its misses. Measured on 2026-12-19:
`raw.githubusercontent.com` answered `404` for a `state/manifest.json` that was on
`main` **for over an hour**, while `https://github.com/4alvit/estate-state/contents/state/manifest.json`
answered `200` for the same commit and `https://raw.githack.com/4alvit/estate-state/main/state/manifest.json`
served the file. A consumer that treats the first `404` as "the sink has no snapshot"
and falls back to re-deriving the month has paid the cost this repository exists to
remove, and would have paid it for a file that was there all along.

A consumer should therefore:

1. **Compare `generated_at` against its own tolerance** — that is the only fact that
   says whether the snapshot is fresh. Read it from the manifest, never from a commit
   date or a `Last-Modified`.
2. **Retry a `404` with backoff** before concluding anything: twice, at a minute and
   then five, which outlasts a CDN miss.
3. **Fall back to the contents API** (`/repos/4alvit/estate-state/contents/<path>`,
   which answers anonymously at 60 requests an hour) or to a shallow clone — and only
   after all three, run its own direct pass.

A `404` from the CDN and an empty snapshot are indistinguishable unless the reader does
this, and they are not the same thing: one means "ask again", the other means "stop".

## The contract

**The repository is public, so a consumer's read is anonymous.** The **ingest** is the
one reader that spends a credential: it reads four accounts with `ESTATE_TOKENS`, one
GitHub App installation token per owner, held as this repository's own secrets and
never written to a file, a log or a snapshot. There is no second credential and no
fallback — a pass that could quietly fall back to a personal token would put every read
back on that person's quota, silently, on the one run where nobody was watching. A
reader who takes "public" to mean "no credentials anywhere in this design" will size it
wrong: the reads are anonymous, the writer is not.

### Why the credential is an App and not a personal token

A personal access token is refused long before the hourly quota runs out. It shares the
*user's* secondary rate-limit identity with every other call that account makes, so a
pass paced to 120 calls a minute still dies partway through — measured three times on
2026-12-18, each time as `HTTP 403` while `/rate_limit` reported thousands remaining.
Pacing cannot fix contention for a bucket the pass does not own.

A GitHub App installation has its own hourly quota and its own secondary bucket. The
shape is four mints and one map, unconditionally: `ingest.yml` mints one installation
token per owner into `ESTATE_TOKENS`, and `scripts/ingest.py` builds one client per
owner over a single shared call budget. The mints carry no `if:` — an earlier version
gated them on `vars.ESTATE_APP_ID`, which is unreadable from a step `if:` when the id
is a *secret*, so every mint was skipped and the pass silently read with the personal
token instead. A gate there is the defect, not a safety.

`scripts/identity.py` runs before every pass and answers, from the API, *who is
reading*: `POST /graphql { viewer { login } }` and `GET /rate_limit` with each minted
token. It prints one line per owner —

```
identity victron-venus: alvit-estate-sink[bot] | GET /rate_limit core 4987/5000 remaining
```

— and fails the run when any answer is not a bot user of that App. The identity is the
claim that matters here: the sink used to arrive as a person and spend a person's
bucket, and "the App exists" and "the App is what read" are different facts.

**Publishing private repository names is a decision, and it was alvit's.** The estate's
owner was asked and said there is nothing to hide in this file — the numbers are the
estate's own operating figures, and a list of names is worth less than the API quota it
saves. It is recorded here as a decision rather than left as an assumption, because a
reader is entitled to know it was chosen.

## What it publishes

Names and numbers, and nothing else:

| where | what it holds |
| --- | --- |
| `state/manifest.json` | when the snapshot was generated, the window it covers, what it read (including `unread` repositories and `unreadable` sections), which partitions exist, whether it is `complete`, and the freshness a consumer must honour |
| `state/cursor.json` | the newest run read in each repository — the ingest's own resume point |
| `state/repositories.json` | per account: repository name and whether it is private |
| `state/levers.json` | every `CI_*_BUDGET` lever at the scope it was read from, and an `unreadable` array for the scopes that were refused |
| `observations/runs/<day>.json.gz` | one record per run: repository, run id, workflow **file name**, event, conclusion, three instants, duration, job count, runner class, the labels it was placed on, and minutes per label family |

A run record looks like this, and every field is typed:

```json
{"repository": "victron-venus/dbus-pump", "id": 17345212345, "workflow": "ci.yml",
 "event": "pull_request", "conclusion": "success", "created_at": "2026-12-18T09:12:00Z",
 "started_at": "2026-12-18T09:12:30Z", "completed_at": "2026-12-18T09:20:00Z",
 "duration_seconds": 450, "jobs": 3, "private": false,
 "minutes": {"ubuntu-24.04": 7.5, "jit-ci-arm64": 2.0},
 "runner_class": "hosted", "labels": ["ubuntu-24.04"]}
```

Minutes are per **label family**, which is what the scheduler records. The weights that
turn a label into a provider's unit — a sengi credit, a Ubicloud 2-vCPU minute — stay in
the publisher that already owns them, because a second copy here would be a second place
they can disagree.

## Two kinds of read, and only one may stop the snapshot

- **Required** — repositories, workflow runs, jobs, minutes. If one of these cannot be
  read the pass fails, writes nothing and names the section and the organisation. A
  snapshot with a hole in its run record is not a snapshot.
- **Supplementary** — the `CI_*_BUDGET` levers at organisation and repository scope. A
  token without `Variables: read` must not make the whole thing unpublishable, so a
  refused lever read publishes everything else and records the refusal:

```json
{"scope": "victron-venus", "endpoint": "/orgs/victron-venus/actions/variables",
 "status": 403, "detail": "permission: You must be an org admin or have the actions variables fine-grained permission.",
 "at": "2026-12-18T22:00:00Z"}
```

A consumer can therefore tell *"this estate has no levers"* from *"this token was not
allowed to see them"* — an empty list and a refusal are the two things this repository
exists to keep apart, and the `unreadable` array is how the second one is said.

`coverage.complete` is derived from both lists and asserted by nobody: it is true only
for an `estate` pass that named **no** repository it did not reach and **no** section
that refused it. An estate pass whose runs are whole and whose three organisation lever
reads answered `403` is a snapshot that is not whole, and one field has to be able to
say so.

`detail` is the one string here that this project did not author: the platform's own
refusal, cut to 200 characters and scrubbed like every other value. It is never a log
line, because nothing on our side of the wire is ever copied into a snapshot.

## What it never publishes

No captured message, no log line, no step output, no command line, no runner path, no
environment value, no URL, no account identifier beyond the owner name inside a
repository's `full_name`, no commit id, no login, no token and no part of one.

This is enforced rather than promised:

- **every field is typed and bounded** in `scripts/estate_state.py` — an int with a
  range, an ISO instant, an enum, or a string that must match a stated charset and
  length. There is no field that accepts arbitrary text.
- **the scrub refuses rather than redacts.** Any string matching a credential-shaped
  pattern — a token prefix, a bearer value, a URL, an address, a filesystem path, a long
  opaque run, a `secret=` assignment — stops the whole publish and names the field and
  the record it came from. A silent rewrite is worse than a refusal: the reader cannot
  tell what changed and the writer cannot tell what leaked.
- **a new field is a decision, not an addition.** If a number would help, it is a schema
  change with its own review. The rule is: *anything recurring is a bug*, and the
  schema is the list of what is allowed to recur.

## Freshness

`state/manifest.json` carries `generated_at` and `freshness.max_age_minutes` (120). A
consumer with a decision to make reads that first:

| consumer | its own tolerance | what it may read here | when the snapshot is older |
| --- | --- | --- | --- |
| budget publisher, red audit | 60 min | run and job state, lever values | read the API, as it does today |
| behind-head updater | 15 min, and it must still re-read a head before moving it | the candidate list only | read the API |
| anything that merges, approves or gates a commit | — | **nothing** | always the API |

A snapshot older than a consumer's tolerance is a refusal, not a degraded answer. That
is what keeps the failure mode at "today's behaviour" instead of "a lever written from
Tuesday".

## Asking for a fresher pass

The cron is a backstop: this estate's schedules have delivered 3 events in 72 h against
21 expected. A consumer that needs a fresher answer sends

```bash
gh api -X POST /repos/4alvit/estate-state/dispatches -f event_type=estate-state
```

which costs it one call and starts a pass.

## Verifying it agrees with the API

The acceptance test is the same question answered twice:

```bash
python3 scripts/compare.py --day 2026-12-18 --out .
```

It reads the day's partition and re-derives the same runs from the API, then requires
the two answers to be identical — same runs, same figures — and fails naming the run and
the field that differ. Nothing about the snapshot is worth reading until that passes.

## Working on it

```bash
python3 -m unittest discover -s tests -p "test_*.py"     # the contract and the partitions
python3 scripts/ingest.py --accounts open-ott-play --out . --dry-run
```

Python 3.12, standard library only: the ingest runs on a hosted runner with nothing
installed, because a tool that needs a toolchain is a tool that fails on the day the
toolchain moves.
