"""The acceptance test's own machinery: two answers, compared honestly."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare  # noqa: E402
import estate_state as state  # noqa: E402


def record(run_id=1, **overrides):
    base = {"repository": "victron-venus/dbus-pump", "id": run_id, "workflow": "ci.yml",
            "event": "pull_request", "conclusion": "success",
            "created_at": "2026-12-17T09:00:00Z", "started_at": "2026-12-17T09:00:10Z",
            "completed_at": "2026-12-17T09:05:00Z", "duration_seconds": 290, "jobs": 2,
            "private": False, "minutes": {"ubuntu-24.04": 4.8}, "runner_class": "hosted",
            "labels": ["ubuntu-24.04"]}
    base.update(overrides)
    return base


class CompareTests(unittest.TestCase):
    def test_two_answers_that_agree_report_nothing(self):
        sink = {("victron-venus/dbus-pump", 1): record(1)}
        self.assertEqual(compare.compare(sink, dict(sink)), [])

    def test_a_run_the_snapshot_never_read_is_named(self):
        api = {("victron-venus/dbus-pump", 1): record(1), ("victron-venus/dbus-pump", 2): record(2)}
        differences = compare.compare({("victron-venus/dbus-pump", 1): record(1)}, api)
        self.assertEqual(len(differences), 1)
        self.assertIn("missing from the snapshot", differences[0])
        self.assertIn("run 2", differences[0])

    def test_a_run_the_snapshot_invented_is_named(self):
        sink = {("victron-venus/dbus-pump", 9): record(9)}
        differences = compare.compare(sink, {})
        self.assertIn("not in the API", differences[0])

    def test_a_single_changed_figure_is_named_with_both_values(self):
        sink = {("victron-venus/dbus-pump", 1): record(1, duration_seconds=290)}
        api = {("victron-venus/dbus-pump", 1): record(1, duration_seconds=291)}
        differences = compare.compare(sink, api)
        self.assertEqual(len(differences), 1)
        self.assertIn("duration_seconds", differences[0])
        self.assertIn("290", differences[0])
        self.assertIn("291", differences[0])


class SinkSideTests(unittest.TestCase):
    """What the snapshot says about a day, read the way a consumer reads it."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "state").mkdir()
        (self.root / "observations" / "runs").mkdir(parents=True)

    def write(self, records, generated_at="2026-12-18T00:00:00Z"):
        state.write_partition(self.root / "observations" / "runs" / "2026-12-17.json.gz", records)
        (self.root / "state" / "manifest.json").write_text(json.dumps(
            {"schema": 1, "generated_at": generated_at, "coverage": {"complete": True}}))

    def test_the_snapshot_answers_from_its_partition(self):
        self.write([record(1), record(2)])
        answer, facts = compare.from_sink(self.root, "2026-12-17")
        self.assertEqual(len(answer), 2)
        self.assertEqual(facts["runs"], 2)
        self.assertEqual(facts["generated_at"], "2026-12-18T00:00:00Z")

    def test_a_day_the_snapshot_never_read_is_empty_and_says_so(self):
        self.write([])
        (self.root / "observations" / "runs" / "2026-12-17.json.gz").unlink()
        answer, facts = compare.from_sink(self.root, "2026-12-17")
        self.assertEqual(answer, {})
        self.assertIsNone(facts["partition"])


if __name__ == "__main__":
    unittest.main()
