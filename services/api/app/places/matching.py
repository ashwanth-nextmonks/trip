"""Deterministic place-name normalization and match ranking. Pure functions; no I/O.

Ranking produces *suggestions*. Nothing here links, merges or substitutes places: a human confirms.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# Expansions applied token-by-token after punctuation is removed. Kept small and unambiguous.
_EXPAND = {
    "st": "saint",  # "St. George" -> "saint george" (street names are not matched on this field)
    "mt": "mount",
    "ft": "fort",
    "np": "national park",
    "nra": "national recreation area",
    "sp": "state park",
    "intl": "international",
    "&": "and",
}
_STOP = {"the"}

EXACT = 0.95
PROVIDER_ID = 1.0
MIN_SCORE = 0.6
AMBIGUITY_MARGIN = 0.05


def normalize_name(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " & ")
    text = re.sub(r"[’'`´]", "", text)
    text = re.sub(r"[^a-z0-9&]+", " ", text)
    tokens = [_EXPAND.get(t, t) for t in text.split() if t not in _STOP]
    return " ".join(" ".join(tokens).split())


@dataclass(frozen=True)
class CatalogEntry:
    place_id: str
    canonical_name: str
    place_type: str
    status: str
    names: tuple[str, ...]  # normalized canonical name + aliases
    ancestors: frozenset[str] = frozenset()  # place ids this place is located_in / part_of (transitively)
    external_ids: frozenset[tuple[str, str]] = frozenset()


@dataclass
class Suggestion:
    place_id: str
    canonical_name: str
    place_type: str
    status: str
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class MatchResult:
    query: str
    normalized_query: str
    suggestions: list[Suggestion]
    outcome: str  # exact | ambiguous | weak | none
    reason: str


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(len(ta | tb), 1)
    return max(SequenceMatcher(None, a, b).ratio(), overlap)


def rank(
    query: str,
    catalog: list[CatalogEntry],
    *,
    within: str | None = None,
    allowed_types: set[str] | None = None,
    provider_ref: tuple[str, str] | None = None,
    include_candidates: bool = False,
    limit: int = 5,
) -> MatchResult:
    """Rank catalog entries for a free-text place reference.

    - provider id equality is decisive (score 1.0);
    - exact normalized name/alias equality scores 0.95;
    - otherwise string similarity; a shared ancestor (`within`) adds 0.05, a type mismatch subtracts 0.2.
    Merged/retired entries are never suggested; candidates only when asked and always labelled.
    """
    nq = normalize_name(query)
    out: list[Suggestion] = []
    for e in catalog:
        if e.status in ("merged", "retired") or (e.status == "candidate" and not include_candidates):
            continue
        reasons: list[str] = []
        if provider_ref and provider_ref in e.external_ids:
            out.append(
                Suggestion(
                    e.place_id,
                    e.canonical_name,
                    e.place_type,
                    e.status,
                    PROVIDER_ID,
                    [f"provider id {provider_ref[0]}:{provider_ref[1]}"],
                )
            )
            continue
        if nq in e.names:
            score = EXACT
            reasons.append("exact name or alias")
        else:
            score = max((_similarity(nq, n) for n in e.names), default=0.0) * 0.9
            reasons.append(f"similar name ({score:.2f})")
        if within and within in e.ancestors:
            score += 0.05
            reasons.append("inside the expected area")
        if allowed_types and e.place_type not in allowed_types:
            score -= 0.2
            reasons.append(f"type {e.place_type} not expected")
        if e.status == "candidate":
            reasons.append("unverified catalog candidate")
        if score >= MIN_SCORE:
            out.append(
                Suggestion(e.place_id, e.canonical_name, e.place_type, e.status, round(min(score, 1.0), 3), reasons)
            )
    out.sort(key=lambda s: (-s.score, s.canonical_name, s.place_id))
    out = out[:limit]
    if not out:
        return MatchResult(query, nq, [], "none", "No catalog place matches this name.")
    top = out[0]
    close = [s for s in out[1:] if top.score - s.score < AMBIGUITY_MARGIN]
    if close:
        names = ", ".join(s.canonical_name for s in [top, *close])
        return MatchResult(query, nq, out, "ambiguous", f"Several places match equally well: {names}.")
    if top.score >= EXACT:
        return MatchResult(query, nq, out, "exact", "One clear match. Confirm before linking.")
    return MatchResult(query, nq, out, "weak", "Only partial matches. Confirm carefully or leave unresolved.")


def find_duplicates(name: str, place_type: str, parent_ids: set[str], catalog: list[CatalogEntry]) -> list[str]:
    """Existing places that would duplicate a new one: same normalized name/alias, compatible type,
    and (when a parent is known) the same containing area."""
    nq = normalize_name(name)
    dups = []
    for e in catalog:
        if e.status in ("merged", "retired") or nq not in e.names or e.place_type != place_type:
            continue
        if parent_ids and e.ancestors and not (parent_ids & e.ancestors):
            continue  # same name in a different area (e.g. two "Springdale"s) is not a duplicate
        dups.append(e.place_id)
    return dups
