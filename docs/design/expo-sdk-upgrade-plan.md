# Plan: Expo SDK 54 → 57 upgrade (proposal; do not execute without approval)

## Facts (npm registry, 2026-10-13)
- Project: `expo@~54.0` (54.0.37 installed), `react-native@0.81.5`, `react@19.1.0`.
- Stable SDKs since: 55 (55.0.31), 56 (56.0.23), **57 (57.0.28, `latest`)**. 58 is `next`, i.e. pre-release.
- SDK 57 `bundledNativeModules.json` pins:
  - `react-native 0.86.3`, `react 19.2.3`, `react-dom 19.2.3`
  - `expo-router ~57.0.26`, `expo-sqlite ~57.0.4`, `expo-crypto ~57.0.4`, `expo-dev-client ~57.0.20`
  - `expo-constants ~57.0.21`, `expo-linking ~57.0.12`
- Store Expo Go targets SDK 57 ([expo.dev/go](https://expo.dev/go)), so phones can't open this SDK 54 project in store Expo Go today.

## Why (and why not yet)
**For:**
- Restores physical-device testing with store Expo Go.
- Clears most build-time audit findings: the newer metro, postcss and jest chains.
- Keeps the project on a supported SDK before M3 native work (location, audio, maps).

**Against / limits:**
- It does **not** fix the one advisory that actually ships (decode-uri-component through query-string 7).
- Three SDK majors, plus React Native 0.81 → 0.86 and React 19.1 → 19.2, mean breaking-change risk in expo-router and expo-sqlite (we use `expo-sqlite/kv-store`).
- Physical-device and native build verification are still blocked by missing credentials and SDK tooling.

## Migration plan (one SDK at a time, each step a separate PR)
For each target SDK (55, then 56, then 57):
1. Branch `chore/expo-sdk-<n>`. Read that SDK's release notes and breaking changes before editing.
2. Run `npx expo install expo@^<n>.0.0 --fix`, then `npx expo install --check` until clean. Resolve React and react-dom pins exactly, as done for SDK 54.
3. Run `npx expo-doctor` (must be 18/18 or the equivalent) and `npm run lint`, `npm run typecheck` and `npm test`.
4. Update jest-expo to the matching major. Review mocks in `jest.setup.js` (expo-crypto, expo-sqlite/kv-store, expo-router).
5. Run `npm run bundle:check` (Android and iOS), then the secret scan, then `npm audit` and record the delta in SECURITY_DEPENDENCIES.md.
6. Rebuild the dev client (EAS `development` profile) once credentials exist.

Only after SDK 57 passes: switch `eas.json` and the README to SDK 57 Expo Go instructions.

## Regression plan (what must still be true after each step)
| Area | Check |
|---|---|
| Routing | Every route in `app/` renders; deep link `tripcompanion://trip/<id>` opens the overview; the SOS header appears on every screen except `/sos` |
| Offline | `offline.test.tsx` and `privacy.test.tsx` pass. **Manual:** airplane mode shows the cached copy read-only; the startup sweep deletes an expired copy |
| kv-store API | `expo-sqlite/kv-store` methods used (`getItem`, `setItem`, `removeItem`) still exist with the same semantics |
| Approval | `PublishPanel` confirmation flow; `Alert.alert` multi-button behaviour on Android and iOS (manual) |
| Accessibility | Roles and labels unchanged (component tests); 48 px targets (manual) |
| HTTPS guard | `apiConfigError` behaviour for preview and production variants (unit test) |
| SOS | `tel:911` handoff with the confirmation dialog. **Manual on a physical device, never place a real call:** cancel at the dialer |
| Bundle | No server secrets; bundle-size delta recorded |

**Exit criteria per step:** all automated checks green, the audit delta recorded, the manual checklist signed off by a human on at least one Android device. iOS is pending credentials.

## Estimated effort
Roughly 0.5–1 day per SDK step for code and tests, plus device verification time. The biggest risk is expo-router 6 → 57 API changes.
