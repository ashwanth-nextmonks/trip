"""Load the curated pilot place catalog (idempotent). Usage: python scripts/seed_places.py"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run without PYTHONPATH

from app.config import load_settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.places.seed import load_fixture  # noqa: E402


def main() -> None:
    db = Database(load_settings().database_url)
    with db.sessionmaker() as session:
        print(json.dumps(load_fixture(session)))


if __name__ == "__main__":
    main()
