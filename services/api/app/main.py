"""M0/M1 prototype: fixture-backed API, no authentication or live external data."""
from __future__ import annotations
import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[3]
SOURCE = json.loads((ROOT / "fixtures" / "vegas_2026.json").read_text())
app = FastAPI(title="AI Trip Companion Pilot API", version="0.1.0")
proposals: dict[str, dict] = {}  # demo-only, reset on process restart
revisions: list[dict] = []

class ProposalRequest(BaseModel):
    date: date
    instruction: str = Field(min_length=3, max_length=1000)
    proposed_places: list[str] = Field(min_length=1, max_length=30)

class ApprovalRequest(BaseModel):
    approved: bool

@app.get('/health')
def health():
    return {'status':'ok','mode':'fixture_only','live_services':False}

@app.get('/v1/trips/pilot')
def pilot():
    return copy.deepcopy(SOURCE)

@app.get('/v1/trips/pilot/validation')
def validate():
    issues=[]
    for day in SOURCE['days']:
        actual=date.fromisoformat(day['date']).strftime('%A')
        if day['screenshot_weekday'] != actual:
            issues.append({'code':'WEEKDAY_MISMATCH','date':day['date'], 'provided':day['screenshot_weekday'], 'actual':actual,'severity':'warning'})
    return {'issues':issues,'routing_status':'unknown','trail_access_status':'unknown','bookings_verified':False}

@app.post('/v1/trips/pilot/replan/preview')
def preview(request: ProposalRequest):
    day=next((d for d in SOURCE['days'] if d['date']==request.date.isoformat()),None)
    if day is None: raise HTTPException(404,'Trip day not found')
    # Fixed events are not edited by this endpoint. Proposals are NOT feasible until independently validated.
    proposal_id=str(uuid4())
    proposal={'proposal_id':proposal_id,'date':request.date.isoformat(), 'instruction':request.instruction,
              'before':list(day['places']),'after':request.proposed_places,
              'removed':[p for p in day['places'] if p not in request.proposed_places],
              'added':[p for p in request.proposed_places if p not in day['places']],
              'protected_events':day.get('fixed',[]), 'feasibility':'unverified',
              'requires_user_approval':True,'status':'draft'}
    proposals[proposal_id]=proposal
    return proposal

@app.post('/v1/trips/pilot/replan/{proposal_id}/decision')
def decide(proposal_id: str, request: ApprovalRequest):
    proposal=proposals.get(proposal_id)
    if not proposal: raise HTTPException(404,'Proposal not found')
    if proposal['status']!='draft': raise HTTPException(409,'Already decided')
    if request.approved:
        # No commit when route/safety feasibility is unknown.
        raise HTTPException(409,'Cannot commit: routing and safety feasibility are unverified')
    proposal['status']='rejected'
    return {'proposal_id':proposal_id,'status':'rejected'}

@app.get('/v1/emergency/us')
def emergency_info():
    return {'emergency_number':'911','call_action':'native_dialer_user_initiated',
            'automatic_dispatch':False,'text_to_911':'availability_unknown',
            'last_known_location':None,'location_status':'not_collected',
            'message':'Call 911 when possible. Text-to-911 is not available everywhere. No message has been sent.'}
