"""
test_internal.py — the "internal" flag on log lines, and that no address is ever logged. No database needed.
"""
import json
import logging
import socket
import threading
import time

import httpx2
import pytest
import uvicorn

import internal
import shared
import support

ADDRESS = "203.0.113.7"


def test_is_internal_matches_addresses_and_networks(monkeypatch):
    monkeypatch.setenv("INTERNAL_IPS", f"{ADDRESS}, 2001:db8:1234::/64, not-an-address")
    assert internal.is_internal(ADDRESS)
    assert internal.is_internal("2001:db8:1234:0:aaaa::1")          # a whole /64 (home IPv6 prefixes change)
    assert internal.is_internal("::ffff:203.0.113.7")               # IPv4 seen as IPv6
    assert not internal.is_internal("203.0.113.8")
    assert not internal.is_internal("garbage") and not internal.is_internal(None)


def test_unset_setting_flags_nothing(monkeypatch):
    monkeypatch.delenv("INTERNAL_IPS", raising=False)
    assert not internal.is_internal(ADDRESS)


@pytest.fixture
def base_url(monkeypatch):
    monkeypatch.setattr(shared, "fetch_all", lambda *a, **k: [])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = support.server.http_app(**support.server.HTTP_OPTIONS)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


def _call(base_url, headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": support.MAPPINGS_TOOL, "arguments": {"message": "MT103"}}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"} | (headers or {})
    r = httpx2.post(base_url + support.server.MCP_PATH, json=body, headers=h)
    assert r.status_code == 200, r.text


def _records(caplog):
    return [r for r in caplog.records if r.name == "iso20022_mcp.calls"]


def test_internal_call_is_flagged_and_address_not_logged(base_url, monkeypatch, caplog):
    monkeypatch.setenv("INTERNAL_IPS", ADDRESS)
    with caplog.at_level(logging.INFO):
        _call(base_url, {"X-Forwarded-For": f"{ADDRESS}, 10.0.0.1"})
    (rec,) = _records(caplog)
    assert rec.fields.get("internal") is True
    logged = json.dumps(rec.fields) + rec.getMessage() + " ".join(str(a) for a in (rec.args or ()))
    assert ADDRESS not in logged and "10.0.0.1" not in logged


def test_other_callers_are_not_flagged(base_url, monkeypatch, caplog):
    monkeypatch.setenv("INTERNAL_IPS", ADDRESS)
    with caplog.at_level(logging.INFO):
        _call(base_url, {"X-Forwarded-For": "198.51.100.9"})
        _call(base_url)                                              # no header: the direct peer is 127.0.0.1
    recs = _records(caplog)
    assert len(recs) == 2 and all("internal" not in r.fields for r in recs)


def test_flag_does_not_leak_to_later_calls(base_url, monkeypatch, caplog):
    monkeypatch.setenv("INTERNAL_IPS", ADDRESS)
    with caplog.at_level(logging.INFO):
        _call(base_url, {"X-Forwarded-For": ADDRESS})
        _call(base_url, {"X-Forwarded-For": "198.51.100.9"})
    first, second = _records(caplog)
    assert first.fields.get("internal") is True and "internal" not in second.fields
