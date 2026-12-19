"""The contract every snapshot in this repository is published under.

A public repository that copies fields out of an API is one careless field away from
publishing somebody's log line. On 2026-12-18 this estate carried a message
containing an internal URL and an account identifier out of a run log that nobody
had decided to publish — so the rule here is structural rather than a review habit:

* **every field is typed and bounded.** A value that is not the shape its field
  declares is refused, not serialised. There is no "string" field in this schema
  that accepts arbitrary text.
* **the scrub refuses rather than redacts.** A string that looks like a credential,
  a URL, an address or a runner path stops the whole publish and names the field and
  the record it came from. Rewriting a value silently is worse than refusing,
  because the reader cannot tell what changed and the writer cannot tell what leaked.
* **nothing is published that a consumer does not need.** A record carries the run,
  what it was, how long it took and what it cost. It carries no message, no log, no
  command line, no path, no login, no commit id.

The types are declared as regular expressions and bounds in one table so the schema
and the scrub cannot drift apart: `RULES` decides what a field may be, `FORBIDDEN`
decides what no field may contain whatever it declares.
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

SCHEMA = 1
# A snapshot older than this is not a snapshot a consumer may decide on: the
# freshness contract in README.md names the same figure, and a consumer that cannot
# honour it falls back to the API rather than reading a stale answer.
MAX_AGE_MINUTES = 120
RETAIN_DAYS = 35

INSTANT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
DAY = re.compile(r"^\d{4}-\d\d-\d\d$")
SLUG = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
FULL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,50}/[A-Za-z0-9_.-]{1,100}$")
WORKFLOW = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
# A job or check name is authored by whoever writes the workflow, so it is the one
# free-ish string here: bounded length, and a charset that cannot spell a URL, an
# address or a path.
NAME = re.compile(r"^[\w .@/()\[\]+:=#,-]{1,120}$")
LABEL = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")

EVENTS = frozenset({
    "push", "pull_request", "pull_request_target", "schedule", "workflow_dispatch",
    "workflow_run", "workflow_call", "release", "merge_group", "repository_dispatch",
    "issue_comment", "pull_request_review", "unknown",
})
CONCLUSIONS = frozenset({
    "success", "failure", "cancelled", "skipped", "timed_out", "action_required",
    "neutral", "stale", "startup_failure", "in_progress", "queued", "unknown",
})
RUNNER_CLASSES = frozenset({"hosted", "self-hosted", "broker", "managed", "unknown"})
LEVER_VALUES = frozenset({"available", "exhausted", ""})

# provider -> nothing provider-specific; the names are the ones the budget publisher
# uses, and a name that is not one of these is not a lever this repository stores.
LEVER = re.compile(r"^CI_(?:RUNNER_[A-Z]+|HOSTED)_BUDGET$")
# The one non-authored string this repository publishes: the platform's own refusal,
# bounded to a sentence and scrubbed like everything else. It is not a log excerpt and
# it is never taken from our side of the wire.
REASON = re.compile(r"^[\w .,'()/:;-]{1,200}$")
ENDPOINT = re.compile(r"^/[A-Za-z0-9_./{}-]{1,200}$")
PROVIDERS = frozenset({"github-hosted", "blacksmith", "sengi", "ubicloud", "runcloud"})

# What no field may contain, whatever its type declares. Each pattern is a thing the
# estate has seen leak, or the shape a leak takes: a token prefix, a bearer value, a
# URL (which carries hosts and sometimes userinfo), an address, a runner path, and a
# long opaque run of characters that is much more likely to be a key than a word.
FORBIDDEN = (
    ("a token prefix", re.compile(r"(gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|"
                                  r"xox[baprs]-[A-Za-z0-9-]{6,}|AKIA[0-9A-Z]{12,})")),
    ("a bearer value", re.compile(r"(?i)(bearer\s+\S|authorization\s*:|basic\s+[A-Za-z0-9+/=]{8,})")),
    ("a URL", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")),
    ("an address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("a filesystem path", re.compile(r"(?<![\w.])/(?:Users|home|runner|tmp|private|var|opt|etc)/")),
    # A token, never a name: the earlier form `[A-Za-z0-9+/=_-]{40,}` refused
    # `victron-venus/venus-os-integration-patterns`, which is 43 characters of a
    # repository that this repository is supposed to publish. A credential has no
    # hyphen or slash in its body, so those separate it from every name here.
    ("an opaque key", re.compile(r"[A-Za-z0-9+]{32,}={0,2}|\b[A-Za-z0-9]{8,}_[A-Za-z0-9_]{24,}\b")),
    ("a credential word", re.compile(r"(?i)\b(password|passwd|secret|private_key|api[_-]?key)\b\s*[:=]")),
)


class Refusal(Exception):
    """A record this repository will not publish, and the field that stopped it."""

    def __init__(self, where, field, why):
        super().__init__("%s: field %r carries %s, so nothing was published" % (where, field, why))
        self.where = where
        self.field = field
        self.why = why


def _strings(record, prefix=""):
    """Every string in a record, with the path that reaches it."""
    for name, value in record.items():
        where = "%s.%s" % (prefix, name) if prefix else name
        if isinstance(value, str):
            yield where, value
        elif isinstance(value, dict):
            yield from _strings(value, where)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, str):
                    yield "%s[%d]" % (where, index), item
                elif isinstance(item, dict):
                    yield from _strings(item, "%s[%d]" % (where, index))


def scrub(record, where):
    """Refuse a record that carries anything this repository may not publish."""
    for field, value in _strings(record):
        for why, pattern in FORBIDDEN:
            if pattern.search(value):
                raise Refusal(where, field, why)


def _typed(record, field, pattern, label, where):
    value = record.get(field)
    if not isinstance(value, str) or not pattern.match(value):
        raise Refusal(where, field, "a value that is not %s" % label)


def _bounded(record, field, low, high, where):
    value = record.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refusal(where, field, "a value outside %d..%d" % (low, high))


def _choice(record, field, allowed, where):
    if record.get(field) not in allowed:
        raise Refusal(where, field, "a value outside %s" % sorted(allowed))


def validate_run(record, where=None):
    """One run record against the table, then against the scrub.

    The table comes first so a refusal names the type that was broken rather than a
    pattern that happened to match, and the scrub comes second because a value can be
    the right shape and still be something nobody meant to publish.
    """
    where = where or "run %s" % record.get("id")
    _typed(record, "repository", FULL_NAME, "an owner/name", where)
    _bounded(record, "id", 1, 2 ** 62, where)
    _typed(record, "workflow", WORKFLOW, "a workflow file name", where)
    _choice(record, "event", EVENTS, where)
    _choice(record, "conclusion", CONCLUSIONS, where)
    _choice(record, "runner_class", RUNNER_CLASSES, where)
    _typed(record, "created_at", INSTANT, "an instant", where)
    _typed(record, "started_at", INSTANT, "an instant", where)
    _typed(record, "completed_at", INSTANT, "an instant", where)
    _bounded(record, "duration_seconds", 0, 7 * 24 * 3600, where)
    _bounded(record, "jobs", 0, 10000, where)
    if not isinstance(record.get("private"), bool):
        raise Refusal(where, "private", "a value that is not a boolean")
    # Minutes are published per **label family**, which is what the scheduler
    # records and what a consumer converts to a provider's unit itself. The weights
    # (a sengi credit, a Ubicloud 2-vCPU minute) are arithmetic that belongs to the
    # publisher that already owns them; a second copy here would be a second place
    # they can disagree.
    minutes = record.get("minutes")
    if not isinstance(minutes, dict):
        raise Refusal(where, "minutes", "a value that is not a map of label to minutes")
    for family, value in minutes.items():
        if not isinstance(family, str) or not LABEL.match(family):
            raise Refusal(where, "minutes." + str(family), "a value that is not a label")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10 ** 6:
            raise Refusal(where, "minutes." + family, "a value outside 0..1000000")
    for index, job in enumerate(record.get("labels") or []):
        if not isinstance(job, str) or not LABEL.match(job):
            raise Refusal(where, "labels[%d]" % index, "a value that is not a label")
    scrub(record, where)
    return record


def run_record(*, repository, run_id, workflow, event, conclusion, created_at, started_at,
               completed_at, duration_seconds, jobs, private, minutes, runner_class,
               labels=None):
    """A run record, built only from the fields this repository publishes."""
    return validate_run({
        "repository": repository, "id": int(run_id), "workflow": workflow,
        "event": event if event in EVENTS else "unknown",
        "conclusion": conclusion if conclusion in CONCLUSIONS else "unknown",
        "created_at": created_at, "started_at": started_at or created_at,
        "completed_at": completed_at or started_at or created_at,
        "duration_seconds": int(max(0, duration_seconds)), "jobs": int(jobs),
        "private": bool(private), "minutes": {name: round(float(value), 3)
                                              for name, value in minutes.items()},
        "runner_class": runner_class, "labels": sorted(set(labels or []))[:8],
    })


def lever_record(scope, name, value):
    """One budget lever, at the scope it was read from."""
    record = {"scope": scope, "name": name, "value": value if value in LEVER_VALUES else ""}
    where = "lever %s %s" % (scope, name)
    if not FULL_NAME.match(scope) and not SLUG.match(scope):
        raise Refusal(where, "scope", "a value that is not an account or a repository")
    if not LEVER.match(name):
        raise Refusal(where, "name", "a value that is not a budget lever")
    if record["value"] not in LEVER_VALUES:
        raise Refusal(where, "value", "a value that is not a lever state")
    scrub(record, where)
    return record


def unreadable_record(scope, endpoint, status, detail, at):
    """A section that was refused, as a fact rather than as an absence.

    The distinction this repository exists to keep: an empty answer and a refused read
    look identical in a list, and only one of them is true. This is the record that
    makes the difference readable — what was asked, what answered, when.
    """
    record = {"scope": str(scope), "endpoint": str(endpoint), "status": int(status),
              "detail": str(detail)[:200], "at": str(at)}
    where = "unreadable %s %s" % (scope, endpoint)
    if not FULL_NAME.match(record["scope"]) and not SLUG.match(record["scope"]):
        raise Refusal(where, "scope", "a value that is not an account or a repository")
    if not ENDPOINT.match(record["endpoint"]):
        raise Refusal(where, "endpoint", "a value that is not an endpoint path")
    if not 100 <= record["status"] <= 599:
        raise Refusal(where, "status", "a value that is not an HTTP status")
    if record["detail"] and not REASON.match(record["detail"]):
        raise Refusal(where, "detail", "a value that is not a bounded sentence")
    if not INSTANT.match(record["at"]):
        raise Refusal(where, "at", "a value that is not an instant")
    scrub(record, where)
    return record


def snapshot(*, generated_at, since, until, cursor, coverage, records):
    """The document a consumer reads, with the two facts it must be able to trust."""
    document = {
        "schema": SCHEMA, "generated_at": generated_at,
        "source_window": {"since": since, "until": until},
        "cursor": cursor, "coverage": coverage, "records": records,
    }
    if not INSTANT.match(generated_at):
        raise Refusal("snapshot", "generated_at", "a value that is not an instant")
    return document


def day_of(instant):
    """The partition an instant belongs to, in UTC."""
    return instant[:10]


def load_partition(path):
    """A day's records, or none when the partition has not been written yet."""
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        document = json.load(handle)
    return {str(record["id"]): record for record in document.get("records") or []}


def write_partition(path, records):
    """Write one day, atomically, with the records ordered by id."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(records, key=lambda record: int(record["id"]))
    payload = json.dumps({"schema": SCHEMA, "day": path.name.split(".")[0],
                          "records": ordered}, sort_keys=True).encode()
    temporary = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(temporary, "wb") as handle:
        handle.write(payload)
    temporary.replace(path)


def verify_levers(document):
    """A levers document: typed records, and the refusals that explain an empty one."""
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise Refusal("state/levers.json", "schema", "a value that is not this schema")
    for index, record in enumerate(document.get("levers") or []):
        lever_record(record["scope"], record["name"], record["value"])
        if record != lever_record(record["scope"], record["name"], record["value"]):
            raise Refusal("state/levers.json", "levers[%d]" % index, "a record this schema did not write")
    for index, record in enumerate(document.get("unreadable") or []):
        unreadable_record(record["scope"], record["endpoint"], record["status"],
                          record.get("detail", ""), record["at"])


COVERAGE_KINDS = frozenset({"estate", "scoped"})


def coverage_document(*, kind, accounts, repositories, repositories_in_scope, unread,
                      window, partitions, runs_read, runs_skipped, api_calls, stopped,
                      unreadable=0):
    """What this snapshot read, in a shape a reader can ask questions of.

    The rule this exists for: **a partial may never pass for a whole**. A scoped read
    is published as `kind: "scoped"` and is never `complete`, because it is a part of
    the estate by construction; `repositories_in_scope` gives the denominator and
    `unread` names what the pass listed but did not reach, so a consumer can compute
    both "how much of the estate is here" and "what is missing" from the file itself.

    `complete` is derived, never asserted: it is true only for an estate pass that
    named nothing it failed to read — no repository it did not reach, and no section
    that answered a refusal. A pass whose levers answered 403 has not read the estate's
    levers, whatever it managed with the runs, and saying so in one field is the
    difference between a partial and a whole.
    """
    document = {
        "kind": str(kind),
        "accounts": sorted({str(name) for name in accounts}),
        "repositories": sorted({str(name) for name in repositories}),
        "repositories_in_scope": int(repositories_in_scope),
        "unread": sorted({str(name) for name in unread}),
        "window": {"since": str(window["since"]), "until": str(window["until"])},
        "partitions": int(partitions),
        "runs_read": int(runs_read),
        "runs_skipped": int(runs_skipped),
        "api_calls": int(api_calls),
        "stopped": str(stopped) if stopped else None,
        "unreadable": int(unreadable),
        "complete": kind == "estate" and not unread and not unreadable,
    }
    verify_coverage(document)
    return document


def verify_coverage(document):
    """A coverage a reader can act on, or no snapshot at all."""
    where = "state/manifest.json"
    if not isinstance(document, dict):
        raise Refusal(where, "coverage", "a value that is not a coverage document")
    if document.get("kind") not in COVERAGE_KINDS:
        raise Refusal(where, "coverage.kind", "a value that is not a pass scope")
    accounts = document.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        raise Refusal(where, "coverage.accounts", "a value that is not a list of accounts")
    for account in accounts:
        if not SLUG.match(str(account)):
            raise Refusal(where, "coverage.accounts", "a value that is not an account name")
    repositories = document.get("repositories")
    unread = document.get("unread")
    if not isinstance(repositories, list) or not isinstance(unread, list):
        raise Refusal(where, "coverage.repositories", "a value that is not a list")
    for name in list(repositories) + list(unread):
        if not FULL_NAME.match(str(name)):
            raise Refusal(where, "coverage.repositories", "a value that is not a repository")
    if len(set(repositories) & set(unread)) != 0:
        raise Refusal(where, "coverage.unread", "a repository both read and unread")
    _bounded(document, "repositories_in_scope", 0, 100000, where)
    if document["repositories_in_scope"] < len(repositories):
        raise Refusal(where, "coverage.repositories_in_scope",
                      "a denominator smaller than what was read")
    if "unreadable" not in document:
        # Refused rather than defaulted: a coverage written before this field existed
        # cannot say whether it had a refused section, and reading its absence as "none"
        # is the missing-field-as-false-verdict defect this repository exists to avoid.
        raise Refusal(where, "coverage.unreadable",
                      "a coverage that does not say how many sections were unreadable")
    for field in ("partitions", "runs_read", "runs_skipped", "api_calls", "unreadable"):
        _bounded(document, field, 0, 100000000, where)
    window = document.get("window") or {}
    for edge in ("since", "until"):
        if not INSTANT.match(str(window.get(edge) or "")):
            raise Refusal(where, "coverage.window", "a value that is not an instant")
    if document.get("kind") == "scoped" and document.get("complete"):
        raise Refusal(where, "coverage.complete",
                      "a claim of completeness from a pass that read part of the estate")
    if bool(document.get("complete")) != (document.get("kind") == "estate" and not unread
                                          and not document["unreadable"]):
        raise Refusal(where, "coverage.complete",
                      "a completeness that does not match what the pass named as unread "
                      "or unreadable")


def verify_manifest(document):
    """A manifest: the two facts a consumer trusts, and nothing it has to guess."""
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise Refusal("state/manifest.json", "schema", "a value that is not this schema")
    if not INSTANT.match(str(document.get("generated_at") or "")):
        raise Refusal("state/manifest.json", "generated_at", "a value that is not an instant")
    freshness = document.get("freshness") or {}
    if freshness.get("max_age_minutes") != MAX_AGE_MINUTES:
        raise Refusal("state/manifest.json", "freshness", "a value that is not the published age")
    verify_coverage(document.get("coverage"))
    for index, partition in enumerate(document.get("partitions") or []):
        if not DAY.match(str(partition.get("day") or "")):
            raise Refusal("state/manifest.json", "partitions[%d].day" % index,
                          "a value that is not a UTC day")


def verify_tree(root):
    """Every file this repository publishes, against the contract, before it is pushed.

    The push is the last act of a pass: a snapshot that fails its own schema is never
    committed, so a reader never sees a half-written tree.
    """
    root = Path(root)
    manifest = json.loads((root / "state" / "manifest.json").read_text())
    verify_manifest(manifest)
    verify_levers(json.loads((root / "state" / "levers.json").read_text()))
    days = {partition["day"] for partition in manifest.get("partitions") or []}
    for day in sorted(days):
        path = root / "observations" / "runs" / ("%s.json.gz" % day)
        if not path.exists():
            raise Refusal("state/manifest.json", "partitions", "a day with no partition: " + day)
        for record in load_partition(path).values():
            validate_run(record)
    on_disk = {path.name.split(".")[0]
               for path in (root / "observations" / "runs").glob("*.json.gz")
               if DAY.match(path.name.split(".")[0])}
    if on_disk - days:
        # A manifest that does not list a partition it publishes is an index that
        # disagrees with the thing it indexes, and a consumer reading it would believe
        # the snapshot is smaller than it is.
        raise Refusal("state/manifest.json", "partitions",
                      "a partition the manifest does not list: " + ", ".join(sorted(on_disk - days)))
    for path in sorted((root / "observations" / "runs").glob("*.json.gz")):
        for record in load_partition(path).values():
            validate_run(record)
    return {"partitions": len(days)}
