"""What the scrub refuses, and what it must not.

Measured on 2026-12-18: the opaque-key rule was a single class of
`[A-Za-z0-9+/=_-]{40,}`, which matched `victron-venus/venus-os-integration-patterns` —
43 characters of a repository name this repository is supposed to publish — and refused
a pass that had just spent 34 minutes reading. A name has separators; a credential does
not.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import estate_state as state  # noqa: E402

LEVER = "CI_RUNNER_UBICLOUD_BUDGET"


class NamesAreNotCredentials(unittest.TestCase):
    def test_the_longest_repository_name_is_publishable(self):
        record = state.lever_record("victron-venus/venus-os-integration-patterns",
                                    LEVER, "available")
        self.assertEqual(record["scope"], "victron-venus/venus-os-integration-patterns")

    def test_a_hyphenated_account_is_publishable(self):
        for scope in ("open-ott-play", "ha-homelab", "victron-venus", "4alvit"):
            self.assertEqual(state.lever_record(scope, LEVER, "exhausted")["scope"], scope)


class CredentialsAreRefused(unittest.TestCase):
    def assertRefused(self, value):
        with self.assertRaises(state.Refusal):
            state.scrub({"field": value}, "test")

    def test_a_personal_access_token(self):
        self.assertRefused("ghp_" + "a1B2c3D4e5" * 4)

    def test_a_fine_grained_token(self):
        self.assertRefused("github_pat_11ABCDEFG0_" + "zY9xW8vU7t" * 3)

    def test_a_private_key_body(self):
        self.assertRefused("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ")

    def test_a_json_web_token(self):
        self.assertRefused("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9")


if __name__ == "__main__":
    unittest.main()
