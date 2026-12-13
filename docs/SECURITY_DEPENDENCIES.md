# Dependency security register

Last reviewed: 2026-10-21 (Python 3.11.9, Node 24.14.0 / npm 11.16.0, Windows 11).

## Python (services/api)
`pip-audit -r services/api/requirements.txt` → **No known vulnerabilities found.**

Added 2026-12-13 (WP-ARCH, ADR 0003): `PyJWT==2.15.1` and `cryptography==51.0.1` for local OIDC token verification; `cffi` and `pycparser` arrive as unpinned transitive dependencies of cryptography. No vendor auth or AI SDK was added. pip-audit for these pins runs in the CI `dependency audit` job (not run locally for this change).

Upstream deprecation: `starlette.testclient` warns that `httpx` support is deprecated in favour of `httpx2`. Test-only; filtered in `pyproject.toml`.

## Mobile (apps/mobile, Expo SDK 54 / React Native 0.81.5)
`npm audit` → **54 advisories: 0 critical, 46 high, 8 moderate** (2026-10-21, after the decode-uri-component fix below; 57 on the same day before it, 65 on 2026-10-13). `npm audit --audit-level=critical` exits 0. None of the 8 remaining moderates ships in the app bundle (uuid, xcode, @expo/config-plugins, js-yaml, argparse, sprintf-js, istanbul tooling).

### Method: what actually ships
I exported the Android bundle with source maps (`npx expo export --platform android --source-maps`) and listed every `node_modules` package in the map's `sources` (65 packages bundled). I then cross-referenced the audit (script: `apps/mobile/scripts/audit-bundle-xref.js`, run 2026-10-13). A package counts as **shipped** only if its code is in the bundle. If its advisory comes only from a dependency that isn't bundled, the vulnerable code does not ship.

### Shipped in the app bundle
| Package | Severity | Why flagged | Vulnerable code shipped? | Fix |
|---|---|---|---|---|
| **decode-uri-component** (← query-string 7.1.3 ← expo-router 6) | moderate | GHSA-vcc3-ghjq-m6fr: DoS through super-polynomial decoding of malformed percent-encoded input (affects ≤0.4.2) | **Fixed 2026-10-21.** Now ships `vendor/decode-uri-component` 0.5.0-cjs.1 | See "decode-uri-component remediation" below |
| query-string, expo-router, expo-linking | moderate (was) | Only via decode-uri-component | No longer flagged | — |
| expo, react-native, @expo/cli | high | Flagged via build-time dependencies (node-forge, metro, postcss, jest, @expo/config) | **No.** Those dependencies are not in the bundle | SDK upgrade (see plan) |

### decode-uri-component remediation (2026-10-21)
- **Reproduced:** with 0.2.2, decoding one deep-link query value of `%C2` repeated 100, 200 or 400 times took 0.45 s, 2.0 s and 29.5 s (Node 24, this PC). So a 1.2 KB link stalls the JS thread for about 30 s. The fixed decoder handles 400 repetitions in about 1 ms, with identical output.
- **Why not a plain version override:** upstream's only fixed release, 0.5.0, is ESM-only (`export default`). query-string 7 calls `require('decode-uri-component')` as a function, and under Metro or Jest that `require` returns a module namespace object, so every query parse would throw. There is no fixed 0.2.x, and no stable expo-router release moves to a fixed query-string (npm's suggestion is expo-router 58, a major/pre-release jump).
- **What was done:**
  - `apps/mobile/vendor/decode-uri-component` contains upstream 0.5.0's `index.js` with only the export form changed (`export default` → `module.exports`) and a `'use strict'` header comment added. It keeps upstream's MIT licence.
  - It is wired in with `"decode-uri-component": "file:./vendor/decode-uri-component"` in `dependencies` and `"overrides": {"decode-uri-component": "$decode-uri-component"}`. The `$` reference form is required: a bare `file:` spec inside `overrides` made npm 11 write a broken lockfile path (`node_modules/query-string/vendor/...`).
- **Verified (commands and results in the Workstream A commit message):**
  - `npm ci` from the lockfile resolves query-string's dependency to the vendored copy.
  - The Android Hermes bundle's source map lists `/vendor/decode-uri-component/index.js`. The old recursive `decodeComponents` code is absent.
  - Jest regression tests in `src/__tests__/deeplinks.test.tsx` cover crafted deep links through the real expo-router and decoding through the real query-string.
  - expo-doctor 18/18 and `expo install --check` pass.
- **Residual risk (independent review, 2026-10-21):** upstream 0.5.0 is still super-linear when a query holds many *distinct* malformed runs, because each run becomes a separate global replace. The reviewer measured 0.6 s at 80 KB and 26 s at 320 KB on desktop Node; Hermes on a phone will be slower. Mitigation: `app/+native-intent.tsx` sends any incoming OS link longer than 2,048 characters to the trip list before expo-router parses it. The longest legitimate link is about 100 characters. A 2 KB worst-case query parses in under 250 ms (jest). In-app navigation and links shorter than the cap are unaffected. Not yet reported upstream.
- **CI guard:** the mobile job fails if `npm ls decode-uri-component --all` resolves anything other than `0.5.0-cjs.1`. CI uses Node 22 / npm 10, while the lockfile was written by npm 11. The `$` override form is supported by both, but CI has never run (no remote), so this is unverified on npm 10.
- **Remove when:** expo-router ships a query-string that depends on decode-uri-component ≥ 0.5.0 (or drops it). Then delete the vendored package, the dependency and the override.

### Deep-link route parameters (2026-10-21)
Route ids from `tripcompanion://trip/<tripId>/...` were interpolated into API paths (including `DELETE /v1/trips/{id}`) and offline-cache keys without validation. Exposure was limited, because the server enforces ownership and deletion needs a confirmation tap. Still, a crafted link such as `tripcompanion://trip/..%2Fx` could retarget the app's own requests.

**Fix:** every parameterised route now passes its ids through `routeId()` (`src/lib/routeParams.ts`), which accepts server-issued UUIDs only. Anything else, including uppercase ids, renders "Link not recognised" and sends no request. The server's ownership check remains the security boundary; the client check is defence in depth.

**Not verified:** OS-level intent and universal-link handling on a device or emulator. The jest tests use expo-router's in-memory renderer.

### Build-time, dev and CI only (not shipped)
| Group | Packages | Representative advisories | Fix offered by npm |
|---|---|---|---|
| Metro bundler | metro, metro-config, metro-file-map, metro-transform-worker, @expo/metro, @expo/metro-config | via micromatch → braces (GHSA-vfj7-8cjw-p6xm, stack-exhaustion DoS) | react-native major; metro-transform-worker non-breaking |
| Code signing | node-forge via @expo/code-signing-certificates | GHSA-86w9-cpqp-85rv (RSA PKCS#1 v1.5 signature verification) | non-breaking for @expo/code-signing-certificates |
| CSS tooling | postcss | GHSA-qx2v-qp2m-jg93 (XSS in CSS stringify output) and an arbitrary-file-read advisory | SDK upgrade |
| Image metadata | image-size | GHSA-5p2g-fcmc-qvqq and an ICNS parser DoS | non-breaking |
| Config plugins | @expo/config, @expo/config-plugins, @expo/prebuild-config, xcode → uuid | GHSA-w5hq-g745-h8pq (uuid buffer bounds) | non-breaking for prebuild-config; otherwise SDK upgrade |
| Dev client | expo-dev-client, expo-dev-launcher, expo-manifests | via @expo/config | expo-dev-client 57 (major); dev-launcher non-breaking |
| Test tooling | jest 29 family (~25 packages), jest-expo, @types/jest, js-yaml → argparse → sprintf-js | sprintf-js GHSA-hp3w-g68c-fv3c; micromatch/braces | jest 30 / jest-expo 58 (major) |

npm's suggested "fix" `expo@44.0.6` would be a downgrade by ten majors and is not a real option.

### Recommendations (not applied)
1. **Low risk, now:** run `npm audit fix` without `--force` on a branch. It only applies the non-breaking updates (image-size, @expo/code-signing-certificates, metro-transform-worker, @expo/prebuild-config, expo-dev-launcher, @jest/reporters, jest-resolve-dependencies). Then run `npx expo install --check`, the mobile gate and both bundle exports. Revert anything `expo install --check` flags.
2. **Shipped advisory:** done 2026-10-21 (see above).
3. **SDK upgrade:** see `docs/design/expo-sdk-upgrade-plan.md`. It reduces the build-time findings but **does not** fix the shipped one.

### CI policy
The `dependency-audit` job fails on any critical npm advisory and on any Python vulnerability. High findings are tracked here, not suppressed.
