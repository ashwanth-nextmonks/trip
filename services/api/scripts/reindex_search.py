"""Rebuild the place search prefilter (`place_name_grams`) from places and aliases. Run after any change to
`normalize_name` or the trigram function; `--check` exits 1 if the stored index is stale (CI/ops consistency check).

    python scripts/reindex_search.py [--check]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run as `python scripts/reindex_search.py`

from sqlalchemy import select  # noqa: E402

from app.config import load_settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.places.models import PlaceNameGram  # noqa: E402
from app.places.search_index import reindex_all  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    db = Database(load_settings().database_url)
    with db.sessionmaker() as s:
        before = {(r[0], r[1]) for r in s.execute(select(PlaceNameGram.place_id, PlaceNameGram.gram))}
        places = reindex_all(s)
        after = {(r[0], r[1]) for r in s.execute(select(PlaceNameGram.place_id, PlaceNameGram.gram))}
        stale = before != after
        if "--check" in argv:
            s.rollback()
            print(json.dumps({"places": places, "stale": stale}))
            return 1 if stale else 0
        s.commit()
        print(json.dumps({"places": places, "rows": len(after), "changed": stale}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
