# Dependency security register

Last reviewed: 2026-10-13 (Python 3.11.9, Node 24.14.0 / npm 11.16.0, Windows 11).

## Python (services/api)
`pip-audit -r services/api/requirements.txt` → **No known vulnerabilities found.**

Upstream deprecation: `starlette.testclient` warns that `httpx` support is deprecated in favour of `httpx2`. Test-only; filtered in `pyproject.toml`.

## Mobile (apps/mobile, Expo SDK 54 / React Native 0.81.5)
`npm audit` → **65 advisories: 0 critical, 46 high, 19 moderate**. `npm audit --audit-level=critical` exits 0.

### Method: what actually ships
I exported the Android bundle with source maps (`npx expo export --platform android --source-maps`) and listed every `node_modules` package in the map's `sources` (65 packages bundled). I then cross-referenced the audit (script: `apps/mobile/scripts/audit-bundle-xref.js`, run 2026-10-13). A package counts as **shipped** only if its code is in the bundle. If its advisory comes only from a dependency that isn't bundled, the vulnerable code does not ship.

### Shipped in the app bundle
| Package | Severity | Why flagged | Vulnerable code shipped? | Fix |
|---|---|---|---|---|
| **decode-uri-component 0.2.2** (← query-string 7.1.3 ← expo-router 6) | moderate | GHSA-vcc3-ghjq-m6fr: DoS through exponential decoding of malformed percent-encoded input (affects ≤0.4.2) | **Yes** | Not fixed by any stable SDK: expo-router 57.0.26 still requires `query-string ^7.1.3` → `decode-uri-component ^0.2.2`. npm's fix is expo-router 58 (pre-release). Option: an npm `overrides` pin to `decode-uri-component@0.5.0` **after** a compatibility test, since 0.3+ may be ESM-only and query-string 7 uses CommonJS. Exposure: crafted deep links or URLs parsed by the router; impact is an app-local hang, no data exposure |
| query-string, expo-router, expo-linking, expo-constants, expo-asset | moderate | Transitively via decode-uri-component or @expo/config | Only decode-uri-component's code | As above |
| expo, react-native, @expo/cli | high | Flagged via build-time dependencies (node-forge, metro, postcss, jest, @expo/config) | **No.** Those dependencies are not in the bundle | SDK upgrade (see plan) |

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
2. **Shipped advisory:** spike an `overrides` pin for decode-uri-component with a router deep-link regression test. If incompatible, accept and document the risk until expo-router ships a fix.
3. **SDK upgrade:** see `docs/design/expo-sdk-upgrade-plan.md`. It reduces the build-time findings but **does not** fix the shipped one.

### CI policy
The `dependency-audit` job fails on any critical npm advisory and on any Python vulnerability. High findings are tracked here, not suppressed.
