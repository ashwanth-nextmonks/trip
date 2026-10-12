"""Apply the retention policy once. Schedule daily (cron / platform scheduler)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as `python scripts/purge_expired.py`

from app.config import load_settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.models import utcnow  # noqa: E402
from app.retention import purge_expired  # noqa: E402


def main() -> None:
    db = Database(load_settings().database_url)
    with db.sessionmaker() as session:
        print(json.dumps(purge_expired(session, utcnow())))


if __name__ == "__main__":
    main()
