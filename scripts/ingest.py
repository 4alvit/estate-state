#!/usr/bin/env python3
"""Read the estate once, and publish what it read as typed records.

Every job in this estate that wants to know what the estate has been doing asks
GitHub, and GitHub charges the hourly REST quota for the answer. Measured on
2026-12-18: the budget publisher spends 1 092 calls and ~31 minutes of a pass
re-listing a month of runs it already knows, the red audit spends ~1 700 calls a
pass, and a cache miss restarts a month's walk. None of that is a database problem:
the answer weighs a few megabytes, and the cost is that five consumers derive it
five times.

So this reads it once, publishes it here, and every consumer reads a file for free.

    python3 scripts/ingest.py --accounts victron-venus,ha-homelab --out .
    python3 scripts/ingest.py --accounts 4alvit --out . --dry-run
    python3 scripts/ingest.py --accounts victron-venus --out . --since 2026-12-01T00:00:00Z

The rules it holds itself to:

* **It reads with the estate's own identity.** Every repository is read with a GitHub
  App installation token minted for the account that *owns* it, from `ESTATE_TOKENS`:
  the App has its own quota and its own secondary bucket, where a personal access token
  spends its owner's and is refused mid-pass. There is no other credential and no
  fallback — a pass that quietly reverted to a personal token would put every read back
  on a human's bucket, which is the defect the App exists to remove.
* **It resumes from its own cursor.** Each repository's newest read run is in
  `state/cursor.json`, and a pass lists `created:>=that instant - overlapped`, never a
  month. A first pass takes `--since` or one day.
* **A listing that cannot be read is never an empty listing.** An unreadable
  repository listing or run listing stops the pass before anything is written: the
  previous snapshot stays the newest and says how old it is.
* **A refused record publishes nothing.** Every record is typed and scrubbed by
  `estate_state` before it is written; one refusal stops the pass and names the field.
* **A pull request that fails half way is still honest.** Records are merged into their
  day's partition by id, so a pass that read 30 repositories and stopped has 30
  repositories' worth of new records and a cursor that says where it stopped.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import estate_state as state  # noqa: E402 - the contract lives beside the reader

API = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
BEARER = "Bearer "
OVERLAP_MINUTES = 15
MAX_RUNS_PER_REPOSITORY = 2000
READ_PAGE = 100


class Failure(Exception):
    """Something this pass cannot decide on its own, said in one line."""


class RateLimited(Failure):
    """A refused window: the pass stops and keeps its place."""

    def __init__(self, wait, message):
        super().__init__(message)
        self.wait = wait


class Clients:
    """One client per owner, because a token belongs to an installation.

    `ESTATE_TOKENS` is a JSON object of `{"victron-venus": "<token>", ...}`: one GitHub
    App installation token per account, each scoped to the one owner it was minted for.
    That scoping is the whole point — an installation has its own hourly quota and its
    own secondary bucket, where a personal token spends its user's and is refused
    mid-pass — so it is enforced here rather than trusted: a client refuses a path that
    names a repository belonging to any other account.
    """

    def __init__(self, tokens, api=None, timeout=30, rate=0):
        # One counter across every client: an installation token is scoped to one
        # owner, so four owners mean four tokens and four clients, and the budget is
        # still the pass's, not a client's.
        self.meter = [0]
        self.clients = {account: Client(token, owner=account, api=api, timeout=timeout,
                                        rate=rate, meter=self.meter)
                        for account, token in tokens.items()}

    def for_owner(self, owner):
        """The token minted for this account, or a failure that names it."""
        try:
            return self.clients[owner]
        except KeyError:
            raise Failure("no token for %s: ESTATE_TOKENS has no entry for it, and this pass "
                          "reads a repository only with the token minted for the account "
                          "that owns it" % owner)

    @property
    def calls(self):
        return self.meter[0]


class Client:
    """The smallest REST surface this needs; the token lives in one place."""

    TRANSIENT = (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError)

    def __init__(self, token, owner="", api=None, timeout=30, rate=0, meter=None):
        self.token = token
        # The account this token was minted for. Empty means a client built by hand for
        # one repository whose owner the caller already named; a pass always names it.
        self.owner = owner
        self.api = (api or API).rstrip("/")
        self.timeout = timeout
        # One counter across every client in a pass: a GitHub App installation token
        # is scoped to one owner, so four owners mean four tokens and four clients,
        # and the budget is still the pass's, not a client's.
        self.meter = meter if meter is not None else [0]
        # A ceiling on calls per minute, because the estate's own limit is not the
        # hourly quota: a burst of parallel reads is a secondary limit, which refuses
        # every call while `/rate_limit` still reports thousands remaining. Measured on
        # 2026-12-18: the publisher sustains ~140 calls/min without a refusal, and a
        # pool that ran free of it was stopped twice.
        self.rate = rate
        self.started = time.monotonic()

    @property
    def calls(self):
        return self.meter[0]

    def _pace(self):
        if not self.rate:
            return
        expected = self.calls / float(self.rate) * 60.0
        spent = time.monotonic() - self.started
        if expected > spent:
            time.sleep(expected - spent)

    def _owns(self, path):
        """A token reads only the account it was minted for.

        Checked on the path rather than trusted at every call site: an installation
        token for one owner answering for another's repository is a 403 at best and a
        silent wrong-account read at worst, and neither should be reachable from a pass
        that assembled its map wrongly.
        """
        if not self.owner:
            return
        match = re.match(r"^/repos/([^/]+)/", path)
        if match and match.group(1).lower() != self.owner.lower():
            raise Failure("%s would read %s with the token minted for %s: a repository is read "
                          "only with the token minted for the account that owns it"
                          % (path, match.group(1), self.owner))

    def request(self, method, path, payload=None):
        self._owns(path)
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.api + path, data=body, method=method,
            headers={"Authorization": BEARER + self.token,
                     "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28",
                     "Content-Type": "application/json"})
        self._pace()
        self.meter[0] += 1
        for attempt in (1, 2, 3):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:300]
                remaining = (error.headers.get("x-ratelimit-remaining") or "").strip()
                reset = (error.headers.get("x-ratelimit-reset") or "").strip()
                retry_after = (error.headers.get("retry-after") or "").strip()
                if error.code in (403, 429) and (remaining == "0"
                                                 or "rate limit" in detail.lower()):
                    wait = int(retry_after) if retry_after.isdigit() else 0
                    if not wait and reset.isdigit():
                        wait = max(0, int(reset) - int(time.time()) + 5)
                    raise RateLimited(wait, "%s %s: HTTP %s" % (method, path, error.code)) from error
                raise Failure("%s %s: HTTP %s %s" % (method, path, error.code, detail)) from error
            except self.TRANSIENT as error:
                if attempt == 3:
                    raise Failure("%s %s: %s" % (method, path, error)) from error
                time.sleep(attempt * 2)
        raise Failure("%s %s: gave up" % (method, path))

    def pages(self, path, params=None):
        url, page = path, 1
        while True:
            query = dict(params or {})
            query.update({"per_page": READ_PAGE, "page": page})
            payload = self.request("GET", "%s?%s" % (url, urllib.parse.urlencode(query)))
            rows = payload if isinstance(payload, list) else next(
                (value for value in payload.values() if isinstance(value, list)), [])
            for row in rows:
                yield row
            if len(rows) < READ_PAGE:
                return
            page += 1


def _instant(value):
    return value or ""


def _duration_seconds(started, completed):
    if not started or not completed:
        return 0
    try:
        start = datetime.fromisoformat(started.replace("Z", "+00:00"))
        end = datetime.fromisoformat(completed.replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int(max(0, (end - start).total_seconds()))


def runner_class(labels):
    """Which kind of machine a job asked for, from the labels it was placed on."""
    joined = " ".join(labels)
    if any(label.startswith("jit-") for label in labels):
        return "broker"
    if "self-hosted" in labels:
        return "self-hosted"
    if any(label.startswith(("blacksmith-", "ubicloud-", "sengi-", "runcloud-")) for label in labels):
        return "managed"
    if any(label.startswith(("ubuntu-", "windows-", "macos-")) or label == "ubuntu-latest"
           for label in labels):
        return "hosted"
    return "self-hosted" if "runner" in joined else "unknown"


def workflow_name(run):
    """A workflow's file name, never its display name: one is bounded, one is text."""
    path = str(run.get("path") or "")
    name = path.rsplit("/", 1)[-1]
    return name if re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", name or "") else "unknown"


def read_jobs(client, repository, run_id):
    """Every job of a run, paged."""
    jobs = []
    for job in client.pages("/repos/%s/actions/runs/%s/jobs" % (repository, run_id)):
        jobs.append(job)
    return jobs


def run_record(client, repository, run, private):
    """One run, as the record this repository publishes."""
    labels, minutes = set(), {}
    jobs = read_jobs(client, repository, run["id"])
    for job in jobs:
        spent = _duration_seconds(job.get("started_at"), job.get("completed_at"))
        if not spent:
            continue
        job_labels = sorted(str(label) for label in job.get("labels") or [])
        family = job_labels[0] if job_labels else "unknown"
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", family):
            family = "unknown"
        minutes[family] = minutes.get(family, 0) + spent / 60.0
        labels.update(job_labels)
    return state.run_record(
        repository=repository, run_id=run["id"], workflow=workflow_name(run),
        event=str(run.get("event") or "unknown"), conclusion=str(run.get("conclusion") or "unknown"),
        created_at=_instant(run.get("created_at")), started_at=_instant(run.get("run_started_at")),
        completed_at=_instant(run.get("updated_at")),
        duration_seconds=_duration_seconds(run.get("run_started_at"), run.get("updated_at")),
        jobs=len(jobs), private=private,
        minutes=minutes, runner_class=runner_class(sorted(labels)), labels=sorted(labels),
    )


def repositories_of(client, account):
    """Every repository this account's installation can read, and which scope it is.

    A user account has no organisation listing, so its inventory comes from the
    installation itself — `GET /installation/repositories` is the App's own answer to
    "what may I read", and it needs no user behind the token (where `/user/repos`
    answers 403 to an installation token). The second return value says whether the
    account has an organisation scope at all, which decides whether an
    `/orgs/<account>/actions/variables` read is a section or a scope that does not
    exist.
    """
    try:
        rows = list(client.pages("/orgs/%s/repos" % account, {"type": "all"}))
        scope = "organisation"
    except Failure as error:
        if "HTTP 404" not in str(error):
            raise
        rows = list(client.pages("/installation/repositories"))
        scope = "user"
    expected = account.lower()
    rows = [row for row in rows
            if str(row.get("full_name") or "").split("/")[0].lower() == expected]
    return [{"full_name": row["full_name"], "private": bool(row.get("private"))}
            for row in rows if row.get("full_name")], scope


def runs_since(client, repository, since, until=""):
    """This repository's runs created in a window, oldest first."""
    listed = []
    query = {"created": "%s..%s" % (since, until) if until else ">=" + since}
    for run in client.pages("/repos/%s/actions/runs" % repository, query):
        listed.append(run)
        if len(listed) >= MAX_RUNS_PER_REPOSITORY:
            break
    listed.sort(key=lambda run: (run.get("created_at") or "", int(run.get("id") or 0)))
    return listed


def lever_values(client, scope, path, at):
    """The budget levers at one scope, and the refusal that stands in for them.

    Supplementary, by the ruling this was built under: the snapshot's purpose is the run
    record, and a token without `Variables: read` must not make the whole thing
    unpublishable. A refusal is returned as a typed `unreadable` record — never as an
    empty list, because an empty list and a refused read are the two things this
    repository exists to keep apart.
    """
    try:
        rows = list(client.pages(path))
    except (Failure, RateLimited) as error:
        detail = str(error).splitlines()[0]
        status = int(detail.rsplit("HTTP ", 1)[-1][:3]) if "HTTP " in detail else 0
        token = {"HTTP 403": "permission", "HTTP 404": "not-found"}.get(
            "HTTP %d" % status, "unreadable")
        try:
            return [], [state.unreadable_record(scope, path, status, "%s: %s" % (token,
                                                    detail.split(": ", 1)[-1][:120]), at)]
        except state.Refusal:
            # The platform's sentence did not fit the published shape; the status and
            # the scope still do, and they are the facts a consumer reads.
            return [], [state.unreadable_record(scope, path, status, token, at)]
    records, withheld = [], []
    for row in rows:
        name = str(row.get("name") or "")
        if not state.LEVER.match(name):
            continue
        try:
            records.append(state.lever_record(scope, name, str(row.get("value") or "")))
        except state.Refusal as refusal:
            # Read, then withheld: the endpoint answered, and this repository's own
            # contract refused to publish the value. A lever is supplementary, so that
            # is a recorded hole in one section — never a pass that costs its runs.
            withheld.append(state.unreadable_record(
                scope, path, 200, "read, then withheld: %s" % refusal.why, at))
    return records, withheld


def tokens_for(accounts):
    """One installation token per owner, from `ESTATE_TOKENS`, and nothing else.

    There is deliberately no fallback. A pass that fell back to `ESTATE_TOKEN` — a
    personal access token — would spend its owner's quota and meet its owner's
    secondary limit, which is the defect a GitHub App installation removes; and it
    would do it silently, on the one run where nobody was looking. An absent or
    incomplete map fails the pass and names what is missing instead.
    """
    raw = os.environ.get("ESTATE_TOKENS") or ""
    if not raw.strip():
        raise Failure("ESTATE_TOKENS is unset: this pass reads the estate with one App "
                      "installation token per owner and carries no other credential")
    try:
        table = json.loads(raw)
    except ValueError as error:
        raise Failure("ESTATE_TOKENS is not a JSON object of account -> token: %s" % error)
    if not isinstance(table, dict):
        raise Failure("ESTATE_TOKENS must be a JSON object of account -> token")
    tokens = {name: str(table[name]).strip() for name in accounts if str(table.get(name) or "").strip()}
    if len(tokens) != len(accounts):
        missing = sorted(set(accounts) - set(tokens))
        raise Failure("ESTATE_TOKENS has no token for %s" % ", ".join(missing))
    return tokens


def owner_of(repository):
    """The account that owns a repository, which is whose token may read it."""
    return str(repository).split("/", 1)[0]


def ingest(options):
    accounts_in = [name.strip() for name in options.accounts.split(",") if name.strip()]
    clients = Clients(tokens_for(accounts_in), rate=options.rate)
    out = Path(options.out).resolve()
    cursor_path = out / "state" / "cursor.json"
    cursor = json.loads(cursor_path.read_text()) if cursor_path.is_file() else {}

    now = datetime.now(timezone.utc)
    accounts = accounts_in
    read, skipped, refused, levers, inventory, unreadable = [], [], [], [], {}, []
    inventoried, reached = [], []
    rate_limited = None
    earliest = None
    stop = None
    starved_any = False
    # An organisation's lever section is read once, not once per round: the rounds exist
    # to spend the budget, and a section that answers 403 twice is one finding, not two.
    lever_scopes = set()
    hour = now.hour % 4
    opened = clients.calls

    wanted = {name.strip().lower() for name in options.repos.split(",") if name.strip()}
    for name in sorted(wanted):
        # A scoped pass names its repositories itself, so an owner with no token is a
        # required read that fails here, by name, rather than a repository that
        # quietly never appears.
        clients.for_owner(owner_of(name))

    # The whole inventory first, every account, before a single run is read. Measured
    # on 2026-12-19: a 3000-call pass spent its entire budget inside the first account
    # and published four accounts in `coverage.accounts` with one account's
    # repositories — a denominator that could not tell a pass that finished from one
    # that never looked. Enumerating costs four calls and makes `unread` the truth of
    # what was not reached, across every account the pass claims.
    scopes = {}
    for account in accounts:
        repositories, scope = repositories_of(clients.for_owner(account), account)
        scopes[account] = scope
        inventoried.extend(entry["full_name"] for entry in repositories)
        inventory[account] = sorted(repositories, key=lambda entry: entry["full_name"])

    queues = {account: [entry for entry in inventory.get(account, [])
                        if not wanted or entry["full_name"].lower() in wanted]
              for account in accounts}
    index = 0
    while True:
        holding = [account for account in accounts if queues[account]]
        if stop or not holding:
            break
        progressed = False
        for position, account in enumerate(holding):
            left = options.api_budget - (clients.calls - opened)
            if left <= 0:
                stop = "api budget"
                break
            client = clients.for_owner(account)
            # One account must not spend every later account's allowance: a ceiling
            # denominated in the pass's calls starves whoever is read last, and the pass
            # still reads like progress. So each account gets an equal share of what is
            # left — and a starved account is served again in the next round, because an
            # account that runs out while the ones after it finish early would otherwise
            # leave the pass's own budget unspent (measured on 2026-12-19: three passes
            # in a row stopped on `api budget` having spent 1 100–1 150 of their 3 000
            # calls, with the same nine repositories still unread).
            share = max(1, left // (len(holding) - position))
            account_open = clients.calls
            starved = False
            if (not options.no_levers and scopes.get(account) == "organisation"
                    and account not in lever_scopes):
                lever_scopes.add(account)
                found, missing = lever_values(client, account,
                                              "/orgs/%s/actions/variables" % account, _now())
                levers.extend(found)
                unreadable.extend(missing or [])
            while queues[account]:
                entry = queues[account][0]
                repository = entry["full_name"]
                if clients.calls - account_open >= share:
                    starved = True
                    break
                queues[account].pop(0)
                index += 1
                known = (cursor.get("repos") or {}).get(repository) or {}
                since = options.since or known.get("after")
                if since:
                    since = (_parse(since) - timedelta(minutes=OVERLAP_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    since = (now - timedelta(days=options.first_pass_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
                earliest = since if earliest is None or since < earliest else earliest
                latest, newest_id = known.get("after") or "", int(known.get("id") or 0)
                pending = []
                try:
                    listed = runs_since(client, repository, since, options.until)
                except RateLimited:
                    # A refused *window* is not an unreadable section: the pass stops where
                    # it is, publishes what it read, and the cursor keeps the place. The
                    # publisher's own rule — a 403 must never cost a pass's work.
                    rate_limited = repository
                    stop = "rate limit at %s" % repository
                    break
                # This repository's listing was read: it is reached even if the budget cuts
                # its job reads short, which `stopped` and `runs_skipped` carry. A repository
                # whose listing is refused is not reached, and stays in `unread`.
                reached.append(repository)
                for run in listed:
                    created = _instant(run.get("created_at"))
                    if created and latest and (created, int(run["id"])) <= (latest, newest_id):
                        continue
                    pending.append(run)
                # Job reads are independent, so they are read `workers` at a time: one
                # repository's day is hundreds of runs, and one at a time is what turns a
                # pass into an hour.
                for offset in range(0, len(pending), options.workers):
                    if clients.calls - account_open >= share:
                        starved = True
                        break
                    chunk = pending[offset:offset + options.workers]
                    with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunk)) as pool:
                        futures = [(run, pool.submit(run_record, client, repository, run,
                                                     entry["private"])) for run in chunk]
                        for run, future in futures:
                            created = _instant(run.get("created_at"))
                            try:
                                read.append(future.result())
                            except RateLimited as error:
                                stop = "rate limit (%ds)" % error.wait
                                break
                            except state.Refusal as refusal:
                                refused.append(str(refusal))
                                continue
                            except Failure as error:
                                skipped.append("%s run %s: %s" % (repository, run.get("id"), error))
                                continue
                            if created > latest:
                                latest = created
                            newest_id = max(newest_id, int(run["id"]))
                    if stop:
                        break
                if latest:
                    cursor.setdefault("repos", {})[repository] = {"after": latest,
                                                                  "id": newest_id}
                if not options.no_levers and index % 4 == hour:
                    found, missing = lever_values(client, repository,
                                                  "/repos/%s/actions/variables" % repository,
                                                  _now())
                    levers.extend(found)
                    unreadable.extend(missing or [])
            if starved:
                starved_any = True
            if clients.calls > account_open:
                progressed = True
            if stop:
                break
        if not progressed:
            # A round that read nothing means every account left is out of share and
            # there is nothing the ceiling can still give: the pass is done.
            stop = stop or "api budget"
            break
        if stop:
            break

    if refused:
        # Nothing is published when a record is refused: a snapshot is the whole of
        # what this repository says, and half of it is not a smaller truth.
        for line in refused[:10]:
            print("::error title=Refused::%s" % line)
        raise Failure("%d record(s) refused by the publishing contract; nothing was written"
                      % len(refused))

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    by_day = {}
    for record in read:
        by_day.setdefault(state.day_of(record["created_at"]), []).append(record)
    # A partial may never pass for a whole: the manifest says which scope this was,
    # what it read, what it listed and did not reach, and how much of the estate the
    # denominator is. `complete` is derived from those, not asserted.
    unread = [name for name in inventoried if name not in reached]
    coverage = state.coverage_document(
        kind="scoped" if options.repos else "estate",
        accounts=accounts, repositories=reached, repositories_in_scope=len(inventoried),
        unread=unread,
        window={"since": earliest or generated_at, "until": options.until or generated_at},
        partitions=len(by_day), runs_read=len(read), runs_skipped=len(skipped),
        api_calls=clients.calls - opened,
        # A pass that left repositories unread because it spent its ceiling says so; a
        # scoped pass leaves the rest of the estate unread by construction, which is
        # its `kind` and not a stop.
        # A pass that was cut short says so; a pass that starved an account midway and
        # still reached everything it listed is not a stopped pass, and a `stopped` that
        # reads "api budget" beside an empty `unread` would say it was.
        stopped=stop or ("api budget" if starved_any and unread else None),
        unreadable=len(unreadable))
    if options.dry_run:
        print(json.dumps({"generated_at": generated_at, "coverage": coverage,
                          "levers": len(levers), "skipped": skipped[:5]}, indent=2))
        return 0

    written = {}
    for day, records in sorted(by_day.items()):
        path = out / "observations" / "runs" / ("%s.json.gz" % day)
        existing = state.load_partition(path)
        for record in records:
            existing[str(record["id"])] = record
        state.write_partition(path, list(existing.values()))
        written[day] = len(existing)

    pruned = []
    if options.prune_days:
        limit = (now - timedelta(days=options.prune_days)).strftime("%Y-%m-%d")
        for path in sorted((out / "observations" / "runs").glob("*.json.gz")):
            if state.DAY.match(path.name.split(".")[0]) and path.name.split(".")[0] < limit:
                path.unlink()
                pruned.append(path.name)

    cursor["schema"] = state.SCHEMA
    cursor["generated_at"] = generated_at
    _write(out / "state" / "cursor.json", cursor)
    _write(out / "state" / "repositories.json", {
        "schema": state.SCHEMA, "generated_at": generated_at,
        "accounts": {account: [{"full_name": entry["full_name"], "private": entry["private"]}
                               for entry in rows]
                     for account, rows in inventory.items()}})
    _write(out / "state" / "levers.json", {"schema": state.SCHEMA, "generated_at": generated_at,
                                           "levers": sorted(_dedupe(levers),
                                                            key=lambda row: (row["scope"],
                                                                             row["name"])),
                                           "unreadable": sorted(unreadable,
                                                                key=lambda row: (row["scope"],
                                                                                 row["endpoint"]))})
    # Every partition in the tree, not only the ones this pass wrote. Measured on
    # 2026-12-19: a warm pass that read four runs published a manifest listing one
    # partition while the tree held two days, so the index a consumer reads said the
    # snapshot was a day smaller than it is. The manifest describes the snapshot; what
    # this pass wrote is `written`, and that is what the log says.
    present = {}
    for path in sorted((out / "observations" / "runs").glob("*.json.gz")):
        day = path.name.split(".")[0]
        if state.DAY.match(day):
            present[day] = len(state.load_partition(path))
    _write(out / "state" / "manifest.json", {
        "schema": state.SCHEMA, "generated_at": generated_at,
        "source_window": {"since": earliest or generated_at, "until": generated_at},
        "coverage": coverage,
        "freshness": {"max_age_minutes": state.MAX_AGE_MINUTES,
                      "refuse_stale": True},
        "partitions": [{"day": day, "runs": count} for day, count in sorted(present.items())],
        "pruned": pruned,
    })
    # The push is the last act of a pass, so the tree is checked against its own
    # contract before it can be committed: a snapshot that fails its schema never
    # reaches a reader, and a half-written tree is not a smaller truth.
    state.verify_tree(out)
    print(json.dumps({"generated_at": generated_at, "coverage": coverage,
                      "partitions": written, "pruned": pruned,
                      "unreadable": len(unreadable)}, indent=2))
    for entry in unreadable[:10]:
        print("::warning title=Section unreadable::%s %s answered HTTP %s (%s); published as "
              "unreadable rather than empty" % (entry["scope"], entry["endpoint"],
                                                entry["status"], entry["detail"]))
    if rate_limited:
        # Published, and still red: a pass that did not reach the end of the estate is a
        # fact its reader should see in the run list, not only in a coverage field.
        print("::error title=Stopped on a refused window::the API refused %s after %d run(s); "
              "the snapshot was published and the cursor keeps the place"
              % (rate_limited, len(read)))
        return 1
    for line in skipped[:10]:
        print("::warning title=Run unread::%s" % line)
    return 0


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dedupe(levers):
    seen = {}
    for row in levers:
        seen[(row["scope"], row["name"])] = row
    return list(seen.values())


def _parse(instant):
    try:
        return datetime.fromisoformat(instant.replace("Z", "+00:00"))
    except ValueError as error:
        raise Failure("%s is not an instant" % instant) from error


def _write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, indent=2, sort_keys=True) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(payload)
    temporary.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--accounts", default="victron-venus,ha-homelab,open-ott-play,4alvit")
    parser.add_argument("--out", default=".")
    parser.add_argument("--since", default="", help="ISO instant; defaults to each repository's cursor")
    parser.add_argument("--until", default="",
                        help="ISO instant; read only runs created up to it (a bounded backfill)")
    parser.add_argument("--workers", type=int, default=8,
                        help="runs whose jobs are read at once")
    parser.add_argument("--rate", type=int, default=180,
                        help="calls per minute; 0 runs free and will meet a secondary limit")
    parser.add_argument("--api-budget", type=int, default=900,
                        help="REST calls this pass may spend before it stops cleanly")
    parser.add_argument("--prune-days", type=int, default=state.RETAIN_DAYS,
                        help="drop partitions older than this many days; 0 keeps everything")
    parser.add_argument("--first-pass-days", type=int, default=1,
                        help="how far back a first pass reads a repository it has no cursor for")
    parser.add_argument("--repos", default="",
                        help="comma-separated owner/name; read only these and skip the rest, "
                             "which is how a defect is reproduced without spending a pass")
    parser.add_argument("--no-levers", action="store_true",
                        help="skip the budget levers and publish only run records")
    parser.add_argument("--dry-run", action="store_true", help="read and report, write nothing")
    options = parser.parse_args(argv)
    try:
        return ingest(options)
    except Failure as error:
        print("::error title=Ingest::%s" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
