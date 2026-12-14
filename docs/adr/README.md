# Architecture decision records

| ADR | Title | Status |
|---|---|---|
| [0001](0001-m1-foundations.md) | M1 foundations | accepted |
| [0002](0002-canonical-place-registry.md) | Canonical place registry in M1 (CR-005) | accepted |
| [0003](0003-confirmed-deletion-tombstones.md) | Confirmed trip deletion: tombstones and a server instance id | accepted (PR #2) |
| [0004](0004-offline-access-binding.md) | Offline access binding: who may read an offline copy | accepted (PR #2) |
| [0005](0005-pluggable-ai-and-auth-providers.md) | Pluggable AI (LLM) and sign-in providers, with the WP-PROVIDERS-INTEGRATION addendum | accepted; integrated 2026-12-14 |

Numbering: ADR 0005 was written on `wp-arch/providers` as "ADR 0003". It was renumbered when integrated, because
main had already accepted 0003 and 0004. Its decision text is unchanged; the addendum records the integration
decisions. Provider-independent auth requirements: [../AUTH_INTEGRATION.md](../AUTH_INTEGRATION.md).
