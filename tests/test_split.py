"""Two kinds of read, and only one of them may stop the snapshot.

The ruling this file tests: a run record is required — if it cannot be read the pass
fails and says where — and the budget levers are supplementary, so a token without
`Variables: read` publishes everything else and records the hole as a typed
`unreadable` entry. What must never happen is a refusal that looks like an empty
answer.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import estate_state as state  # noqa: E402
import ingest  # noqa: E402

REPO = "open-ott-play/ottplay-swop"
RUN = {"id": 50097672464, "path": ".github/workflows/ci.yml", "event": "push",
       "conclusion": "success", "created_at": "2026-12-17T09:00:00Z",
       "run_started_at": "2026-12-17T09:00:05Z", "updated_at": "2026-12-17T09:04:00Z"}
JOB = {"name": "test", "labels": ["ubuntu-24.04"], "started_at": "2026-12-17T09:00:10Z",
       "completed_at": "2026-12-17T09:03:00Z"}
REFUSAL = ('GET /orgs/open-ott-play/actions/variables: HTTP 403 '
           '{"message":"You must be an org admin or have the actions variables '
           'fine-grained permission."}')


class FakeClient:
    """The estate, as four endpoints and the refusals that matter."""

    def __init__(self, *, variables=REFUSAL, runs=None):
        self.variables = variables
        self.runs = runs
        self.calls = 0

    def pages(self, path, params=None):
        self.calls += 1
        if "/actions/variables" in path and self.variables:
            raise ingest.Failure(self.variables)
        if path.endswith("/actions/variables"):
            return []
        if path.endswith("/repos"):
            return [{"full_name": REPO, "private": False}]
        if path.endswith("/actions/runs"):
            if self.runs:
                raise ingest.Failure(self.runs)
            return [RUN]
        if path.endswith("/jobs"):
            return [JOB]
        raise AssertionError("unexpected path %s" % path)


def _lever_pages(fake):
    """The same estate, with one lever the publishing contract refuses."""
    original = fake.pages

    def pages(path, params=None):
        if path.endswith("/actions/variables"):
            return [{"name": "CI_RUNNER_UBICLOUD_BUDGET", "value": "available"},
                    {"name": "CI_RUNNER_BLACKSMITH_BUDGET", "value": "exhausted"},
                    {"name": "CI_RUNNER_SENGI_BUDGET", "value": "Bearer " + "A1b2C3d4" * 8}]
        return original(path, params)

    return pages


class SplitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.temporary.cleanup)
        self.out = Path(self.temporary.name)
        self.environment = mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(
            {"open-ott-play": "not-a-real-token"})})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def run_ingest(self, client):
        with mock.patch.object(ingest, "Client", lambda *a, **k: client):
            return ingest.main(["--accounts", "open-ott-play", "--out", str(self.out),
                                "--since", "2026-12-17T00:00:00Z",
                                "--until", "2026-12-18T00:00:00Z", "--rate", "0"])

    def levers(self):
        return json.loads((self.out / "state" / "levers.json").read_text())

    def test_a_refused_lever_read_publishes_and_is_recorded_as_unreadable(self):
        self.assertEqual(self.run_ingest(FakeClient()), 0)
        document = self.levers()
        self.assertEqual(document["levers"], [])
        # Which sections are asked depends on the pass's rotating per-repository lever
        # read (`index % 4 == hour`), so the claim here is about the section this test
        # is about rather than about how many were asked.
        entry = next(row for row in document["unreadable"]
                     if row["endpoint"] == "/orgs/open-ott-play/actions/variables")
        self.assertEqual(entry["scope"], "open-ott-play")
        self.assertEqual(entry["status"], 403)
        self.assertIn("permission", entry["detail"])
        self.assertRegex(entry["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_the_run_record_is_published_despite_the_refusal(self):
        self.assertEqual(self.run_ingest(FakeClient()), 0)
        partition = state.load_partition(self.out / "observations" / "runs" / "2026-12-17.json.gz")
        self.assertEqual(list(partition), [str(RUN["id"])])
        manifest = json.loads((self.out / "state" / "manifest.json").read_text())
        # Every repository was reached, and a lever section was refused: the runs are
        # published and the snapshot does not claim to be whole.
        self.assertEqual(manifest["coverage"]["unread"], [])
        self.assertGreaterEqual(manifest["coverage"]["unreadable"], 1)
        self.assertFalse(manifest["coverage"]["complete"])

    def test_a_lever_the_contract_will_not_publish_is_withheld_and_said_so(self):
        """Measured on 2026-12-18: a lever whose *name* was longer than 40 characters
        was refused by the scrub and threw away 34 minutes of run records. A lever is
        supplementary; the hole in that one section is what a consumer needs to see."""
        client = FakeClient(variables=None)
        client.pages = _lever_pages(client)
        real = state.lever_record

        def lever_record(scope, name, value):
            if name == "CI_RUNNER_SENGI_BUDGET":
                raise state.Refusal("lever %s %s" % (scope, name), "value", "an opaque key")
            return real(scope, name, value)

        with mock.patch.object(state, "lever_record", lever_record):
            self.assertEqual(self.run_ingest(client), 0)
        document = self.levers()
        # A set of names, not a list: the same lever is read at the organisation scope
        # and again at the repository scope the pass rotates through.
        self.assertEqual(sorted({row["name"] for row in document["levers"]}),
                         ["CI_RUNNER_BLACKSMITH_BUDGET", "CI_RUNNER_UBICLOUD_BUDGET"])
        withheld = [row for row in document["unreadable"] if row["status"] == 200]
        self.assertTrue(withheld, "the refused lever was not recorded anywhere")
        for entry in withheld:
            self.assertEqual(entry["status"], 200)
            self.assertIn("withheld", entry["detail"])
        partition = state.load_partition(self.out / "observations" / "runs" / "2026-12-17.json.gz")
        self.assertEqual(list(partition), [str(RUN["id"])])

    def test_an_unreadable_run_stops_the_pass_and_writes_nothing(self):
        client = FakeClient(runs='GET /repos/x/actions/runs: HTTP 403 '
                                  '{"message":"API rate limit exceeded"}')
        self.assertEqual(self.run_ingest(client), 1)
        self.assertFalse((self.out / "state" / "levers.json").exists())
        self.assertFalse((self.out / "observations").exists())

    def test_the_published_tree_passes_its_own_check(self):
        self.run_ingest(FakeClient())
        self.assertIn("partitions", state.verify_tree(self.out))

    def test_a_partition_that_breaks_the_schema_fails_the_check(self):
        self.run_ingest(FakeClient())
        path = self.out / "observations" / "runs" / "2026-12-17.json.gz"
        state.write_partition(path, [dict(state.load_partition(path)[str(RUN["id"])],
                                          conclusion="something else")])
        with self.assertRaises(state.Refusal):
            state.verify_tree(self.out)


class UnreadableRecordTests(unittest.TestCase):
    """The record that separates 'refused' from 'empty'."""

    def test_a_permission_refusal_is_a_typed_record(self):
        record = state.unreadable_record("victron-venus", "/orgs/victron-venus/actions/variables",
                                         403, "permission: You must be an org admin", "2026-12-18T22:00:00Z")
        self.assertEqual(record["status"], 403)

    def test_a_message_that_is_not_a_bounded_sentence_is_refused(self):
        for detail in ("see https://example.test/x", "a" * 250, "token ghp_" + "a" * 30):
            with self.assertRaises(state.Refusal):
                state.unreadable_record("victron-venus", "/orgs/victron-venus/actions/variables",
                                        403, detail, "2026-12-18T22:00:00Z")

    def test_a_status_that_is_not_an_http_status_is_refused(self):
        with self.assertRaises(state.Refusal):
            state.unreadable_record("victron-venus", "/orgs/victron-venus/actions/variables",
                                    0, "unreadable", "2026-12-18T22:00:00Z")


if __name__ == "__main__":
    unittest.main()
