"""Write packages/contracts/{openapi,edit-ops,live-intel}.json. `--check` fails if they are stale (CI)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run without PYTHONPATH

from app.engine.ops import EditOpList  # noqa: E402
from app.live_intel.contracts import LIVE_INTEL_MODELS  # noqa: E402
from app.main import create_app  # noqa: E402

OUT = Path(__file__).resolve().parents[3] / "packages" / "contracts"


def render() -> dict[str, str]:
    docs = {
        "openapi.json": create_app().openapi(),
        "edit-ops.schema.json": EditOpList.json_schema(),
        "live-intel.schema.json": {name: m.model_json_schema() for name, m in LIVE_INTEL_MODELS.items()},
    }
    return {name: json.dumps(doc, indent=2, sort_keys=True) + "\n" for name, doc in docs.items()}


def main() -> int:
    stale = []
    for name, text in render().items():
        path = OUT / name
        if "--check" in sys.argv:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
    if stale:
        print(f"Contracts out of date: {stale}. Run: python scripts/export_contracts.py", file=sys.stderr)
        return 1
    print("contracts " + ("up to date" if "--check" in sys.argv else f"written to {OUT}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
