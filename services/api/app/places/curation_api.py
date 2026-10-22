"""/v1/curation endpoints (T-CR005-C1). Curators register sources and propose facts; a different curation
admin reviews the queue and explicitly approves or rejects. No dashboard, no bulk ingestion, and no access to
trips, reservations, profiles or private place candidates."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import services as svc
from ..api_v1 import DB, IdemKey, UserId, idempotent
from ..models import UserRole, utcnow
from . import curation as cur
from .models import CLAIM_STATUSES, CurationAuditEvent, Source
from .service import CatalogError, aware

router = APIRouter(prefix="/v1/curation", tags=["curation"])

# Errors that describe the request (422) versus the current state of the catalog (409).
_STATE_ERRORS = frozenset({
    "SOURCE_EXISTS", "PROPOSAL_DUPLICATE", "PROPOSAL_ALREADY_DECIDED", "PROPOSAL_STALE", "ACKNOWLEDGEMENT_REQUIRED",
    "FACT_OLDER_THAN_CURRENT", "PLACE_NOT_CURATABLE", "RETRIEVAL_TIME_CLASH", "SNAPSHOT_CORRUPT",
})  # fmt: skip
_NOT_FOUND = frozenset({"PLACE_NOT_FOUND", "PROPOSAL_NOT_FOUND", "SOURCE_NOT_FOUND"})


def clock() -> datetime:
    """Request time. A dependency so tests can pin it; freshness is always judged server-side."""
    return utcnow()


Now = Annotated[datetime, Depends(clock)]


def _require(*roles: str) -> Callable[[Session, str], str]:
    def dep(db: DB, user: UserId) -> str:
        if db.scalars(select(UserRole).where(UserRole.user_id == user, UserRole.role.in_(roles))).first() is None:
            raise svc.http(403, "CURATION_FORBIDDEN", "This action needs a curation role granted by an operator")
        return user

    return dep


Curator = Annotated[str, Depends(_require("curator", "curation_admin"))]
Admin = Annotated[str, Depends(_require("curation_admin"))]


def _auth_mode(request: Request) -> str:
    return str(request.app.state.settings.auth_mode)


def _concurrent(db: Session, err: IntegrityError) -> Exception:
    # A unique index caught a concurrent decision or duplicate (e.g. two approvals writing the same version).
    db.rollback()
    return svc.http(409, "CONCURRENT_DECISION", "Another curation change landed first; reload and retry")


def _fail(err: CatalogError) -> Exception:
    status = 404 if err.code in _NOT_FOUND else 409 if err.code in _STATE_ERRORS else 422
    return svc.http(status, err.code, str(err), **err.extra)


# --- sources -----------------------------------------------------------------------------------------
class SourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=64)
    source_type: Literal["official_web", "operator_web", "dataset", "listing", "document"]
    url: str | None = Field(default=None, max_length=500, pattern=r"^https?://\S+$")
    title: str | None = Field(default=None, max_length=300)
    publisher: str | None = Field(default=None, max_length=200)
    retrieved_at: AwareDatetime
    content_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="SHA-256 of the retrieved content. With a snapshot it must equal the SHA-256 of snapshot_text "
        "encoded as UTF-8 (no BOM).",
    )
    notes: str | None = Field(default=None, max_length=2000)
    snapshot_text: str | None = Field(
        default=None,
        max_length=cur.SNAPSHOT_MAX_CHARS,
        description="Verbatim content; stored only if the provider's licence allows it. Its UTF-8 SHA-256 must equal "
        "content_sha256.",
    )
    snapshot_media_type: Literal["text/plain", "text/html", "text/markdown", "application/json"] = "text/plain"


@router.post("/sources", status_code=201)
def register_source(body: SourceIn, db: DB, user: Curator, key: IdemKey, now: Now) -> Any:
    def run() -> tuple[int, Any]:
        try:
            src = cur.register_source(db, user=user, now=now, **body.model_dump())
        except CatalogError as e:
            raise _fail(e) from e
        cur.audit(db, user, "source.registered", "source", src.id, now, provider_id=src.provider_id, url=src.url,
                  content_sha256=src.content_sha256, snapshot_stored=body.snapshot_text is not None)  # fmt: skip
        db.flush()
        return 201, cur.source_view(db, src, now)

    dump = body.model_dump(mode="json")
    dump["snapshot_text"] = None if body.snapshot_text is None else cur.sha256_hex(body.snapshot_text)
    return idempotent(db, user, key, "curation:source", dump, run)


@router.get("/sources/{source_id}")
def get_source(source_id: str, db: DB, user: Curator, now: Now) -> dict[str, Any]:
    src = db.get(Source, source_id)
    if src is None:
        raise svc.http(404, "SOURCE_NOT_FOUND", "Source not found")
    return cur.source_view(db, src, now)


# --- fact proposals -------------------------------------------------------------------------------------
class FactProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=60, pattern=r"^[a-z][a-z0-9_]*$")
    language: str = Field(default="en", pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$", max_length=20)
    value: Any = Field(description="null records that the value is unknown")
    claim_status: Literal[CLAIM_STATUSES]  # type: ignore[valid-type]
    source_id: str | None = None
    evidence: str | None = Field(default=None, min_length=1, max_length=2000, description="Verbatim quote (8+ chars)")
    curator_note: str | None = Field(default=None, max_length=2000)
    expires_at: AwareDatetime | None = Field(default=None, description="Capped by the provider's cache licence")
    confidence: float = Field(ge=0.0, le=1.0)


@router.post("/places/{place_id}/fact-proposals", status_code=201)
def propose_fact(
    place_id: str, body: FactProposalIn, request: Request, db: DB, user: Curator, key: IdemKey, now: Now
) -> Any:
    """Queue a fact for review. `checked_at` is the source's retrieval time: to re-check a fact, register a
    new retrieval of the document and propose against it."""

    def run() -> tuple[int, Any]:
        try:
            p = cur.propose_fact(
                db, user=user, now=now, auth_mode=_auth_mode(request), place_id=place_id, fact_key=body.key,
                language=body.language,
                value=body.value, claim_status=body.claim_status, source_id=body.source_id, evidence=body.evidence,
                curator_note=body.curator_note, expires_at=body.expires_at, confidence=body.confidence,
            )  # fmt: skip
        except CatalogError as e:
            raise _fail(e) from e
        except IntegrityError as e:
            raise _concurrent(db, e) from e
        cur.audit(db, user, "fact.proposed", "fact_proposal", p.id, now, place_id=place_id, key=p.fact_key,
                  source_id=p.source_id, conflicts=len(p.conflicts), evidence_check=p.evidence_check)  # fmt: skip
        db.flush()
        return 201, cur.proposal_view(p)

    return idempotent(db, user, key, f"curation:propose:{place_id}", body.model_dump(mode="json"), run)


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acknowledged_fact_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Exactly the published facts this approval disagrees with (requires_acknowledgement)",
    )
    note: str | None = Field(default=None, max_length=2000)


class RejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=3, max_length=2000)


@router.post("/fact-proposals/{proposal_id}/approve")
def approve_proposal(
    proposal_id: str, body: ApproveIn, request: Request, db: DB, user: Admin, key: IdemKey, now: Now
) -> Any:
    """Publishes the fact. Re-runs licence, expiry, evidence and conflict checks against the current catalog."""

    def run() -> tuple[int, Any]:
        try:
            p, fact = cur.approve(
                db, user=user, now=now, auth_mode=_auth_mode(request), proposal_id=proposal_id,
                acknowledged_fact_ids=body.acknowledged_fact_ids, note=body.note,
            )  # fmt: skip
        except CatalogError as e:
            raise _fail(e) from e
        except IntegrityError as e:
            raise _concurrent(db, e) from e
        cur.audit(db, user, "fact.approved", "fact_proposal", p.id, now, fact_id=fact.id, place_id=p.place_id,
                  key=p.fact_key, version=fact.version, supersedes_id=fact.supersedes_id,
                  conflicts_acknowledged=p.conflicts_acknowledged)  # fmt: skip
        db.flush()
        return 200, {**cur.proposal_view(p), "fact": {"id": fact.id, "version": fact.version,
                                                       "supersedes_id": fact.supersedes_id}}  # fmt: skip

    return idempotent(db, user, key, f"curation:approve:{proposal_id}", body.model_dump(), run)


@router.post("/fact-proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: str, body: RejectIn, db: DB, user: Admin, key: IdemKey, now: Now) -> Any:
    def run() -> tuple[int, Any]:
        try:
            p = cur.reject(db, user=user, now=now, proposal_id=proposal_id, note=body.note)
        except CatalogError as e:
            raise _fail(e) from e
        cur.audit(db, user, "fact.rejected", "fact_proposal", p.id, now, place_id=p.place_id, key=p.fact_key)
        db.flush()
        return 200, cur.proposal_view(p)

    return idempotent(db, user, key, f"curation:reject:{proposal_id}", body.model_dump(), run)


# --- review (admin) and history ------------------------------------------------------------------------------
@router.get("/queue")
def review_queue(db: DB, user: Admin, now: Now, window_days: Annotated[int, Query(ge=1, le=90)] = 7) -> dict[str, Any]:
    return cur.review_queue(db, now, timedelta(days=window_days))


@router.get("/places/{place_id}/facts/{fact_key}/history")
def fact_history(place_id: str, fact_key: str, db: DB, user: Curator, now: Now, language: str = "en") -> dict[str, Any]:
    try:
        return cur.fact_history(db, place_id, fact_key, language, now)
    except CatalogError as e:
        raise _fail(e) from e


@router.get("/audit")
def audit_log(
    db: DB,
    user: Admin,
    entity_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    stmt = select(CurationAuditEvent).order_by(CurationAuditEvent.at.desc(), CurationAuditEvent.id).limit(limit)
    if entity_id:
        stmt = stmt.where(CurationAuditEvent.entity_id == entity_id)
    return [
        {"id": e.id, "actor": e.actor, "action": e.action, "entity_type": e.entity_type, "entity_id": e.entity_id,
         "payload": e.payload, "at": aware(e.at).isoformat()}
        for e in db.scalars(stmt)
    ]  # fmt: skip
