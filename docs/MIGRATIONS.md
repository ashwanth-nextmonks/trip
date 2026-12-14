# Database migrations (Alembic, `services/api/alembic/versions`)

## Revision graph (one head)
```
<base> -> 0001 m1 initial schema
       -> 0002 idempotency records scoped to trip
       -> 0003 CR-005 canonical place registry
       -> 0004 CR-005 curation slice 1
       -> 0005 place search prefilter
       -> 0006 trip tombstones and server instance id   (WP-OFFLINE, PR #2, ADR 0003)
       -> 0007 ai usage ledger and provider-bound consent (WP-ARCH, ADR 0005)   <- head
```

**Renumbering (WP-PROVIDERS-INTEGRATION, 2026-12-14).** `0007` was written on `wp-arch/providers` as
`0006_ai_usage_and_provider_consent` with `down_revision = '0005'`. PR #2 had already shipped
`0006_trip_tombstones_and_server_instance`, so the provider migration became `0007` with `down_revision = '0006'`. Its
operations are unchanged. It had not been applied to any persistent database: the owner's `trip_dev.db` was at the
tombstone `0006`, with no `ai_usage` table and no `ai_consents.provider_id`. Two cases need checking:
- **A database that did apply the old provider `0006`.** None is known. Alembic would read its version `0006` as the
  tombstone migration, and `0007` would then fail on the existing `ai_usage` table. Such a database must be rebuilt
  from scratch; do not edit `alembic_version` by hand.
- **The owner's development database (`0006`).** Run `alembic upgrade head` once. It only adds the `ai_usage` table
  and two nullable consent columns; existing consents keep a NULL provider, so users consent again.

## What each path preserves (tests/test_migration_acceptance.py, SQLite and PostgreSQL)
| Path | From -> to | Preserved |
|---|---|---|
| A | base -> head | Creates every table, one `server_instance` row |
| B | 0005 (before PR #2) -> head | Users, trips, raw imports, versions, protected bookings and consents unchanged. A server instance id is created. Old consents count for no provider |
| C | 0006 (PR #2) -> 0007 | Everything in B, plus tombstones and the server instance id |
| D | 0007 -> 0006 -> 0007 | Everything in C. The downgrade drops only `ai_usage` and the two consent columns, so usage rows and consent provider bindings are lost and consent must be given again |
| E | head -> base | Scratch databases only (destroys all data) |

Never run a downgrade against the owner's development database or any shared database. CI runs
`alembic upgrade head && alembic check && alembic downgrade base` on SQLite and on PostgreSQL/PostGIS.
