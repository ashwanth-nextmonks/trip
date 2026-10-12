import json
from datetime import date
from pathlib import Path

DATA = json.loads((Path(__file__).resolve().parents[1] / 'fixtures' / 'vegas_2026.json').read_text())

def test_seven_consecutive_days():
    days = DATA['days']
    assert len(days) == 7
    assert [date.fromisoformat(d['date']).toordinal() for d in days] == list(range(date(2026, 10, 21).toordinal(), date(2026, 10, 28).toordinal()))

def test_imported_weekday_mismatch_is_detected():
    mismatches = [d for d in DATA['days'] if date.fromisoformat(d['date']).strftime('%A') != d['screenshot_weekday']]
    assert [d['date'] for d in mismatches] == ['2026-10-27']

def test_booking_and_flight_preserved():
    last = DATA['days'][-1]['fixed']
    assert any('08:30' in s for s in last)
    assert any('22:00' in s for s in last)
