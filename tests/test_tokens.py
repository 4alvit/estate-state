"""One token, or one token per owner — and the pass's budget is the pass's.

A GitHub App installation token is scoped to one owner, so reading four accounts with
an App means four tokens. That must not change how a pass counts its calls: the budget
belongs to the pass, not to whichever account it happens to be reading.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest  # noqa: E402

ACCOUNTS = ["victron-venus", "ha-homelab", "open-ott-play", "4alvit"]


class TokenMap(unittest.TestCase):
    def test_a_map_gives_one_token_per_account(self):
        table = {name: "token-" + name for name in ACCOUNTS}
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)}, clear=True):
            tokens = ingest.tokens_for(ACCOUNTS)
        self.assertEqual(tokens, table)

    def test_a_single_token_covers_every_account(self):
        with mock.patch.dict(os.environ, {"ESTATE_TOKEN": "one"}, clear=True):
            tokens = ingest.tokens_for(ACCOUNTS)
        self.assertEqual(tokens, {name: "one" for name in ACCOUNTS})

    def test_a_map_that_forgets_an_account_names_it(self):
        table = {"victron-venus": "a", "ha-homelab": "b", "open-ott-play": "c"}
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table),
                                          "ESTATE_TOKEN": "fallback"}, clear=True):
            with self.assertRaises(ingest.Failure) as caught:
                ingest.tokens_for(ACCOUNTS)
        self.assertIn("4alvit", str(caught.exception))

    def test_a_map_that_is_not_a_json_object_is_refused(self):
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": "not json"}, clear=True):
            with self.assertRaises(ingest.Failure):
                ingest.tokens_for(ACCOUNTS)

    def test_no_credential_at_all_is_a_failure_not_an_empty_pass(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ingest.Failure):
                ingest.tokens_for(ACCOUNTS)


class OneBudget(unittest.TestCase):
    def test_four_clients_spend_one_counter(self):
        clients = ingest.Clients({"a": "1", "b": "2", "c": "3", "d": "4"}, rate=0)
        for name in ("a", "b", "c", "d"):
            clients.for_account(name).meter[0] += 2
        self.assertEqual(clients.calls, 8)
        self.assertEqual(clients.for_account("c").calls, 8)

    def test_an_account_with_no_token_is_named(self):
        clients = ingest.Clients({"a": "1"}, rate=0)
        with self.assertRaises(ingest.Failure) as caught:
            clients.for_account("b")
        self.assertIn("b", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
