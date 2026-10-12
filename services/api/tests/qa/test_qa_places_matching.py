"""QA (CR-005): adversarial and property-based tests for place-name normalization, ranking, duplicate
detection and fact versioning. Pure functions plus service-level DB writes; no HTTP.

All invented places/facts are named "Synthetic ..." and describe nothing real. Real-ish names
("Page", "North Las Vegas Airport") come from the curated pilot catalog only.
"""

from __future__ import annotations

import itertools
import random
import re
import tempfile
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.db import Base, Database
from app.places import service as ps
from app.places.matching import EXACT, MIN_SCORE, PROVIDER_ID, CatalogEntry, find_duplicates, normalize_name, rank
from app.places.models import DataProvider, Place, PlaceFact, Source
from app.places.seed import load_fixture

NOW = datetime(2026, 10, 12, 23, 0, tzinfo=UTC)
_seq = itertools.count()


# --- fixtures ---------------------------------------------------------------------------------------------
@pytest.fixture
def db(database):
    with database.sessionmaker() as s:
        load_fixture(s)
        yield s


def pid(db, slug):
    return db.scalars(select(Place.id).where(Place.slug == slug)).one()


@pytest.fixture(scope="module")
def module_db():
    """One seeded SQLite database shared by hypothesis examples (each example uses fresh synthetic rows)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        database = Database(f"sqlite:///{(Path(d) / 'qa_places.db').as_posix()}")
        Base.metadata.create_all(database.engine)
        with database.sessionmaker() as s:
            load_fixture(s)
            s.commit()
        try:
            yield database
        finally:
            database.engine.dispose()


@pytest.fixture(scope="module")
def pilot_catalog(module_db) -> list[CatalogEntry]:
    with module_db.sessionmaker() as s:
        return ps.load_catalog(s)


def synthetic_source(db, provider="synthetic-qa"):
    if db.get(DataProvider, provider) is None:
        db.add(
            DataProvider(
                id=provider,
                name="SYNTHETIC QA PROVIDER",
                license_terms="synthetic test terms",
                storage_allowed=True,
                max_cache_seconds=None,
                redistribution_allowed=False,
                attribution_required=False,
            )
        )
        db.flush()
    src = Source(provider_id=provider, source_type="synthetic", url="https://example.invalid/qa", retrieved_at=NOW)
    db.add(src)
    db.flush()
    return src.id


# =====================================================================================================
# normalize_name
# =====================================================================================================
_NORMAL_FORM = re.compile(r"^(\S+( \S+)*)?$")


# Inputs are NFKC-normalized first: raw compatibility letters (e.g. U+1D407 MATHEMATICAL BOLD H) are a
# known idempotence bug pinned separately in test_compatibility_capitals_are_casefolded.
@settings(max_examples=400, deadline=None)
@given(st.text().map(lambda t: unicodedata.normalize("NFKC", t)))
def test_property_normalize_is_idempotent_and_canonical(s):
    n = normalize_name(s)
    assert normalize_name(n) == n
    assert _NORMAL_FORM.match(n), n  # single spaces, no leading/trailing whitespace
    assert n == n.casefold()
    assert not any(unicodedata.combining(c) for c in n)


@settings(max_examples=300, deadline=None)
@given(st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126)), st.text(alphabet=" \t\n\r", max_size=5))
def test_property_ascii_case_and_outer_whitespace_insensitive(s, pad):
    assert normalize_name(pad + s.upper() + pad) == normalize_name(s.lower())


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("St. George", "Saint George"),
        ("St George", "SAINT   GEORGE"),
        ("Zion & Bryce", "Zion and Bryce"),
        ("Zion&Bryce", "zion and bryce"),
        ("Mt. Carmel", "Mount Carmel"),
        ("Café Synthetic", "Cafe Synthetic"),
        ("Hasdez’ twazi’", "Hasdez' twazi'"),
        ("O‘Synthetic", "OSynthetic"),
        ("O`Synthetic", "OSynthetic"),
        ("The Narrows", "Narrows"),
        ("Synthetic-Point", "Synthetic Point"),
        ("Synthetic_Point", "synthetic.point"),
        ("Lake Synthetic NRA", "Lake Synthetic National Recreation Area"),
        ("ﬁre Synthetic", "fire synthetic"),  # ligature
        ("Ｓｙｎｔｈｅｔｉｃ", "Synthetic"),  # full-width
    ],
)
def test_normalize_equivalences(a, b):
    assert normalize_name(a) == normalize_name(b)


def test_acute_accent_used_as_apostrophe_is_stripped():
    assert normalize_name("O´Synthetic") == normalize_name("O'Synthetic")


@pytest.mark.parametrize("styled", ["𝐇oover Dam", "ℌoover Dam", "𝗛𝗼𝗼𝘃𝗲𝗿 Dam"])
def test_compatibility_capitals_are_casefolded(pilot_catalog, styled):
    n = normalize_name(styled)
    assert normalize_name(n) == n == "hoover dam"
    assert rank(styled, pilot_catalog).outcome == "exact"


@pytest.mark.parametrize("blank", ["", " ", "\t\n", "  ", "...", "---", "''", "the", "The THE"])
def test_blank_or_stopword_only_input_normalizes_to_empty(blank):
    assert normalize_name(blank) == ""


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Page", "Paige"),
        ("North Las Vegas Airport", "Las Vegas"),
        ("North Las Vegas Airport", "Las Vegas Airport"),
        ("Zion National Park", "Zion"),
        ("Bryce Canyon National Park", "Bryce Canyon"),
        ("Upper Antelope Canyon", "Lower Antelope Canyon"),
        ("Horseshoe Bend", "Horseshoe Bend trailhead parking"),
        ("Arizona Hot Springs Trail", "Arizona Hot Springs Trail parking"),
        ("Synthetic 1", "Synthetic 2"),
    ],
)
def test_distinct_names_do_not_collapse(a, b):
    assert normalize_name(a) != normalize_name(b)


def test_very_long_input_is_handled():
    long = ("Synthetic Canyon " * 7000)[:100_000]
    n = normalize_name(long)
    assert n.startswith("synthetic canyon") and normalize_name(n) == n


@pytest.mark.parametrize(("name", "other"), [("Synthetic Straße", "Synthetic Strae"), ("Synthetic Łeba", "Synthetic eba"),
                                             ("Synthetic Ølen", "Synthetic len")])  # fmt: skip
def test_non_decomposable_latin_letters_are_not_dropped(name, other):
    assert normalize_name(name) != normalize_name(other)


def test_non_latin_names_do_not_all_collide():
    assert normalize_name("東京") != normalize_name("大阪")  # two different CJK names


# =====================================================================================================
# rank()
# =====================================================================================================
_VOCAB = ["synthetic", "canyon", "mesa", "lodge", "inn", "arch", "st", "saint", "the", "point", "north"]
_STATUSES = ["active", "candidate", "merged", "retired"]
_TYPES = ["hotel", "viewpoint", "trail", "city"]

_name = st.lists(st.sampled_from(_VOCAB), min_size=1, max_size=3).map(" ".join)


@st.composite
def catalogs(draw, min_size=0, max_size=12):
    n = draw(st.integers(min_size, max_size))
    entries = []
    for i in range(n):
        canonical = draw(_name)
        aliases = draw(st.lists(_name, max_size=2))
        entries.append(
            CatalogEntry(
                place_id=f"p{i:03d}",
                canonical_name=canonical,
                place_type=draw(st.sampled_from(_TYPES)),
                status=draw(st.sampled_from(_STATUSES)),
                names=tuple({normalize_name(canonical), *(normalize_name(a) for a in aliases)}),
                ancestors=frozenset(draw(st.sets(st.sampled_from(["area-a", "area-b"]), max_size=1))),
                external_ids=frozenset({("synthetic-ota", f"X{i}")} if draw(st.booleans()) else set()),
            )
        )
    return entries


_rank_kwargs = st.fixed_dictionaries(
    {
        "within": st.none() | st.sampled_from(["area-a", "area-b"]),
        "allowed_types": st.none() | st.sets(st.sampled_from(_TYPES), min_size=1),
        "provider_ref": st.none() | st.builds(lambda i: ("synthetic-ota", f"X{i}"), st.integers(0, 14)),
        "include_candidates": st.booleans(),
    }
)


@settings(max_examples=400, deadline=None)
@given(catalogs(), _name, _rank_kwargs)
def test_property_rank_status_and_score_invariants(catalog, query, kw):
    m = rank(query, catalog, **kw)
    for s in m.suggestions:
        assert s.record_status not in ("merged", "retired")
        assert MIN_SCORE <= s.score <= 1.0
        if s.record_status == "candidate":
            assert kw["include_candidates"] and "unverified catalog candidate" in s.reasons or s.score == PROVIDER_ID
    if not kw["include_candidates"]:
        assert all(s.record_status != "candidate" for s in m.suggestions)
    assert len(m.suggestions) <= 5
    assert [s.score for s in m.suggestions] == sorted((s.score for s in m.suggestions), reverse=True)
    assert m.outcome == "none" if not m.suggestions else m.outcome in ("exact", "ambiguous", "weak")


@settings(max_examples=400, deadline=None)
@given(catalogs(), _name, _rank_kwargs, st.randoms(use_true_random=False))
def test_property_rank_is_order_independent(catalog, query, kw, rnd):
    shuffled = list(catalog)
    rnd.shuffle(shuffled)
    a, b = rank(query, catalog, **kw), rank(query, shuffled, **kw)
    assert (a.outcome, [(s.place_id, s.score) for s in a.suggestions]) == (
        b.outcome,
        [(s.place_id, s.score) for s in b.suggestions],
    )


@settings(max_examples=400, deadline=None)
@given(catalogs(min_size=2), _name, st.booleans())
def test_property_two_equal_exact_matches_never_exact(catalog, query, include_candidates):
    nq = normalize_name(query)
    assume(nq)  # queries that normalize to "" are 'none' by design
    eligible = [e for e in catalog if e.status == "active" or (include_candidates and e.status == "candidate")]
    exact_hits = [e for e in eligible if nq in e.names]
    assume(len(exact_hits) >= 2)
    # no provider id, no area, no type filter: all exact hits score the same 0.95
    m = rank(query, catalog, include_candidates=include_candidates)
    assert m.outcome == "ambiguous"


def test_rank_limit_one_does_not_hide_ambiguity():
    cat = [
        CatalogEntry("a", "Synthetic Mesa Inn", "hotel", "active", ("synthetic mesa inn",)),
        CatalogEntry("b", "Synthetic Mesa Inn", "hotel", "active", ("synthetic mesa inn",)),
    ]
    assert rank("Synthetic Mesa Inn", cat, limit=1).outcome != "exact"


def test_provider_id_beats_exact_name():
    cat = [
        CatalogEntry("by-name", "Synthetic Mesa Inn", "hotel", "active", ("synthetic mesa inn",)),
        CatalogEntry(
            "by-id", "Synthetic Unrelated Lodge", "hotel", "active", ("synthetic unrelated lodge",),
            external_ids=frozenset({("synthetic-ota", "H-1")}),
        ),
    ]  # fmt: skip
    m = rank("Synthetic Mesa Inn", cat, provider_ref=("synthetic-ota", "H-1"))
    assert m.suggestions[0].place_id == "by-id" and m.suggestions[0].score == PROVIDER_ID
    assert m.suggestions[1].place_id == "by-name" and m.suggestions[1].score == EXACT


@pytest.mark.parametrize("status", ["merged", "retired"])
def test_provider_id_on_merged_or_retired_place_is_ignored(status):
    cat = [
        CatalogEntry("gone", "Synthetic Mesa Inn", "hotel", status, ("synthetic mesa inn",),
                     external_ids=frozenset({("synthetic-ota", "H-1")})),
    ]  # fmt: skip
    assert rank("x", cat, provider_ref=("synthetic-ota", "H-1"), include_candidates=True).outcome == "none"


def test_provider_id_on_candidate_hidden_unless_candidates_requested():
    cat = [
        CatalogEntry("cand", "Synthetic Mesa Inn", "hotel", "candidate", ("synthetic mesa inn",),
                     external_ids=frozenset({("synthetic-ota", "H-1")})),
    ]  # fmt: skip
    assert rank("zzz", cat, provider_ref=("synthetic-ota", "H-1")).outcome == "none"
    assert rank("zzz", cat, provider_ref=("synthetic-ota", "H-1"), include_candidates=True).outcome == "exact"


def test_no_suggestion_below_min_score_for_unrelated_query(pilot_catalog):
    m = rank("Synthetic Qqqxyz Wvvb", pilot_catalog, include_candidates=True)
    assert m.outcome == "none" and m.suggestions == []


@pytest.mark.parametrize("q", ["", "   ", "the", "!!!", "...", "東京", "Δελφοί"])
def test_queries_that_normalize_to_empty_match_nothing_in_pilot(pilot_catalog, q):
    assert rank(q, pilot_catalog, include_candidates=True).outcome == "none"


def test_page_and_paige_are_not_exact(pilot_catalog):
    assert rank("Paige", pilot_catalog).outcome != "exact"


def test_colloquial_las_vegas_never_exact_to_north_las_vegas_airport(pilot_catalog):
    for q in ("Las Vegas airport", "Vegas airport", "North Las Vegas"):
        m = rank(q, pilot_catalog)
        assert not (m.outcome == "exact" and m.suggestions[0].canonical_name == "North Las Vegas Airport"), q
    m = rank("Las Vegas", pilot_catalog)
    assert m.outcome == "exact" and m.suggestions[0].canonical_name == "Las Vegas"


_unrelated = st.text(alphabet="bcdfghjklmnpqrvwxz", min_size=4, max_size=14)


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    q=st.sampled_from(["Zion National Park", "Hoover Dam", "LAS", "St George", "Kanab", "Horseshoe Bend"]),
    extras=st.lists(st.tuples(_unrelated, st.sampled_from(["city", "hotel", "landmark", "airport"])), max_size=25),
)
def test_property_adding_unrelated_places_never_changes_exact_top(pilot_catalog, q, extras):
    base = rank(q, pilot_catalog)
    assert base.outcome == "exact"
    taken = {n for e in pilot_catalog for n in e.names}
    added = [
        CatalogEntry(f"syn-{i}", f"Synthetic {w}", t, "active", (normalize_name(f"Synthetic {w}"),))
        for i, (w, t) in enumerate(extras)
        if normalize_name(f"Synthetic {w}") not in taken
    ]
    after = rank(q, pilot_catalog + added)
    assert after.suggestions[0].place_id == base.suggestions[0].place_id
    assert after.outcome == "exact"


def test_permuted_near_name_does_not_make_exact_match_ambiguous():
    cat = [
        CatalogEntry("a", "Synthetic Canyon Lodge", "hotel", "active", ("synthetic canyon lodge",)),
        CatalogEntry("b", "Lodge Synthetic Canyon", "hotel", "active", ("lodge synthetic canyon",)),
    ]
    m = rank("Synthetic Canyon Lodge", cat)
    assert m.suggestions[0].place_id == "a" and m.suggestions[1].score == 0.9
    assert m.outcome == "exact"


def test_non_latin_alias_does_not_exact_match_garbage_queries(db):
    """Regression: a non-Latin alias once normalized to '' and exact-matched any empty-normalized query."""
    ps.add_alias(db, pid(db, "zion-np"), "ザイオン国立公園", "alternate", language="ja")
    cat = ps.load_catalog(db)
    for q in ("!!!", "the", "東京"):
        assert rank(q, cat).outcome == "none", q
    m = rank("ザイオン国立公園", cat)
    assert m.outcome == "exact" and m.suggestions[0].place_id == pid(db, "zion-np")


def test_shared_alias_between_two_places_is_ambiguous_not_exact(db):
    a = ps.create_place(db, name="Synthetic Mesa Arch", place_type="viewpoint", created_from="qa", status="active")
    b = ps.create_place(db, name="Synthetic Mesa Window", place_type="viewpoint", created_from="qa", status="active")
    ps.add_alias(db, a.id, "Synthetic Window", "local")
    with pytest.raises(ps.CatalogError) as err:
        ps.add_alias(db, b.id, "synthetic  WINDOW", "local")
    assert err.value.code == "ALIAS_CONFLICT" and a.id in err.value.extra["existing"]
    ps.add_alias(db, b.id, "synthetic  WINDOW", "local", allow_shared_name=True)
    m = rank("Synthetic Window", ps.load_catalog(db))
    assert m.outcome == "ambiguous" and {s.place_id for s in m.suggestions[:2]} == {a.id, b.id}


# =====================================================================================================
# duplicate detection
# =====================================================================================================
@pytest.mark.parametrize(
    "variant", ["Zion National Park", "ZION NATIONAL PARK", "  zion   national park ", "Zíon National Park",
                "Zion NP", "Zion", "the zion national park"],
)  # fmt: skip
def test_case_diacritic_alias_variants_are_duplicates(db, variant):
    with pytest.raises(ps.CatalogError) as err:
        ps.create_place(db, name=variant, place_type="national_park", created_from="qa", parent_ids={pid(db, "us-ut")})
    assert err.value.code == "DUPLICATE_PLACE" and pid(db, "zion-np") in err.value.extra["existing"]


def test_alias_collision_detected_for_indigenous_alias(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.create_place(db, name="Hasdez' Twazi'", place_type="natural_feature", created_from="qa")
    assert pid(db, "lower-antelope-canyon") in err.value.extra["existing"]


def test_same_name_different_region_allowed(db):
    p = ps.create_place(db, name="Kanab", place_type="city", created_from="qa", parent_ids={pid(db, "us-az")})
    assert p.normalized_name == "kanab"
    # ...but the same name inside the same region is a duplicate, also via a transitive ancestor
    with pytest.raises(ps.CatalogError):
        ps.create_place(db, name="KANAB", place_type="city", created_from="qa", parent_ids={pid(db, "us-ut")})
    with pytest.raises(ps.CatalogError):
        ps.create_place(db, name="Kanab", place_type="city", created_from="qa", parent_ids={pid(db, "us")})


def test_same_name_different_type_allowed(db):
    ps.create_place(db, name="Zion", place_type="city", created_from="qa", parent_ids={pid(db, "us-ut")})


def test_duplicate_without_known_area_is_conservative(db):
    with pytest.raises(ps.CatalogError):
        ps.create_place(db, name="Hoover Dam", place_type="landmark", created_from="qa")


def test_merged_place_name_can_be_reused_after_merge(db):
    dup = ps.create_place(db, name="Synthetic Twin Arch", place_type="viewpoint", created_from="qa", status="active")
    keep = ps.create_place(db, name="Synthetic Twin Arches", place_type="viewpoint", created_from="qa", status="active")
    ps.merge_places(db, dup.id, keep.id)
    assert find_duplicates("Synthetic Twin Arch", "viewpoint", set(), ps.load_catalog(db)) == []


def test_allow_duplicate_of_only_bypasses_the_named_place(db):
    zion = pid(db, "zion-np")
    with pytest.raises(ps.CatalogError):
        ps.create_place(db, name="Zion", place_type="national_park", created_from="qa", allow_duplicate_of="bogus")
    ps.create_place(db, name="Zion", place_type="national_park", created_from="qa", allow_duplicate_of=zion)


def test_merge_into_self_or_missing_rejected(db):
    zion = pid(db, "zion-np")
    for a, b in ((zion, zion), (zion, "00000000-0000-0000-0000-000000000000")):
        with pytest.raises(ps.CatalogError) as err:
            ps.merge_places(db, a, b)
        assert err.value.code == "MERGE_INVALID"


# =====================================================================================================
# fact versioning
# =====================================================================================================
def _place(db) -> str:
    return ps.create_place(
        db, name=f"Synthetic Fact Place {next(_seq)}", place_type="landmark", created_from="qa", status="active"
    ).id


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(writes=st.lists(st.tuples(st.sampled_from(["A", "B", None]), st.sampled_from(["en", "nv"]),
                                 st.none() | st.sampled_from(["Synthetic v1", "Synthetic v2"])),
                       min_size=1, max_size=25))  # fmt: skip
def test_property_fact_versions_monotonic_one_current_per_source(module_db, writes):
    with module_db.sessionmaker() as db:
        place = _place(db)
        sources = {"A": synthetic_source(db), "B": synthetic_source(db), None: None}
        last_version: dict[str, int] = {}
        for i, (src_key, lang, value) in enumerate(writes):
            sid = sources[src_key]
            f = ps.add_fact(
                db, place, "visitor_info", value=value,
                claim_status="verified" if sid else "unverified",
                checked_at=NOW + timedelta(minutes=i), expires_at=NOW + timedelta(days=5) if value or sid else None,
                confidence=0.5, source_id=sid, evidence="Synthetic evidence" if sid else None, language=lang,
            )  # fmt: skip
            assert f.version == last_version.get(lang, 0) + 1
            last_version[lang] = f.version
        rows = db.scalars(select(PlaceFact).where(PlaceFact.place_id == place)).all()
        for lang in ("en", "nv"):
            for src_key, sid in sources.items():
                current = [r for r in rows if r.language == lang and r.source_id == sid and r.is_current]
                written = [w for w in writes if w[0] == src_key and w[1] == lang]
                assert len(current) == (1 if written else 0), (lang, src_key)
            versions = sorted(r.version for r in rows if r.language == lang)
            assert versions == list(range(1, len(versions) + 1))
        # supersedes chain stays within one source
        by_id = {r.id: r for r in rows}
        for r in rows:
            if r.supersedes_id:
                prev = by_id[r.supersedes_id]
                assert prev.source_id == r.source_id and prev.language == r.language and not prev.is_current
                assert prev.version < r.version
        db.rollback()


def test_unsourced_sequential_writes_keep_exactly_one_current(db):
    place = _place(db)
    for i in range(30):
        ps.add_fact(db, place, "visitor_info", value=f"Synthetic {i}", claim_status="unverified",
                    checked_at=NOW, expires_at=NOW + timedelta(days=1), confidence=0.1)  # fmt: skip
    current = db.scalars(select(PlaceFact).where(PlaceFact.place_id == place, PlaceFact.is_current.is_(True))).all()
    assert len(current) == 1 and current[0].version == 30 and current[0].value == "Synthetic 29"


def test_db_rejects_two_current_unsourced_facts(db):
    """Regression: NULL source_id must not escape the one-current-fact-per-source unique index."""
    place = _place(db)
    for v in (1, 2):
        db.add(PlaceFact(place_id=place, fact_key="visitor_info", value=f"Synthetic {v}", value_status="known",
                         claim_status="unverified", checked_at=NOW, expires_at=NOW + timedelta(days=1),
                         confidence=0.1, version=v, is_current=True))  # fmt: skip
    with pytest.raises(IntegrityError):
        db.flush()


def test_db_rejects_two_current_facts_from_same_source(db):
    place, src = _place(db), synthetic_source(db)
    for v in (1, 2):
        db.add(PlaceFact(place_id=place, fact_key="visitor_info", value=f"Synthetic {v}", value_status="known",
                         claim_status="unverified", source_id=src, checked_at=NOW, confidence=0.1, version=v,
                         is_current=True))  # fmt: skip
    with pytest.raises(IntegrityError):
        db.flush()


def test_unsourced_value_disagreeing_with_sourced_is_conflicting_not_overridden(db):
    place, src = _place(db), synthetic_source(db)
    ps.add_fact(db, place, "visitor_info", value="Synthetic sourced", claim_status="verified", checked_at=NOW,
                expires_at=NOW + timedelta(days=3), confidence=0.9, source_id=src, evidence="Synthetic")  # fmt: skip
    ps.add_fact(db, place, "visitor_info", value="Synthetic rumor", claim_status="unverified", checked_at=NOW,
                expires_at=NOW + timedelta(days=1), confidence=0.1)  # fmt: skip
    entry = ps.current_facts(db, place, NOW)["visitor_info"]
    assert entry["status"] == "conflicting" and len(entry["facts"]) == 2


def test_fact_with_unregistered_source_rejected(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_fact(db, _place(db), "visitor_info", value="x", claim_status="verified", checked_at=NOW,
                    expires_at=NOW + timedelta(days=1), confidence=0.5, source_id="no-such-source")  # fmt: skip
    assert err.value.code == "SOURCE_UNKNOWN"


@pytest.mark.parametrize("key", sorted(ps.FORBIDDEN_FACT_KEYS))
def test_every_forbidden_live_key_rejected(db, key):
    with pytest.raises(ps.CatalogError):
        ps.add_fact(
            db,
            _place(db),
            key,
            value=1,
            claim_status="unverified",
            checked_at=NOW,
            expires_at=NOW + timedelta(days=1),
            confidence=0.1,
        )


def test_versions_unaffected_by_random_interleaving_of_keys(db):
    place, rnd = _place(db), random.Random(7)
    counts = {"a": 0, "b": 0}
    for _ in range(40):
        k = rnd.choice("ab")
        counts[k] += 1
        f = ps.add_fact(db, place, f"synthetic_{k}", value=k, claim_status="unverified", checked_at=NOW,
                        expires_at=NOW + timedelta(days=1), confidence=0.1)  # fmt: skip
        assert f.version == counts[k]
    n = db.scalar(select(func.count()).select_from(PlaceFact).where(PlaceFact.place_id == place, PlaceFact.is_current))
    assert n == 2


def test_known_value_without_expiry_rejected_even_unsourced(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_fact(db, _place(db), "synthetic_legend", value="Synthetic legend", claim_status="unverified",
                    checked_at=NOW, confidence=0.1)  # fmt: skip
    assert err.value.code == "FACT_EXPIRY_REQUIRED"


@pytest.mark.parametrize("blank", ["", "   ", "!!!", "the"])
def test_blank_place_names_and_aliases_rejected(db, blank):
    with pytest.raises(ps.CatalogError) as err:
        ps.create_place(db, name=blank, place_type="landmark", created_from="qa")
    assert err.value.code == "PLACE_NAME_EMPTY"
    with pytest.raises(ps.CatalogError) as err:
        ps.add_alias(db, pid(db, "hoover-dam"), blank, "alternate")
    assert err.value.code == "PLACE_NAME_EMPTY"
