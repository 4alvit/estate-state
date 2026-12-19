#!/usr/bin/env python3
"""Say, from the platform, whose identity is about to read the estate.

The credential change this prints is the whole point of it: the sink used to read four
accounts with a personal access token, so every call arrived as its owner (user
272257197) and spent that user's quota and that user's secondary limit. A GitHub App
installation arrives as the App — `alvit-estate-sink[bot]` — with a quota and a bucket
of its own. Nothing in a log used to say which of the two was reading; this does, and
it refuses the run when the answer is wrong, because "the App is configured" and "the
App is what read" are different facts and only one of them is the fix.

    python3 scripts/identity.py --accounts victron-venus,ha-homelab,open-ott-play,4alvit

The token map is `ESTATE_TOKENS`, exactly as the ingest reads it. No token, and no part
of the App's key, is ever printed — the login and the quota bucket are the facts.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingest  # noqa: E402 - one pass, one credential, one shape

VIEWER = {"query": "query { viewer { login } }"}


def identity(client):
    """The login the API answers as, and the bucket it is spending."""
    viewer = client.request("POST", "/graphql", VIEWER).get("data") or {}
    login = str((viewer.get("viewer") or {}).get("login") or "")
    if not login:
        raise ingest.Failure("POST /graphql: viewer.login is absent, so this pass cannot say "
                             "whose identity reads the estate")
    quota = (client.request("GET", "/rate_limit").get("resources") or {}).get("core") or {}
    return login, quota


def say(accounts):
    """One line per owner, and a line that a reader can grep for. Never a token."""
    clients = ingest.Clients(ingest.tokens_for(accounts), rate=0)
    logins, refused = {}, []
    for account in accounts:
        client = clients.for_owner(account)
        try:
            login, quota = identity(client)
        except ingest.RateLimited as error:
            refused.append("%s: %s" % (account, error))
            continue
        logins[account] = login
        remaining = quota.get("remaining")
        limit = quota.get("limit")
        print("identity %s: %s | GET /rate_limit core %s/%s remaining"
              % (account, login, remaining, limit))
        if not login.endswith("[bot]"):
            print("::error title=Wrong identity::%s read the estate as %r, which is not an App "
                  "installation: this pass was supposed to arrive as a bot user" % (account, login))
    bots = {login for login in logins.values()}
    for account in refused:
        print("::error title=Identity unproven::%s" % account)
    if refused:
        raise ingest.Failure("the identity of %d of %d owners could not be read"
                             % (len(refused), len(accounts)))
    if len(bots) != 1 or not bots.pop().endswith("[bot]"):
        raise ingest.Failure("the tokens do not share one App installation identity: %s"
                             % ", ".join("%s=%s" % item for item in sorted(logins.items())))
    print("::notice title=Identity::the pass reads %d of %d owners as %s, on the App's own "
          "quota" % (len(logins), len(accounts), sorted(set(logins.values()))[0]))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--accounts", default="victron-venus,ha-homelab,open-ott-play,4alvit")
    options = parser.parse_args(argv)
    accounts = [name.strip() for name in options.accounts.split(",") if name.strip()]
    try:
        return say(accounts)
    except ingest.Failure as error:
        print("::error title=Identity::%s" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
