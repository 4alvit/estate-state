"""Four accounts, four tokens, one pass — and a denominator that means something.

Two defects this file pins down, both measured on 2026-12-19 rather than reasoned:

* a 3000-call pass spent its whole budget inside the first account, never enumerated
  the other three, and published `coverage.accounts` naming four while
  `repositories_in_scope` counted one. Nothing in that manifest could tell a pass that
  finished the estate from one that never looked at three quarters of it;
* the map is one token per owner, so a repository read with another account's token is
  the exact mistake the App exists to make impossible.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest  # noqa: E402

ACCOUNTS = {"victron-venus": ["victron-venus/a", "victron-venus/b", "victron-venus/c"],
            "ha-homelab": ["ha-homelab/x", "ha-homelab/y", "ha-homelab/z"]}


class FakeEstate:
    """The API as far as this pass can tell: per-owner listings and a few runs."""

    def __init__(self, owner, meter, wanted, overrides=None):
        self.owner = owner
        self.meter = meter
        self.wanted = wanted
        self.overrides = overrides or {}
        self.asked = []

    def pages(self, path, params=None):
        self.meter[0] += 1
        self.asked.append(path)
        if path in self.overrides:
            raise self.overrides[path]
        if path == "/orgs/%s/repos" % self.owner:
            return [{"full_name": name, "private": False} for name in self.wanted]
        if path.endswith("/actions/variables"):
            return []
        if path.endswith("/actions/runs"):
            repository = path.split("/")[2:4]
            return [{"id": 500 + index, "path": ".github/workflows/ci.yml", "event": "push",
                     "conclusion": "success", "created_at": "2026-12-17T09:00:00Z",
                     "run_started_at": "2026-12-17T09:00:05Z",
                     "updated_at": "2026-12-17T09:04:00Z"}
                    for index, _ in enumerate(repository)]
        if path.endswith("/jobs"):
            return [{"name": "test", "labels": ["ubuntu-24.04"],
                     "started_at": "2026-12-17T09:00:10Z",
                     "completed_at": "2026-12-17T09:03:00Z"}]
        raise AssertionError("unexpected path %s" % path)


class Accounting(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.temporary.cleanup)
        self.out = Path(self.temporary.name)
        table = {name: "ghs_" + name for name in ACCOUNTS}
        self.environment = mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)},
                                           clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.built = {}

    def run_ingest(self, budget, overrides=None, arguments=()):
        def factory(token, owner="", **kwargs):
            # The pass's own counter, not one of this test's: the budget is the pass's
            # and a fake that counted somewhere else would never spend it.
            self.built[owner] = FakeEstate(owner, kwargs["meter"], ACCOUNTS[owner], overrides)
            return self.built[owner]

        with mock.patch.object(ingest, "Client", factory):
            return ingest.main(["--accounts", ",".join(ACCOUNTS), "--out", str(self.out),
                                "--since", "2026-12-17T00:00:00Z",
                                "--until", "2026-12-18T00:00:00Z", "--rate", "0",
                                "--workers", "4", "--api-budget", str(budget),
                                "--no-levers", *arguments])

    def manifest(self):
        return json.loads((self.out / "state" / "manifest.json").read_text())

    def test_a_pass_that_stops_early_still_counts_every_account_it_claims(self):
        self.assertEqual(self.run_ingest(budget=4), 0)
        coverage = self.manifest()["coverage"]
        self.assertEqual(coverage["accounts"], sorted(ACCOUNTS))
        self.assertEqual(coverage["repositories_in_scope"], 6)
        self.assertFalse(coverage["complete"])
        self.assertIn("api budget", coverage["stopped"])
        self.assertEqual(sorted(coverage["unread"]),
                         sorted(set(sum(ACCOUNTS.values(), [])) - set(coverage["repositories"])))

    def test_a_budget_is_shared_so_the_last_account_is_not_starved(self):
        """The measured defect: one account spending every later account's allowance."""
        self.assertEqual(self.run_ingest(budget=6), 0)
        coverage = self.manifest()["coverage"]
        self.assertTrue(any(name.startswith("ha-homelab/") for name in coverage["repositories"]),
                        "the second account was never reached: %s" % coverage["repositories"])

    def test_every_repository_is_read_with_the_token_of_the_account_that_owns_it(self):
        self.assertEqual(self.run_ingest(budget=900), 0)
        for owner, estate in self.built.items():
            for path in estate.asked:
                if path.startswith("/repos/"):
                    self.assertEqual(path.split("/")[2], owner,
                                     "%s was read by the client for %s" % (path, owner))

    def test_a_starved_account_is_served_again_when_the_others_finish_early(self):
        """Measured on 2026-12-19: three passes in a row stopped on `api budget` having
        spent 1 100-1 150 of their 3 000 calls, with the same nine repositories unread.
        The account that still had work had used its share; the accounts after it had
        nothing left to spend theirs on, and the pass closed with its budget unspent. A
        starved account is served again in the next round."""
        self.assertEqual(self.run_ingest(budget=10), 0)
        reached = self.manifest()["coverage"]["repositories"]
        # One round of this budget reaches one repository per account; the second round
        # is what makes it two each.
        self.assertEqual(len(reached), 4)
        self.assertEqual(sorted({name.split("/")[0] for name in reached}), sorted(ACCOUNTS))

    def test_a_pass_that_reaches_everything_is_complete(self):
        self.assertEqual(self.run_ingest(budget=900), 0)
        coverage = self.manifest()["coverage"]
        self.assertEqual(coverage["unread"], [])
        self.assertEqual(coverage["repositories_in_scope"], 6)
        # Reached everything, so it is not a stopped pass: an account that starved
        # midway and was served again is not a `stopped: api budget` beside an empty
        # `unread` (measured on 2026-12-19, pass 10 read all 117 and said it stopped).
        self.assertIsNone(coverage["stopped"])
        self.assertTrue(coverage["complete"])

    def test_the_manifest_lists_every_partition_the_tree_holds(self):
        """Measured on 2026-12-19: a warm pass read four runs, published a manifest with
        one partition, and left the previous day's partition in the tree unlisted. The
        manifest is the index a consumer reads, so it describes the snapshot — not the
        part of it this pass happened to touch."""
        state = __import__("estate_state")
        earlier = self.out / "observations" / "runs" / "2026-12-16.json.gz"
        state.write_partition(earlier, [state.run_record(
            repository="victron-venus/a", run_id=1, workflow="ci.yml", event="push",
            conclusion="success", created_at="2026-12-16T10:00:00Z",
            started_at="2026-12-16T10:00:00Z", completed_at="2026-12-16T10:01:00Z",
            duration_seconds=60, jobs=1, private=False, minutes={"ubuntu-24.04": 1.0},
            runner_class="hosted", labels=["ubuntu-24.04"])])
        self.assertEqual(self.run_ingest(budget=900), 0)
        listed = [entry["day"] for entry in self.manifest()["partitions"]]
        self.assertEqual(listed, ["2026-12-16", "2026-12-17"])
        self.assertTrue(state.verify_tree(self.out))

    def test_an_account_whose_inventory_cannot_be_read_fails_the_pass(self):
        refused = {(name, "/orgs/%s/repos" % name): ingest.Failure("no") for name in ()}
        del refused
        overrides = {"/orgs/ha-homelab/repos": ingest.Failure(
            "GET /orgs/ha-homelab/repos: HTTP 403 Forbidden")}
        self.assertEqual(self.run_ingest(budget=900, overrides=overrides), 1)
        self.assertFalse((self.out / "state" / "manifest.json").exists())

    def test_a_repository_of_an_account_with_no_token_is_named(self):
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps({"victron-venus": "ghs"})},
                             clear=True):
            with self.assertRaises(ingest.Failure) as caught:
                ingest.tokens_for(list(ACCOUNTS))
        self.assertIn("ha-homelab", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
