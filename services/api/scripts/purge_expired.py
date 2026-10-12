"""Apply the retention policy once. Schedule daily (cron / platform scheduler)."""

from __future__ import annotations

import json

from app.config import load_settings
from app.db import Database
from app.models import utcnow
from app.retention import purge_expired


def main() -> None:
    db = Database(load_settings().database_url)
    with db.sessionmaker() as session:
        print(json.dumps(purge_expired(session, utcnow())))


if __name__ == "__main__":
    main()
