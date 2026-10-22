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
    """Script-independent: casefold, drop combining marks (é -> e), keep letters of every script
    (東京, Αθήνα, ł). Returns "" only when the input has no letters or digits at all."""
    # Apostrophes (incl. the Hawaiian ʻokina and acute/grave used as apostrophes) join the word; remove them
    # from the raw input: NFKC/NFKD would turn ´ into a space plus a combining mark.
    text = unicodedata.normalize("NFKC", re.sub(r"[’‘'`´ʼʻ]", "", name))
    # NFKC first so compatibility forms (𝐇, ℌ, full-width) casefold like ordinary letters.
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    text = unicodedata.normalize("NFKC", text).replace("&", " & ")
    text = re.sub(r"[^\w&]+|_", " ", text)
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
    record_status: str  # catalog lifecycle (active/candidate); says nothing about whether a place is open
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class MatchResult:
    query: str
    normalized_query: str
    suggestions: list[Suggestion]
    outcome: str  # exact | ambiguous | weak | none
    reason: str


TOKEN_MATCH = 0.8  # per-word similarity that counts as the same word misspelt ("powel" ~ "powell")
CONTAINMENT_WEIGHT = 0.85  # a partial name ("harry reid") stays below an exact match and usually below "weak"


def _token_containment(a: str, b: str) -> float:
    """How completely the query's words appear (allowing misspellings) in a candidate name. Requires at least
    two query words so a lone common word ("inn", "park") cannot match everything that contains it."""
    qa, tb = a.split(), b.split()
    if len(qa) < 2 or not tb:
        return 0.0
    scores = []
    for w in qa:
        best = max(SequenceMatcher(None, w, t).ratio() for t in tb)
        if best < TOKEN_MATCH:
            return 0.0
        scores.append(best)
    return sum(scores) / len(scores)


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(len(ta | tb), 1)
    return max(SequenceMatcher(None, a, b).ratio(), overlap, CONTAINMENT_WEIGHT * _token_containment(a, b))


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
    if not nq:
        return MatchResult(query, nq, [], "none", "The query contains no letters or digits.")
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
    if not out:
        return MatchResult(query, nq, [], "none", "No catalog place matches this name.")
    top = out[0]
    # Ambiguity is judged on the full list (a small `limit` must not hide a tie); scores are rounded so the
    # margin is applied the same way at every boundary.
    close = [s for s in out[1:] if round(top.score - s.score, 6) < AMBIGUITY_MARGIN]
    out = out[:limit]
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
    if not nq:
        return []
    dups = []
    for e in catalog:
        if e.status in ("merged", "retired") or nq not in e.names or e.place_type != place_type:
            continue
        if parent_ids and e.ancestors and not (parent_ids & e.ancestors):
            continue  # same name in a different area (e.g. two "Springdale"s) is not a duplicate
        dups.append(e.place_id)
    return dups
