"""The identity line: who the platform says the pass is reading as.

The credential change this repository exists for is not a permission, it is an
identity: every read used to arrive as a person and spend that person's quota, and now
it arrives as the App. That is only true if the run says so and refuses when the answer
is wrong, so the answer is asked of the API rather than of the configuration.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import identity  # noqa: E402
import ingest  # noqa: E402

BOT = "alvit-estate-sink[bot]"
ACCOUNTS = ["victron-venus", "ha-homelab"]


class FakeClient:
    def __init__(self, login=BOT, remaining=4997, limit=5000):
        self.login = login
        self.quota = {"remaining": remaining, "limit": limit}

    def request(self, method, path, payload=None):
        if path == "/graphql":
            return {"data": {"viewer": {"login": self.login}}}
        if path == "/rate_limit":
            # A bot's own bucket, never the caller's: the answer this test stands on.
            return {"resources": {"core": self.quota}}
        raise AssertionError("unexpected path %s" % path)


def environment(tokens=None):
    table = tokens if tokens is not None else {name: "ghs_" + name for name in ACCOUNTS}
    return mock.patch.dict(os.environ, {"ESTATE_TOKENS": json.dumps(table)}, clear=True)


def run(client):
    with environment(), mock.patch.object(ingest, "Client", lambda *a, **k: client):
        return identity.main(["--accounts", ",".join(ACCOUNTS)])


class Identity(unittest.TestCase):
    def test_an_installation_is_reported_with_its_own_bucket(self):
        client = FakeClient()
        self.assertEqual(identity.identity(client)[0], BOT)
        self.assertEqual(identity.identity(client)[1], {"remaining": 4997, "limit": 5000})

    def test_a_bot_identity_passes(self):
        self.assertEqual(run(FakeClient()), 0)

    def test_a_personal_identity_is_refused(self):
        """`alvit` here is the exact failure the change removes: user 272257197."""
        self.assertEqual(run(FakeClient(login="4alvit")), 1)

    def test_an_unknown_identity_is_refused(self):
        self.assertEqual(run(FakeClient(login="")), 1)

    def test_two_different_bots_are_refused(self):
        """Four owners must be one App: two slugs mean the map mixes installations."""
        clients = {"victron-venus": FakeClient(BOT), "ha-homelab": FakeClient("other-app[bot]")}
        with environment(), mock.patch.object(ingest, "Client",
                                              lambda token, owner="", **k: clients[owner]):
            self.assertEqual(identity.main(["--accounts", ",".join(ACCOUNTS)]), 1)

    def test_a_token_that_is_not_a_map_fails_before_anything_is_asked(self):
        with environment(tokens={}), mock.patch.object(ingest, "Client", FakeClient):
            self.assertEqual(identity.main(["--accounts", ",".join(ACCOUNTS)]), 1)

    def test_the_line_names_the_account_and_the_identity(self):
        captured = []

        def keep(text="", **kwargs):
            captured.append(str(text))

        with environment(), mock.patch.object(ingest, "Client", lambda *a, **k: FakeClient()), \
                mock.patch("builtins.print", keep):
            identity.main(["--accounts", ",".join(ACCOUNTS)])
        line = next(text for text in captured if text.startswith("identity victron-venus:"))
        self.assertIn(BOT, line)
        self.assertIn("4997/5000", line)
        self.assertNotIn("ghs_", "".join(captured))


if __name__ == "__main__":
    unittest.main()
