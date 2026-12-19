"""One installation token per owner — and the pass's budget is still the pass's.

A GitHub App installation token is scoped to one owner, so reading four accounts with
an App means four tokens, and reading a repository with the wrong one is the defect
this replaces a personal token to avoid. So the map is required (there is no fallback
to a personal token: that is what was wrong), a missing owner is named, and a client
refuses any path that names another account's repository.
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
    def test_a_map_gives_one_token_per_owner(self):
        table = {name: "token-" + name for name in ACCOUNTS}
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)}, clear=True):
            tokens = ingest.tokens_for(ACCOUNTS)
        self.assertEqual(tokens, table)

    def test_a_map_that_forgets_an_account_names_it(self):
        table = {"victron-venus": "a", "ha-homelab": "b", "open-ott-play": "c"}
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)}, clear=True):
            with self.assertRaises(ingest.Failure) as caught:
                ingest.tokens_for(ACCOUNTS)
        self.assertIn("4alvit", str(caught.exception))

    def test_a_map_that_is_not_a_json_object_is_refused(self):
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": "not json"}, clear=True):
            with self.assertRaises(ingest.Failure):
                ingest.tokens_for(ACCOUNTS)

    def test_an_empty_entry_is_not_a_token(self):
        table = {"victron-venus": "a", "ha-homelab": " ", "open-ott-play": "c", "4alvit": "d"}
        with mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)}, clear=True):
            with self.assertRaises(ingest.Failure) as caught:
                ingest.tokens_for(ACCOUNTS)
        self.assertIn("ha-homelab", str(caught.exception))


class NoFallback(unittest.TestCase):
    """The one rule this file exists for: a pass never reads with a personal token."""

    def test_a_personal_token_in_the_environment_is_not_a_credential(self):
        with mock.patch.dict(os.environ, {"ESTATE_TOKEN": "ghp_aPersonalToken",
                                          "GH_TOKEN": "ghp_aPersonalToken",
                                          "GITHUB_TOKEN": "ghp_aPersonalToken"}, clear=True):
            with self.assertRaises(ingest.Failure) as caught:
                ingest.tokens_for(ACCOUNTS)
        self.assertIn("ESTATE_TOKENS", str(caught.exception))

    def test_no_credential_at_all_is_a_failure_not_an_empty_pass(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ingest.Failure):
                ingest.tokens_for(ACCOUNTS)


class OneBudget(unittest.TestCase):
    def test_four_clients_spend_one_counter(self):
        clients = ingest.Clients({"a": "1", "b": "2", "c": "3", "d": "4"}, rate=0)
        for name in ("a", "b", "c", "d"):
            clients.for_owner(name).meter[0] += 2
        self.assertEqual(clients.calls, 8)
        self.assertEqual(clients.for_owner("c").calls, 8)

    def test_an_owner_with_no_token_is_named(self):
        clients = ingest.Clients({"a": "1"}, rate=0)
        with self.assertRaises(ingest.Failure) as caught:
            clients.for_owner("b")
        self.assertIn("b", str(caught.exception))


class Ownership(unittest.TestCase):
    """A repository is read with the token minted for its own account, enforced."""

    def test_a_client_refuses_another_accounts_repository(self):
        client = ingest.Client("t", owner="victron-venus", rate=0)
        with self.assertRaises(ingest.Failure) as caught:
            client.request("GET", "/repos/ha-homelab/scripts/actions/runs")
        self.assertIn("ha-homelab", str(caught.exception))
        self.assertIn("victron-venus", str(caught.exception))

    def test_the_owner_is_matched_case_insensitively(self):
        client = ingest.Client("t", owner="Victron-Venus", rate=0)
        self.assertEqual(client._owns("/repos/victron-venus/dbus-pump/actions/runs"), None)

    def test_a_path_that_names_no_repository_is_allowed(self):
        client = ingest.Client("t", owner="victron-venus", rate=0)
        self.assertEqual(client._owns("/orgs/ha-homelab/repos"), None)

    def test_a_repositorys_owner_is_its_first_segment(self):
        self.assertEqual(ingest.owner_of("victron-venus/dbus-pump"), "victron-venus")


if __name__ == "__main__":
    unittest.main()
