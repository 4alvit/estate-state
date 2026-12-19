"""A partial may never pass for a whole.

The ruling: the manifest names, in typed terms, exactly what was read — scope, the
accounts and repositories covered, the denominator it should be measured against,
what was listed and not reached, and the window. `complete` is derived from those
facts, so a snapshot that could not state its coverage is not published at all.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import estate_state as state  # noqa: E402

WINDOW = {"since": "2026-12-19T00:00:00Z", "until": "2026-12-19T01:00:00Z"}


def coverage(**overrides):
    document = dict(kind="estate", accounts=["open-ott-play"],
                    repositories=["open-ott-play/ottplay-swop"], repositories_in_scope=1,
                    unread=[], window=WINDOW, partitions=1, runs_read=56, runs_skipped=0,
                    api_calls=61, stopped=None)
    document.update(overrides)
    return state.coverage_document(**document)


class ScopedPasses(unittest.TestCase):
    def test_a_two_repository_pass_is_scoped_and_never_complete(self):
        document = coverage(kind="scoped", accounts=["open-ott-play", "victron-venus"],
                            repositories=["open-ott-play/ottplay-swop",
                                          "victron-venus/inverter-gateway"],
                            repositories_in_scope=103,
                            unread=["victron-venus/dbus-pump"])
        self.assertFalse(document["complete"])
        self.assertEqual(document["repositories_in_scope"], 103)
        self.assertEqual(document["unread"], ["victron-venus/dbus-pump"])

    def test_a_scoped_pass_cannot_even_be_built_as_complete(self):
        document = coverage(kind="scoped", repositories_in_scope=103)
        self.assertFalse(document["complete"])
        document["complete"] = True
        with self.assertRaises(state.Refusal):
            state.verify_coverage(document)


class EstatePasses(unittest.TestCase):
    def test_a_complete_estate_pass_says_so(self):
        self.assertTrue(coverage()["complete"])

    def test_an_estate_pass_with_a_refused_section_is_not_complete(self):
        """Measured on 2026-12-19: the three organisation lever reads answered 403
        while every repository was reached. The runs are whole and the levers are not,
        and one field has to say which of the two this snapshot is."""
        document = coverage(unreadable=3)
        self.assertFalse(document["complete"])
        self.assertEqual(document["unreadable"], 3)
        document["complete"] = True
        with self.assertRaises(state.Refusal):
            state.verify_coverage(document)

    def test_an_estate_pass_that_left_something_unread_is_not_complete(self):
        document = coverage(kind="estate", repositories_in_scope=103,
                            unread=["ha-homelab/scripts"], stopped="rate limit")
        self.assertFalse(document["complete"])
        self.assertEqual(document["stopped"], "rate limit")

    def test_an_asserted_completeness_that_contradicts_the_unread_list_is_refused(self):
        document = coverage()
        document["unread"] = ["ha-homelab/scripts"]
        document["complete"] = True
        with self.assertRaises(state.Refusal):
            state.verify_coverage(document)


class TypedFacts(unittest.TestCase):
    def test_the_denominator_cannot_be_smaller_than_what_was_read(self):
        with self.assertRaises(state.Refusal):
            coverage(repositories_in_scope=1,
                     repositories=["open-ott-play/a", "open-ott-play/b"])

    def test_a_repository_cannot_be_both_read_and_unread(self):
        with self.assertRaises(state.Refusal):
            coverage(unread=["open-ott-play/ottplay-swop"])

    def test_a_window_must_be_instants(self):
        with self.assertRaises(state.Refusal):
            coverage(window={"since": "yesterday", "until": "2026-12-19T01:00:00Z"})

    def test_a_manifest_without_coverage_is_refused(self):
        manifest = {"schema": state.SCHEMA, "generated_at": "2026-12-19T01:00:00Z",
                    "freshness": {"max_age_minutes": state.MAX_AGE_MINUTES,
                                  "refuse_stale": True}, "partitions": []}
        with self.assertRaises(state.Refusal):
            state.verify_manifest(manifest)

    def test_a_name_that_is_not_a_repository_is_refused(self):
        with self.assertRaises(state.Refusal):
            coverage(repositories=["ottplay-swop"])


if __name__ == "__main__":
    unittest.main()
