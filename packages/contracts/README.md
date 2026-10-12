# Contracts (generated — do not edit)

Generated from the FastAPI app and Pydantic models by `services/api/scripts/export_contracts.py`
(`cd services/api && PYTHONPATH=. python scripts/export_contracts.py`). CI runs it with `--check`
and fails when these files drift from the code.

- `openapi.json` — HTTP API. Most M1 responses are still free-form objects in OpenAPI; typed
  response models and a generated TypeScript client are a follow-up. Mobile mirrors response
  shapes by hand in `apps/mobile/src/api/types.ts`.
- `edit-ops.schema.json` — the closed edit-operation schema shared by manual edits, the rule
  parser and any AI proposer.
- `live-intel.schema.json` — CR-003 Live Travel Intelligence fact contracts (no integrations yet).
