"""/performance-metrics takes the session from X-Session-ID.

It used to read only a header named `session_id`, which proxies such as nginx
drop by default because of the underscore. That name still works for old
clients.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import endpoints


@pytest.fixture
def client(monkeypatch):
    seen = []

    def read(location, name, session_id):
        seen.append(session_id)
        return {"configuration": {"asr_model": "whisper"}}

    monkeypatch.setattr(endpoints.StorageManager, "read_performance_metrics", staticmethod(read))
    monkeypatch.setattr(
        endpoints.RuntimeConfig, "get_section",
        staticmethod(lambda section: {"location": "storage/", "name": "smart-classroom"}),
    )
    app = FastAPI()
    app.include_router(endpoints.router)
    c = TestClient(app)
    c.seen = seen
    return c


def test_reads_x_session_id(client):
    r = client.get("/performance-metrics", headers={"X-Session-ID": "20261208-101500-1a2b"})
    assert r.status_code == 200
    assert r.json() == {"configuration": {"asr_model": "whisper"}}
    assert client.seen == ["20261208-101500-1a2b"]


def test_still_reads_legacy_session_id_header(client):
    r = client.get("/performance-metrics", headers={"session_id": "20261208-101500-1a2b"})
    assert r.status_code == 200
    assert client.seen == ["20261208-101500-1a2b"]


def test_x_session_id_wins_over_legacy_header(client):
    r = client.get(
        "/performance-metrics",
        headers={"X-Session-ID": "20261208-101500-aaaa", "session_id": "20261208-101500-bbbb"},
    )
    assert r.status_code == 200
    assert client.seen == ["20261208-101500-aaaa"]


def test_missing_header_is_400(client):
    r = client.get("/performance-metrics")
    assert r.status_code == 400
    assert r.json() == {"error": "Missing required header: X-Session-ID"}
    assert client.seen == []


def test_unsafe_x_session_id_is_rejected(client):
    r = client.get("/performance-metrics", headers={"X-Session-ID": "../etc"})
    assert r.status_code == 422
    assert client.seen == []
