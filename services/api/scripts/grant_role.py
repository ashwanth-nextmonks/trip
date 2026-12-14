"""Grant or revoke a curation role. Operator-only: there is deliberately no HTTP endpoint for this.

python scripts/grant_role.py grant  --user alice --role curator        --by ops-ticket-123
python scripts/grant_role.py revoke --user alice --role curation_admin --by ops-ticket-124
python scripts/grant_role.py grant  --oidc-issuer https://issuer.example --oidc-sub 248289761001 --role curator --by t-1
python scripts/grant_role.py list

--oidc-issuer/--oidc-sub compute the namespaced id a signed-in (AUTH_MODE=oidc) user gets; the raw sub is not stored.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as `python scripts/grant_role.py`

from sqlalchemy import select  # noqa: E402

from app.auth import oidc_user_id  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.models import ROLES, User, UserRole, utcnow  # noqa: E402
from app.places.curation import audit  # noqa: E402

USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")  # same format the API accepts for identities


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("grant", "revoke", "list"))
    ap.add_argument("--user")
    ap.add_argument("--oidc-issuer", help="with --oidc-sub: target the user signed in with this issuer and subject")
    ap.add_argument("--oidc-sub", help="the token's sub claim (used only to compute the id)")
    ap.add_argument("--role", choices=ROLES)
    ap.add_argument("--by", help="who authorised this (operator name or ticket)")
    args = ap.parse_args(argv)
    if bool(args.oidc_issuer) != bool(args.oidc_sub):
        ap.error("--oidc-issuer and --oidc-sub go together")
    if args.oidc_issuer:
        if args.user:
            ap.error("use either --user or --oidc-issuer/--oidc-sub, not both")
        args.user = oidc_user_id(args.oidc_issuer, args.oidc_sub)
    db = Database(load_settings().database_url)
    with db.sessionmaker() as s:
        if args.action == "list":
            rows = s.scalars(select(UserRole).order_by(UserRole.user_id, UserRole.role))
            print(json.dumps([{"user": r.user_id, "role": r.role, "granted_by": r.granted_by} for r in rows]))
            return 0
        if not (args.user and args.role and args.by):
            ap.error("grant/revoke need --user, --role and --by")
        now = utcnow()
        if not USER_ID.fullmatch(args.user):
            ap.error("--user must match the identity format (1-64 of A-Z a-z 0-9 _ -)")
        row = s.get(UserRole, (args.user, args.role))
        changed = (args.action == "grant") == (row is None)
        if not changed:
            print(json.dumps({"user": args.user, "role": args.role, "action": args.action, "changed": False}))
            return 0
        if args.action == "grant":
            if s.get(User, args.user) is None:
                s.add(User(id=args.user))
                s.flush()
            s.add(UserRole(user_id=args.user, role=args.role, granted_by=args.by, granted_at=now))
        else:
            s.delete(row)
        audit(
            s,
            f"operator:{args.by}"[:64],
            {"grant": "role.granted", "revoke": "role.revoked"}[args.action],
            "user",
            args.user,
            now,
            role=args.role,
        )
        s.commit()
        print(json.dumps({"user": args.user, "role": args.role, "action": args.action, "changed": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
