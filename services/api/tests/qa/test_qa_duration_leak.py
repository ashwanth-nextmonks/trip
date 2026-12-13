"""QA: the duration-leak check must catch a real leak of the provider's duration anywhere in a response, and must not
be tripped by random identifiers that happen to contain the same digits."""

from __future__ import annotations

import json

import pytest

from ._util import QA_DURATION_S, assert_no_duration_leak, leaked

# Identifiers shaped like the ones the API returns (uuid5 subjects, uuid4 ids, md5 fingerprints, sha256 hashes).
RANDOM_IDS = [
    "b75845c6-803a-5748-8e47-704321f0d1c0",  # observed in a real response: it failed the old substring check
    "43210000-0000-4000-8000-000000000000",
    "B75845C6-803A-5748-8E47-704321F0D1C0",
    "8a40edbb212f11d84321906f336f45cc",
    "3d4a9921305e144bf7b216c197ef4d8762d9da23907cd5defa87f8c886d4321b",
    "4321a2b3c4d5e6f708192a3b4c5d6e7f80912345",  # sha1-length
]


@pytest.mark.parametrize("ident", RANDOM_IDS)
def test_random_identifiers_containing_the_value_are_not_leaks(ident):
    body = json.dumps({"version_id": ident, "issues": [{"subject": ident, "fingerprint": ident}]})
    assert not leaked(QA_DURATION_S, body)
    assert_no_duration_leak(body)


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"duration_s": QA_DURATION_S}),
        json.dumps({"details": {"eta_seconds": QA_DURATION_S, "subject": RANDOM_IDS[0]}}),
        json.dumps({"message": f"Drive takes {QA_DURATION_S} seconds"}),
        json.dumps({"message": f"leg {QA_DURATION_S}s"}),
        json.dumps({"message": f"{QA_DURATION_S}"}),
        str({"duration_s": QA_DURATION_S}),
        f"{RANDOM_IDS[0]} {QA_DURATION_S}",
        f"{RANDOM_IDS[0]}|{QA_DURATION_S}",
        # Plain numbers are never treated as identifiers, however long.
        json.dumps({"duration_ns": QA_DURATION_S * 10**12}),
        json.dumps({"ratio": 0.43210000000000004}),
        "eta_4321000000000000",
        "4321432143214321",
        "/legs/4321abcdef01234567/",
    ],
)
def test_real_leaks_are_caught(body):
    assert leaked(QA_DURATION_S, body)
    with pytest.raises(AssertionError):
        assert_no_duration_leak(body)


def test_partial_hex_runs_are_not_scrubbed():
    # Short hex fragments are not identifiers: a value inside them still counts (matches the old, stricter check).
    assert leaked(QA_DURATION_S, "abc4321def")
    assert leaked(QA_DURATION_S, "ref-4321-x")
