# Dependency security register

Last reviewed: 2026-10-12 (Python 3.11.9, Node 24.14.0 / npm 11.16.0, Windows 11).

## Python (services/api)
`pip-audit -r services/api/requirements.txt` → **No known vulnerabilities found.**

Upstream deprecation: `starlette.testclient` warns that `httpx` support is deprecated in favour of `httpx2`. Test-only; filtered in `pyproject.toml`. Revisit when FastAPI's `TestClient` moves.

## Mobile (apps/mobile, Expo SDK 54 / React Native 0.81.5)
`npm audit` (all dependencies) → 65 advisories: **0 critical**, 46 high, 19 moderate (after adding expo-dev-client, expo-sqlite, expo-crypto, jest and eslint tooling). Most are reported under `--omit=dev` too, because Expo's CLI and Metro toolchain ship as runtime dependencies of the `expo` package.

| Area | Packages | Where it runs | Assessment |
|---|---|---|---|
| Bundler/CLI toolchain | metro*, @expo/cli, @expo/metro-config, micromatch, braces, postcss, image-size | Developer machine / CI only | Not shipped in the app binary. DoS/XSS advisories need attacker-controlled build inputs. Accept until SDK upgrade. |
| Code signing | node-forge via @expo/code-signing-certificates | CLI only (EAS update signing) | Not used in M1 (no expo-updates signing). Accept until SDK upgrade. |
| Test tooling | jest-*, babel-jest, istanbul, js-yaml, sprintf-js | Dev/CI only | Not shipped. |
| Config plugins | xcode, uuid via @expo/config-plugins | Prebuild only | Not shipped. |
| Router runtime | query-string → decode-uri-component (moderate DoS) | **In the app bundle** (expo-router URL parsing) | Only reachable via a crafted deep link. Low impact (app-local hang). Tracked; fixed by the expo-router major in a newer SDK. |

**Fix path.** npm's only offered fixes are semver-major (newer Expo SDK, React Native and expo-router). Upgrading the SDK is a dependency decision that needs product-owner approval (docs/CLAUDE_CODE_NEXT_STEPS.md, step 4). Recommendation: schedule an SDK upgrade spike after M1 sign-off and re-run the audit. `npm audit fix --force` is **not** used, because it would install incompatible majors.

**CI policy.** The `dependency-audit` job fails on any critical advisory and on any Python vulnerability. High findings are tracked here, not suppressed. Re-review this register whenever the audit counts change.
