# Pilot place catalog review (2026-10-13)

Generated from `fixtures/places/pilot_catalog.v1.json`, loaded by `app/places/seed.py` and queried with the production matching code. Nothing in this review adds, changes or resolves catalog data.

## Inventory
| | Count |
|---|---|
| Places | 28: 15 active and verified, 11 active but unverified, 2 unverified candidates (Rodeway Inn, North Las Vegas Airport) |
| Relationships | 27: **16 verified** (verbatim evidence, 30-day expiry), 11 unverified |
| Facts | 8: 6 with known values, 2 explicit unknowns (`local_clock` at Lower Antelope Canyon, `located_in_state` at Hoover Dam) |
| Sources | 11 pages from 4 providers, fetched 2026-10-12. No page snapshots or content hashes stored |
| Coordinates, opening hours, prices, operational status | none, by design |

## Freshness (known-value facts)
| Date | Fresh | Stale, served as **unknown** |
|---|---|---|
| 2026-10-13 (today) | all 6 | — |
| 2026-10-21 → 10-27 (trip) | artist (unverified), etymology (confidence 0.5) | guided_access_required, trail_maintenance, difficulty, seasonal_closure_policy (all 7-day access/safety facts) |
| 2026-11-12 | — | all |

**Consequence:** unless they're re-checked between 10-19 and 10-21, every access and safety fact will be unknown during the trip. That's the intended behaviour. Re-checking means re-fetching the pages and storing a new fact version; no API exists for that yet (see the next ticket).

## Trip stops against the catalog (suggestions only; nothing is linked)
| Day | Stop as typed | Outcome | Top suggestion | Note |
|---|---|---|---|---|
| 1 | Harry Reid International Airport | exact | Harry Reid International Airport | |
| 1 | Las Vegas Strip | weak | Las Vegas (city) | **Not in catalog**; a city is not the Strip. Leave unresolved |
| 2 | Seven Magic Mountains / Hoover Dam / Valley of Fire State Park / St. George | exact | same names | |
| 3 | Zion National Park / Riverside Walk / The Narrows | exact | same names | "part of Zion" is unverified for both trails |
| 4 | Las Vegas | exact | Las Vegas | |
| 4 | Bellagio | none | — | Not in catalog (site blocks automated fetching) |
| 5 | Arizona Hot Springs Trailhead | weak | Arizona Hot Springs Trail | A trail vs. its trailhead: the user must decide; the catalog has the trail and its parking, no "trailhead" record |
| 6 | Bryce Canyon National Park | exact | same | |
| 6 | Coral Pink Sand Dunes | weak | Coral Pink Sand Dunes State Park | Probably intended, but only the user can confirm |
| 6 | Kanab Sand Caves / Shell Cave near Page / Wahweap Overlook | none | — | Not in catalog |
| 7 | Horseshoe Bend / Lower Antelope Canyon | exact | same | |
| 7 | **Las Vegas airport** | weak | **North Las Vegas Airport (unverified candidate)** | ⚠ **High risk of a wrong link.** Harry Reid International is not suggested at all. The 22:00 flight's airport must come from the flight booking |

## Accommodation gaps (none resolved)
| Night | As typed | Status |
|---|---|---|
| 1 (10-21) | — | No overnight recorded |
| 2, 5 | St. George | Matches the *city* only. No property identified |
| 3 (10-23) | — | No overnight recorded ("hotel location needs confirmation" in the import) |
| 4 (10-24) | Alexis | No match. Meaning unknown (a property, a person or a place?). Ask the traveler |
| 6 (10-26) | Rodeway Inn Lake Powell | No catalog match. The closest record, "Rodeway Inn" (Page), is an **unverified candidate** whose name comes from a search-listing URL; all attributes unknown. Score is below the suggestion threshold |

Resolving any of these needs the traveler's reservation details (CR-004 import), then a user-confirmed link. No hotel is inferred.

## Source evidence and licensing
- **Verbatim evidence is required for every verified claim** (database-enforced). Headings and address lines are labelled in curator notes. Unverifiable claims were downgraded on 2026-10-12.
- **Licensing:**
  - Official pages: short quotes with a link; 30-day cache cap.
  - Search listing: title and URL only.
  - ISO and IATA codes: identifiers only.
  - No provider forbids storage. None allows redistribution beyond attribution-linked display; the provider records say `redistribution_allowed=false` for official pages.
- **Gap:** there are no captured page snapshots or hashes, so the quotes can't be re-proven later from the repo. The next ingestion path should store a content hash, or an archive reference where licensing allows.
- **Gap:** containment between states and the US, and several parks' parent areas, is unverified (no source fetched). Closures on ancestors still propagate through unverified containment, which errs on the safe side.

## Recommended curation actions (for a human curator, not automated)
1. Re-fetch the 4 access/safety facts before 2026-10-19, so they're fresh for the trip (or accept them as unknown).
2. Get the traveler's actual reservations for nights 2–6 and the airport for the 22:00 flight. Link them only after confirmation.
3. Decide whether to source Las Vegas Strip, Kanab Sand Caves, Shell Cave, Wahweap Overlook and Bellagio, and from which official or licensed source. Don't add them otherwise.
4. Add a second source for the Lower Antelope Canyon name meaning before it's ever narrated.
