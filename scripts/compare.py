#!/usr/bin/env python3
"""Answer one question twice — from the snapshot and from the API — and compare.

The point of this repository is that a consumer can trust a file instead of spending
quota, and the only honest way to earn that is to ask the same question of both and
require the same answer. This is the acceptance test, not a unit test: it reads the
real API for the same window the snapshot covers and refuses to agree by accident.

    python3 scripts/compare.py --day 2026-12-18 --out .
    python3 scripts/compare.py --day 2026-12-18 --out . --sink-only

The question: *for every run created on that day, in the repositories this snapshot
covers, what is its outcome, its duration and its minutes by label family?* The
answer is compared as a sorted set of (repository, run id, record), so a missing run,
an extra run and a changed figure are all differences.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import estate_state as state  # noqa: E402
import ingest  # noqa: E402


def from_sink(out, day):
    """The snapshot's answer for one day, keyed by (repository, id)."""
    document = json.loads((out / "state" / "manifest.json").read_text())
    generates = document.get("generated_at", "")
    path = out / "observations" / "runs" / ("%s.json.gz" % day)
    if not path.exists():
        return {}, {"generated_at": generates, "runs": 0, "partition": None}
    rows = state.load_partition(path)
    return {(record["repository"], int(record["id"])): record for record in rows.values()}, {
        "generated_at": generates, "runs": len(rows), "partition": path.name}


def from_api(clients, repositories, day, workers=8):
    """The same answer, re-derived from the API for the same window.

    Read `workers` runs at a time, exactly as the ingest reads them: a day of this
    estate is thousands of runs, and a sequential re-read is both slow and the shape of
    request that a secondary limit refuses. Each repository is read with the token
    minted for the account that owns it, because that is how the snapshot was read and
    a comparison against a different identity is not a comparison. A refusal stops the
    comparison where it reached and names the run — it is never retried into.
    """
    since = "%sT00:00:00Z" % day
    until = "%sT23:59:59Z" % day
    wanted = []
    for entry in repositories:
        client = clients.for_owner(ingest.owner_of(entry["full_name"]))
        for run in ingest.runs_since(client, entry["full_name"], since):
            created = str(run.get("created_at") or "")
            if since <= created <= until:
                wanted.append((entry, run))
    answer = {}
    for offset in range(0, len(wanted), workers):
        chunk = wanted[offset:offset + workers]
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunk)) as pool:
            futures = [(entry, run, pool.submit(
                ingest.run_record, clients.for_owner(ingest.owner_of(entry["full_name"])),
                entry["full_name"], run, entry["private"]))
                       for entry, run in chunk]
            for entry, run, future in futures:
                try:
                    record = future.result()
                except ingest.RateLimited as error:
                    raise SystemExit(
                        "::error title=Refused::the API refused the comparison at %s run %s "
                        "after %d run(s) (%s); the answer is unproven, not different"
                        % (entry["full_name"], run.get("id"), len(answer), error))
                answer[(record["repository"], int(record["id"]))] = record
    return answer


def compare(sink, api):
    """Every difference, named, so a failure says which run and which figure."""
    differences = []
    for key in sorted(set(api) - set(sink)):
        differences.append("missing from the snapshot: %s run %s (%s)" % (key[0], key[1],
                                                                        api[key]["created_at"]))
    for key in sorted(set(sink) - set(api)):
        differences.append("present in the snapshot and not in the API: %s run %s"
                           % (key[0], key[1]))
    for key in sorted(set(sink) & set(api)):
        for field in sorted(sink[key]):
            if sink[key][field] == api[key][field]:
                continue
            differences.append("%s run %s: %s reads %r in the snapshot and %r from the API"
                               % (key[0], key[1], field, sink[key][field], api[key][field]))
    return differences


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--day", required=True, help="the UTC day to compare, YYYY-MM-DD")
    parser.add_argument("--out", default=".", help="the snapshot root")
    parser.add_argument("--sink-only", action="store_true",
                        help="print the snapshot's answer without spending a call")
    parser.add_argument("--workers", type=int, default=8,
                        help="runs read at once from the API side")
    parser.add_argument("--rate", type=int, default=180,
                        help="calls per minute; 0 runs free and will meet a secondary limit")
    parser.add_argument("--api-budget", type=int, default=1200,
                        help="calls the API side may spend before it refuses")
    options = parser.parse_args(argv)
    out = Path(options.out).resolve()
    if not state.DAY.match(options.day):
        print("::error title=Refused::%s is not a UTC day" % options.day)
        return 1

    sink, facts = from_sink(out, options.day)
    print("snapshot %s: %d run(s) on %s, generated %s"
          % (facts.get("partition") or "(no partition)", facts["runs"], options.day,
             facts["generated_at"] or "unknown"))
    if options.sink_only:
        print(json.dumps([sink[key] for key in sorted(sink)], indent=2, sort_keys=True))
        return 0

    repositories = json.loads((out / "state" / "repositories.json").read_text())["accounts"]
    wanted = [entry for rows in repositories.values() for entry in rows]
    try:
        clients = ingest.Clients(ingest.tokens_for(sorted(repositories)),
                                 rate=options.rate)
    except ingest.Failure as error:
        print("::error title=Refused::%s" % error)
        return 1
    coverage = (json.loads((out / "state" / "manifest.json").read_text()).get("coverage") or {})
    answer = from_api(clients, wanted, options.day, workers=options.workers)
    print("api: %d run(s) on %s across %d repositories, %d call(s)"
          % (len(answer), options.day, len(wanted), clients.calls))

    differences = compare(sink, answer)
    if not coverage.get("complete", True):
        # An incomplete pass is a snapshot that has not read the whole estate yet. It
        # cannot be declared identical to the API even when everything it holds agrees:
        # the runs it never reached are exactly the ones nobody can see are missing.
        print("::error title=Incomplete snapshot::the pass that wrote this snapshot stopped at "
              "%s, so it cannot be accepted as the day's answer"
              % (coverage.get("stopped") or "an unstated reason"))
        return 2
    if differences:
        for line in differences[:20]:
            print("::error title=Disagreement::%s" % line)
        print("::error title=Not identical::%d difference(s) between the snapshot and the API"
              % len(differences))
        return 1
    print("::notice title=Identical::the snapshot and the API answer %d run(s) the same way"
          % len(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
