# Dependency security register

Last reviewed: 2026-12-13, mobile section only (WP-02; Node 24.14.0 / npm 11.16.0, Windows 11). Python section last reviewed locally 2026-10-21; `pip-audit` also passed in CI run 49120970260 on `main` (2026-12-13).

## Python (services/api)
`pip-audit -r services/api/requirements.txt` → **No known vulnerabilities found.**

Added 2026-12-13 (WP-ARCH, ADR 0005): `PyJWT==2.15.1` and `cryptography==51.0.1` for local OIDC token verification; `cffi` and `pycparser` arrive as unpinned transitive dependencies of cryptography. No vendor auth or AI SDK was added. pip-audit for these pins runs in the CI `dependency audit` job (not run locally for this change).

Upstream deprecation: `starlette.testclient` warns that `httpx` support is deprecated in favour of `httpx2`. Test-only; filtered in `pyproject.toml`.

## Mobile (apps/mobile, Expo SDK 54 / React Native 0.81.5)
`npm audit` → **52 advisories: 0 critical, 6 high, 46 moderate** (2026-12-13, after the cross-spawn fix below). `npm audit --audit-level=critical` exits 0, both in `apps/mobile` and after a clean `npm ci --ignore-scripts` from the committed lockfile.

History: 53 (1 critical, 6 high, 46 moderate) on 2026-12-13 before WP-02, identical in CI run 49120970260 on `main`; 54 (0 critical, 46 high, 8 moderate) on 2026-10-21; 65 on 2026-10-13. The high/moderate split moved between October and December because npm's advisory data changed. The October rows below are kept as history; the current list is under "Remaining findings (2026-12-13)".

### cross-spawn remediation (WP-02, 2026-12-13)
- **Advisories (critical):** cross-spawn 7.0.6 is affected by GHSA-ghv9-86vm-4v8m (≥7.0.0 <7.1.0), GHSA-m6qr-m48x-3xhh (≥7.0.4 <7.1.0) and GHSA-w3gc-668g-rf8f (≥7.0.0 <7.1.1). All three are Windows command/argument injection when spawning processes.
- **Where it came from:** one deduped copy, used by eslint 9.39.5, `@expo/spawn-async` 1.8.0 (via `expo` → `@expo/cli`) and `execa` 5.1.1 (via jest → `jest-changed-files`). Tooling only: it is not in the Android or iOS bundle.
- **Fix:** `npm update cross-spawn` moved the lockfile entry to **7.1.2**. That version is in range for every parent (they all ask for `^7.0.x`), is CommonJS, and has the same dependencies. `package.json` is unchanged and no override was added; the lockfile diff is 3 lines. 8.0.0 was rejected because it is ESM-only and needs Node ≥22.13. `npx expo install --check` already reported "Dependencies are up to date", so the Expo-supported-version path offered nothing.
- **No override, deliberately:** a pin would block eslint and @expo/cli from moving to cross-spawn 8 later. If a future lockfile regeneration brings back a 7.0.x copy, the CI critical gate fails.
- **Verified:**
  - `npm ls cross-spawn --all` shows 7.1.2 only.
  - `npm ls decode-uri-component --all --parseable --long` shows only `0.5.0-cjs.1`.
  - `npx expo-doctor` passes 18/18.
  - `npm run bundle:check` builds both bundles.
  - The mobile jest suite passes.
- **Not verified:** the lockfile was written by npm 11. CI runs Node 22 with its bundled npm 10, and this branch has not run in CI yet. The mobile job's `npm ci` with the existing override already passed on npm 10 (runs 49110705597 and 49120970260).

### Remaining findings (2026-12-13)
Checked against both shipped bundles: `npx expo export --platform android --platform ios --source-maps`, then `scripts/audit-bundle-xref.js` for each platform (67 bundled packages). **No remaining advisory's vulnerable code is in either bundle.** Four bundled packages (expo, expo-router, react-native, @expo/cli) are flagged only through build-time or test dependencies, not through advisories of their own.

| Severity | Package (version) | Reached via | Ships? | npm fix | Why left |
|---|---|---|---|---|---|
| high | image-size 1.2.1 | expo → @expo/metro → metro | no (bundler) | non-breaking | WP-02 is critical-only. Candidate for the plain `npm audit fix` pass (Recommendation 1) |
| high | node-forge 1.4.0 | expo → @expo/cli (+ @expo/code-signing-certificates) | no (CLI) | non-breaking | as above |
| high | tar 7.5.22 | expo → @expo/cli | no (CLI) | non-breaking | as above |
| high | undici 6.29.0 | expo → @expo/cli | no (CLI) | non-breaking | as above |
| high | ws 6.2.6 / 7.5.13 / 8.22.0 | @expo/cli, @react-native/dev-middleware, metro, jsdom (jest-expo) | no (dev server, tests) | non-breaking | as above |
| high | postcss 8.4.49 | expo → @expo/metro-config | no (bundler) | only via an Expo major (npm suggests expo 52, a downgrade) | needs the SDK upgrade |
| moderate ×46 | jest 29 family incl. jest-expo, babel-jest, istanbul/test-exclude (19); @react-native/* tooling (5); @typescript-eslint/* (5); glob, minimatch, rimraf, chromium-edge-launcher (4); fast-uri, terser, uuid, xcode (4); @expo/config-plugins, @expo/fingerprint, @expo/metro-config (3); babel-preset-expo; @testing-library/react-native; and expo / expo-router / react-native / @expo/cli (4, flagged only via the others) | build, test and lint tooling | no | mostly majors (jest/RN/Expo SDK); non-breaking for @typescript-eslint/*, fast-uri, terser, uuid, xcode, @expo/config-plugins, jest-resolve-dependencies | dev-only; majors need the SDK upgrade |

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
- **CI guard:** the mobile job fails if `npm ls decode-uri-component --all` resolves anything other than `0.5.0-cjs.1`. CI uses Node 22 / npm 10, while the lockfile was written by npm 11. The `$` override form works on both: the CI mobile job, including this guard, passed in runs 49110705597 (PR #1) and 49120970260 (`main`, 2026-12-13).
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
1. **Low risk, now:** run `npm audit fix` without `--force` on a branch. It only applies the non-breaking updates. The list was written 2026-10-21; as of 2026-12-13 npm offers non-breaking fixes for image-size, node-forge, tar, undici, ws, fast-uri, terser, uuid/xcode, @typescript-eslint/* and jest-resolve-dependencies. WP-02 applied only cross-spawn and left the rest for this pass. Then run `npx expo install --check`, the mobile gate and both bundle exports. Revert anything `expo install --check` flags.
2. **Shipped advisory:** done 2026-10-21 (see above).
3. **SDK upgrade:** see `docs/design/expo-sdk-upgrade-plan.md`. It reduces the build-time findings but **does not** fix the shipped one.

### CI policy
The `dependency-audit` job fails on any critical npm advisory and on any Python vulnerability. High findings are tracked here, not suppressed.
