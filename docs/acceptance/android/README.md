# Android emulator acceptance (2026-10-22)

> **Correction (2026-10-23).** The 9/9 offline results below are accurate for the steps they ran, but they did **not** amount to offline acceptance:
> - The runs used a development build, with JavaScript served by Metro through `adb reverse`, so no run ever had Metro stopped.
> - They never opened an offline screen twice at once.
> - They never opened one with no copy saved.
>
> The user's journey, with the backend and Metro stopped, failed with "cannot start a transaction within a transaction". See [INCIDENT_2026-10-22_offline_transaction.md](INCIDENT_2026-10-22_offline_transaction.md) for:
> - the root cause and fix;
> - the testing audit;
> - the acceptance re-run on the installed release-variant app.

## Environment
- **Host:** Windows 11. JDK: Microsoft OpenJDK 17.0.20. Android SDK 36, Build-Tools 36.0.0, NDK 27.1.12297006, Gradle 8.14.3.
- **App:** the Expo SDK 54 development build (`app-debug.apk`, all four ABIs, `allowBackup=false`).
- **Emulators:** `Pixel_9`, `Pixel_9_admin`, `Pixel_9_dev`, all Android 17 (x86_64, 16 KB pages).
- **Topology (all on loopback):**
  - The real API on `127.0.0.1:8002` (development auth), with the test fault proxy in front of it on `127.0.0.1:8000`. The app reaches it as `10.0.2.2:8000`.
  - Metro on `localhost:8081` via `adb reverse`, which keeps working in airplane mode, as JavaScript would be local in a release build.
- **Data:** no mocks. A published copy of the pilot trip, set up through the real API, with Hoover Dam linked to the catalog and synthetic private reservations.

## Results on the final code (all three emulators)
| Suite | Pixel_9 | Pixel_9_admin | Pixel_9_dev |
|---|---|---|---|
| Phase 0: existing features (`e2e/smoke_phase0.py`) | 8/8 | 8/8 | 8/8 |
| Phase 3: offline package (`e2e/offline_phase3.py`) | 9/9 | 9/9 | 9/9 |

App logcat in every run: 0 JavaScript errors, 0 crashes. Per-run results, step logs and logcat excerpts are in `runs/`.

**Phase 0 checks:**
- the trip list loads from the API; import;
- all 7 itinerary days, with travel time "Unknown";
- version history;
- a draft change request: preview, apply, inline diff, and the approval gate blocked by real issues (nothing published);
- search: the misspelling "Hover Dam", and the ambiguous hotel "Rodeway Inn" with its disambiguation banner;
- `/assist` (through the API; it has no mobile UI);
- SOS opens the dialer with 911 pre-filled, Call is never pressed, and telecom shows 0 call records;
- a crafted deep link is refused.

Screenshots: `phase0/`.

**Phase 3 checks** (screenshots in `phase3/`, from Pixel_9):
1. **Download online.** Then the app's SQLite files are read from the device: no plaintext hotel name, place name, masked confirmation or trip title (`01`).
2. **Airplane mode, force-close and reopen.** The trip list shows "Saved on this device" (`02`).
3. **All 7 days, saved places and bookings readable offline.** Banners read "No live conditions" and "last confirmed …" (`03`, `04`).
4. **SOS offline.** The screen says the app does not contact 911 automatically (`05`).
5. **Back online, refresh.** First "already up to date". After a server change, a new copy is saved and integrity-checked. The real database then holds exactly **one** package with 3 parts, so the old copy left nothing behind (`06`, `07`).
6. **Interrupted download.** The proxy drops the connection on the `places` part. The old copy keeps working and partial data is never shown. The retry resumes, reusing the verified part (`08`, `09`).
7. **Insufficient storage.** The disk is filled as the app's own UID while the app runs. The download is refused with "Not enough free space" and the existing copy is kept (`10`).
8. **Remove offline copy.** Gone from the list; the trip title is no longer in the database (`11`).
9. **Delete all my data.** Server and device copies are removed and the keys destroyed; no plaintext remains (`12`).

## Defects found by emulator testing and fixed
- **Android overstates free space.** It reported 182 MB available while about 30 MB was writable, and the margin varies by AVD. Fixes: write-time "disk full" errors are mapped to the storage message, the reserve was raised, and the test now fills the disk as the app's UID.
- **Real-SQLite activation left old parts behind.** expo-sqlite runs exclusive transactions on a second connection, where `foreign_keys` and `secure_delete` were not set. The memory-store unit tests could not see this; an independent reviewer found it. Fix: parts are deleted explicitly inside the transaction, with `secure_delete` enabled on that connection. It is now verified on the device by reading the database.

## Not shown by these tests
- A physical phone: touch, TalkBack, battery, real Keystore hardware, carrier dialer behaviour.
- iOS.
- Offline restarts without Metro, which need a release build (see `docs/PHONE_PILOT.md`).
- Offline maps and audio: not implemented (blocked).
