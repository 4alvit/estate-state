"""The publishing contract: what may be published, and what stops the publish."""

import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import estate_state as state  # noqa: E402
import ingest  # noqa: E402


def sample(**overrides):
    record = {
        "repository": "victron-venus/dbus-pump", "id": 17345212345, "workflow": "ci.yml",
        "event": "pull_request", "conclusion": "success",
        "created_at": "2026-12-18T09:12:00Z", "started_at": "2026-12-18T09:12:30Z",
        "completed_at": "2026-12-18T09:20:00Z", "duration_seconds": 450, "jobs": 3,
        "private": False, "minutes": {"ubuntu-24.04": 7.5, "jit-ci-arm64": 2.0},
        "runner_class": "hosted", "labels": ["ubuntu-24.04"],
    }
    record.update(overrides)
    return record


class TypeTests(unittest.TestCase):
    """A value that is not the shape its field declares is refused, not serialised."""

    def test_a_good_record_passes(self):
        self.assertEqual(state.validate_run(sample())["id"], 17345212345)

    def test_a_free_text_field_is_not_in_the_schema(self):
        # There is no string field that accepts arbitrary text: a job name is the one
        # free-ish value, and even it cannot spell a URL or a path.
        with self.assertRaises(state.Refusal) as caught:
            state.validate_run(sample(labels=["a label with a space and $pecial"]))
        self.assertIn("labels[0]", str(caught.exception))

    def test_an_unknown_conclusion_is_refused_rather_than_stored(self):
        with self.assertRaises(state.Refusal):
            state.validate_run(sample(conclusion="success-ish"))

    def test_a_number_outside_its_bound_is_refused(self):
        with self.assertRaises(state.Refusal):
            state.validate_run(sample(duration_seconds=10 ** 9))

    def test_a_repository_that_is_not_owner_name_is_refused(self):
        for repository in ("victron-venus", "own er/name", "a/b/c", ""):
            with self.assertRaises(state.Refusal, msg=repository):
                state.validate_run(sample(repository=repository))

    def test_minutes_must_be_a_label_family_and_not_a_sentence(self):
        with self.assertRaises(state.Refusal):
            state.validate_run(sample(minutes={"ubuntu 24.04 job": 3}))


class ScrubTests(unittest.TestCase):
    """A value can be the right shape and still be something nobody meant to publish.

    The scrub is tested on a document of its own rather than through a record field,
    because every field here is typed tightly enough to refuse most of these first.
    That is the point of testing the layer: it is the one that has to keep working
    when a future field is added with a looser type.
    """

    def assert_refused(self, value, why):
        with self.assertRaises(state.Refusal) as caught:
            state.scrub({"note": value}, "record 7")
        self.assertIn(why, caught.exception.why)
        self.assertEqual(caught.exception.field, "note")
        self.assertIn("record 7", str(caught.exception))

    def test_a_token_prefix_is_refused(self):
        self.assert_refused("ghp_ab12cd34ef56gh78ij90kl12mn34op56", "a token prefix")
        self.assert_refused("github_pat_" + "A1" * 12, "a token prefix")

    def test_a_bearer_value_is_refused(self):
        self.assert_refused("Bearer abcdef123456", "a bearer value")

    def test_a_url_is_refused(self):
        self.assert_refused("see https://example.test/here", "a URL")

    def test_an_address_is_refused(self):
        self.assert_refused("someone.someone@example.test", "an address")

    def test_a_runner_path_is_refused(self):
        self.assert_refused("work dir /runner/_work/x", "a filesystem path")
        self.assert_refused("home dir /Users/alvit/x", "a filesystem path")

    def test_a_long_opaque_run_is_refused(self):
        self.assert_refused("a" * 44, "an opaque key")

    def test_a_credential_assignment_is_refused(self):
        self.assert_refused("api_key=abcdef", "a credential word")

    def test_a_plain_name_is_not_refused(self):
        state.scrub({"note": "Build (arm64) / container [1] - retry"}, "record 7")

    def test_a_refused_record_names_the_field_and_the_record(self):
        # End to end: a job label that could only have come from a leak stops the
        # record, whichever layer refuses it first, and says where.
        with self.assertRaises(state.Refusal) as caught:
            state.validate_run(sample(labels=["ghp_" + "a" * 30]))
        self.assertIn("labels[0]", str(caught.exception))
        self.assertIn("run 17345212345", str(caught.exception))


class LeverTests(unittest.TestCase):
    """A lever is a name and one of three values, or it is not stored."""

    def test_a_lever_round_trips(self):
        record = state.lever_record("victron-venus", "CI_RUNNER_SENGI_BUDGET", "exhausted")
        self.assertEqual(record["value"], "exhausted")

    def test_a_name_that_is_not_a_budget_lever_is_refused(self):
        with self.assertRaises(state.Refusal):
            state.lever_record("victron-venus", "CI_RUNNER_SENGI_LABELS", "x")

    def test_a_value_that_is_not_a_lever_state_is_emptied_not_published(self):
        self.assertEqual(state.lever_record("a", "CI_HOSTED_BUDGET", "something else")["value"], "")


class PartitionTests(unittest.TestCase):
    """A day is a file, and a second pass over it adds to it rather than replacing it."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "2026-12-18.json.gz"

    def test_a_partition_round_trips_and_orders_by_id(self):
        records = [sample(id=2), sample(id=1)]
        state.write_partition(self.path, records)
        loaded = state.load_partition(self.path)
        self.assertEqual(sorted(loaded), ["1", "2"])
        with gzip.open(self.path, "rt", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["day"], "2026-12-18")

    def test_a_missing_partition_is_empty_and_not_an_error(self):
        self.assertEqual(state.load_partition(self.path), {})

    def test_merging_by_id_never_duplicates_a_run(self):
        state.write_partition(self.path, [sample(id=1), sample(id=2)])
        merged = state.load_partition(self.path)
        for record in [sample(id=2), sample(id=3)]:
            merged[str(record["id"])] = record
        state.write_partition(self.path, list(merged.values()))
        self.assertEqual(sorted(state.load_partition(self.path)), ["1", "2", "3"])


class ReadingTests(unittest.TestCase):
    """The facts a record is built from, decided by the shape and not by a guess."""

    def test_a_runner_is_classified_by_the_labels_it_was_placed_on(self):
        self.assertEqual(ingest.runner_class(["ubuntu-24.04"]), "hosted")
        self.assertEqual(ingest.runner_class(["self-hosted", "linux"]), "self-hosted")
        self.assertEqual(ingest.runner_class(["jit-ci-arm64"]), "broker")
        self.assertEqual(ingest.runner_class(["blacksmith-4vcpu-ubuntu-2404"]), "managed")
        self.assertEqual(ingest.runner_class(["magic-pool"]), "unknown")

    def test_a_workflow_is_named_by_its_file_and_never_by_its_title(self):
        self.assertEqual(ingest.workflow_name({"path": ".github/workflows/ci.yml"}), "ci.yml")
        self.assertEqual(ingest.workflow_name({"name": "CI", "path": ""}), "unknown")
        self.assertEqual(ingest.workflow_name({"path": "./not a path.yml"}), "unknown")

    def test_a_run_that_never_started_has_no_duration(self):
        self.assertEqual(ingest._duration_seconds("", ""), 0)
        self.assertEqual(ingest._duration_seconds("2026-12-18T09:00:00Z", "2026-12-18T09:01:30Z"), 90)


if __name__ == "__main__":
    unittest.main()
