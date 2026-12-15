"""Regression tests for DOU-60 & DOU-61 online monitoring remediation in Prism."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from server import (
    config,
    database,
    dragon_tiger,
    futures_global,
    futures_workspace,
    public_network,
    team_engine,
)
from server import (
    futures_institutional_refresh as inst_refresh,
)
from server import (
    futures_institutional_sources as inst_sources,
)
from server.auth import create_session, hash_password
from server.database import create_user

TEAM_SECRET = "local-online-remediation-secret-0123456789abcdef"


def test_public_network_normalizes_pool_timeout_and_limits():
    client = public_network.async_client(timeout=8)
    try:
        assert client.timeout.read == 8.0
        assert client.timeout.pool == 20.0
    finally:
        pass
    sclient = public_network.sync_client(timeout=5)
    try:
        assert sclient.timeout.read == 5.0
        assert sclient.timeout.pool == 20.0
    finally:
        sclient.close()
    assert public_network._DEFAULT_ASYNC_LIMITS.max_connections >= 160
    assert public_network._DEFAULT_SYNC_LIMITS.max_connections >= 96


async def test_warm_global_quotes_keeps_warm_cache_on_pool_timeout(monkeypatch):
    futures_global._quote_cache["quotes"] = [{"symbol": "CL", "price": 71.2}]

    async def fail_quotes(*, force=False, raise_http_errors=False):
        raise httpx.PoolTimeout("pool exhausted")

    async def ok_history(code):
        return [{"date": "2026-12-15", "close": 71.2}]

    monkeypatch.setattr(futures_global, "refresh_global_quotes", fail_quotes)
    monkeypatch.setattr(futures_global, "get_global_history", ok_history)
    try:
        ok = await futures_workspace._warm_global_quotes()
        assert ok is True
    finally:
        futures_global._quote_cache.clear()


async def test_dragon_tiger_seats_degrades_gracefully_instead_of_500(monkeypatch):
    dragon_tiger._SEAT_CACHE.clear()

    def failing_client(**_kwargs):
        def handler(_req):
            raise httpx.PoolTimeout("pool busy")

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dragon_tiger.public_network, "async_client", failing_client)
    res = await dragon_tiger.fetch_ashare_stock_seats("000530", "2026-12-11")
    assert res["ok"] is False
    assert res["degraded"] is True
    assert res["buy_seats"] == []
    assert res["sell_seats"] == []
    assert res["ticker"] == "000530"


async def test_institutional_refresh_first_retry_30m_then_exponential_backoff(monkeypatch):
    clock = [datetime(2027, 2, 1, 10, 0, tzinfo=inst_refresh.datetime.now().astimezone().tzinfo)]

    async def fail_collect(_pub, _now):
        raise httpx.HTTPStatusError(
            "forbidden",
            request=httpx.Request("GET", "https://example.com"),
            response=httpx.Response(403),
        )

    inst_refresh._CONSECUTIVE_FAILURES.clear()
    monkeypatch.setattr(inst_sources, "collect", fail_collect)
    monkeypatch.setattr(inst_refresh, "_now", lambda: clock[0])

    # 1st failure retains exact 30m RETRY window
    assert await inst_refresh._refresh_one("east_asia") is False
    with database.get_db() as db:
        nb1 = datetime.fromisoformat(
            db.execute(
                "SELECT not_before FROM futures_institutional_refresh WHERE publisher='east_asia'"
            ).fetchone()[0]
        )
    assert abs((nb1 - clock[0]) - timedelta(minutes=30)) < timedelta(seconds=1)

    # Advance 31m -> 2nd consecutive failure backs off >= 60m
    clock[0] += timedelta(minutes=31)
    assert await inst_refresh._refresh_one("east_asia") is False
    with database.get_db() as db:
        nb2 = datetime.fromisoformat(
            db.execute(
                "SELECT not_before FROM futures_institutional_refresh WHERE publisher='east_asia'"
            ).fetchone()[0]
        )
    assert (nb2 - clock[0]) >= timedelta(minutes=59)


async def test_team_engine_emits_cards_meta_and_text_first_persistence(client, ops_headers, monkeypatch):
    monkeypatch.setattr(config, "TEAM_ENGINE_URL", "http://team-engine.internal")
    monkeypatch.setattr(config, "TEAM_ENGINE_SECRET", TEAM_SECRET)
    create_user("vip_remed_u", hash_password("StrongPass!123"))
    cookies = {"token": create_session("vip_remed_u")}

    quota_res = await client.put(
        "/api/admin/users/vip_remed_u/quota",
        headers=ops_headers,
        json={
            "unlimited_quota": True,
            "feature_flags": {"team_advisory": True},
            "team_tier": "vip",
        },
    )
    assert quota_res.status_code == 200

    captured_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/bridge/routing-digest":
            return httpx.Response(200, json={"ok": True, "seat_count": 15, "seats": []})
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        sse = (
            "\n\n".join(
                [
                    'data: {"event":"status","triage_level":"L2_ROUNDTABLE","activity_cn":"投委会多席协同分析中…"}',
                    'data: {"event":"seat_message","triage_level":"L2_ROUNDTABLE","seat":{"seat_id":"commodities","speaker_name_cn":"大宗与跨市策略官·司南","animal_id":"bengal","stance":"bullish","stance_cn":"看涨 · 多头主攻","content_cn":"CU 现货小幅升水。","citations":[]}}',
                    'data: {"event":"done","content":"【大宗与跨市策略官·司南】CU 现货小幅升水。","triage_level":"L2_ROUNDTABLE","team_seats":[{"seat_id":"commodities","speaker_name_cn":"大宗与跨市策略官·司南","animal_id":"bengal","stance":"bullish","stance_cn":"看涨 · 多头主攻","content_cn":"CU 现货小幅升水。","citations":[]}],"team_summary":{"conclusion":"CU 偏强","seat_count":1,"triage_level":"L2_ROUNDTABLE","advisory_only":true},"workbench_actions":[{"action":"open_futures","target":"CU","label":"查看 CU 期限结构与基差"}]}',
                ]
            )
            + "\n\n"
        )
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    monkeypatch.setattr(team_engine, "_CUSTOM_TRANSPORT", httpx.MockTransport(handler))
    conv_res = await client.post(
        "/api/convs",
        cookies=cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={},
    )
    cid = conv_res.json()["id"]
    res = await client.post(
        "/api/agent/chat/stream",
        cookies=cookies,
        headers={"X-Requested-With": "XMLHttpRequest"},
        json={
            "question": "@司南 看一下 CU",
            "conv_id": cid,
            "team_mode": "direct",
            "target_seat": "commodities",
        },
    )
    assert res.status_code == 200
    assert captured_payloads[0]["mode"] == "direct"
    assert captured_payloads[0]["target_seat"] == "commodities"
    frames = [
        json.loads(line[5:].strip())
        for line in res.text.splitlines()
        if line.startswith("data:") and line[5:].strip() not in {"", "[DONE]"}
    ]
    assert any(
        f.get("agent", {}).get("triage_level") == "L2_ROUNDTABLE"
        and isinstance(f.get("team_meta"), dict)
        and len(f.get("seat_cards") or []) == 1
        for f in frames
    )
    saved = (await client.get(f"/api/convs/{cid}", cookies=cookies)).json()["messages"]
    assistant_raw = next(m["content"] for m in saved if m["role"] == "assistant")
    assert assistant_raw.startswith('{"text":')
    parsed = json.loads(assistant_raw)
    assert len(parsed["seat_cards"]) == 1
    assert parsed["native_agent"]["engine"] == "team-advisory"
    assert parsed["native_agent"]["triage_level"] == "L2_ROUNDTABLE"


def test_copilot_shared_mentions_and_diagnostics_script_error_filter():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js required")
    script = r"""
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const path = require('node:path');
    const vm = require('node:vm');

    const diagnostics = [];
    const listeners = new Map();
    const browser = {
      location: new URL('http://localhost/prism'),
      navigator: { onLine: true },
      document: {
        readyState: 'complete',
        getElementById: () => null,
        addEventListener() {},
        createTreeWalker: () => ({ nextNode: () => null }),
        querySelectorAll: () => [],
      },
      addEventListener(name, fn) {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(fn);
      },
      setTimeout() { return 1; },
      clearTimeout() {},
      setInterval() { return 2; },
      clearInterval() {},
      App: { user: 'tester', _releaseData: { version: 'v0.32.4' } },
      fetch(input, init) {
        if (String(input).includes('/api/diagnostics/client')) {
          diagnostics.push(JSON.parse(init.body));
        }
        return Promise.resolve({ ok: true, status: 204 });
      },
      URL,
    };
    browser.window = browser;
    vm.createContext(browser);
    vm.runInContext(fs.readFileSync(path.join('static/js/copilot.shared.js'), 'utf8'), browser);
    vm.runInContext(fs.readFileSync(path.join('static/js/app.diagnostics.js'), 'utf8'), browser);
    browser.PrismDiagnostics.init();

    const shared = browser.PrismCopilotShared;
    const hit = shared.extractAtMention('分析一下 @司', 7);
    assert.equal(hit.query, '司');
    assert.equal(hit.start, 5);
    assert.equal(hit.end, 7);
    const vipSeats = shared.filterTeamMentions('', { enabled: true, tier: 'studio_vip' });
    assert.ok(vipSeats.some(s => s.mention === '@投委会'));
    assert.ok(!vipSeats.some(s => s.mention === '@追风'));
    const ownerSeats = shared.filterTeamMentions('', { enabled: true, tier: 'studio_owner' });
    assert.ok(ownerSeats.some(s => s.mention === '@追风'));
    const applied = shared.applyTeamMention('看下 @', 4, '@投委会');
    assert.equal(applied.value, '看下 @投委会 ');

    const route1 = shared.resolveQuestionTargetSeat('@司南 看铜', 'gemini-3.8-flash', { enabled: true, tier: 'studio_vip' }, 'gemini-3.8-flash');
    assert.equal(route1.isTeam, true);
    assert.equal(route1.targetSeat, 'commodities');

    const route2 = shared.resolveQuestionTargetSeat('直接看铜', 'gemini-3.8-flash', { enabled: true, tier: 'studio_vip' }, 'gemini-3.8-flash');
    assert.equal(route2.isTeam, false);
    assert.equal(route2.modelId, 'gemini-3.8-flash');

    // Cross-origin opaque Script error. and browser extension errors must be ignored
    for (const fn of listeners.get('error') || []) {
      fn({ message: 'Script error.', filename: '', lineno: 0, colno: 0 });
      fn({ message: 'Ext fail', filename: 'chrome-extension://abc/content.js', lineno: 1, colno: 2 });
      fn({ message: 'Real UI bug', filename: 'http://localhost/static/js/app.chat.js?v=246', lineno: 10, colno: 4 });
    }
    assert.equal(diagnostics.length, 1);
    assert.equal(diagnostics[0].message, 'Real UI bug');
    """
    subprocess.run(
        [node, "-e", script],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=20,
    )
