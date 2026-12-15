"""DOU-51 tests: shared Copilot module, multi-seat team card rendering, and modular CSS split."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def test_modular_css_and_shared_js_are_mounted_and_balanced():
    app_html = Path("templates/app.html").read_text(encoding="utf-8")
    futures_html = Path("templates/futures.html").read_text(encoding="utf-8")
    sw_js = Path("static/sw.js").read_text(encoding="utf-8")

    css_files = (
        "copilot.css",
        "workspace-radar-intel.css",
        "workspace-surfaces.css",
        "copilot-team.css",
    )
    for name in css_files:
        css_path = Path("static/css") / name
        assert css_path.is_file()
        text = css_path.read_text(encoding="utf-8")
        assert text.count("{") == text.count("}"), name
        assert f"/static/css/{name}?v=" in app_html
        assert f"/static/css/{name}?v=" in futures_html
        assert f"'/static/css/{name}'" in sw_js

    shared_js = Path("static/js/copilot.shared.js")
    assert shared_js.is_file()
    assert "/static/js/copilot.shared.js?v=" in app_html
    assert "/static/js/copilot.shared.js?v=" in futures_html
    assert "'/static/js/copilot.shared.js'" in sw_js
    assert (
        app_html.index("copilot.shared.js") < app_html.index("app.chat.js") < app_html.index("app.copilot.js")
    )
    assert futures_html.index("copilot.shared.js") < futures_html.index("futures-copilot.js")


def test_copilot_shared_renders_team_cards_and_accepts_engines():
    script = """
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const vm = require('node:vm');

    const ctx = { console };
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync('static/js/copilot.shared.js', 'utf8'), ctx);
    const shared = ctx.PrismCopilotShared;

    assert.equal(shared.isAcceptedEngine('prism-native'), true);
    assert.equal(shared.isAcceptedEngine('team-advisory'), true);
    assert.equal(shared.isAcceptedEngine('team-owner'), true);
    assert.equal(shared.isAcceptedEngine('unknown-engine'), false);

    const badge = shared.renderTeamHeaderBadge('team-advisory', 'L2_ROUNDTABLE');
    assert.ok(badge.includes('copilot-engine-badge is-vip'));
    assert.ok(badge.includes('L2 圆桌讨论'));
    const solo = shared.renderTeamBanner({ triage_level: 'L1_DUAL', seats: ['commodities'] }, 'team-advisory');
    assert.ok(solo.includes('1 席参与') && !solo.includes('双席'));
    assert.ok(solo.includes('隔离内部账户'));

    const banner = shared.renderTeamBanner(
      { triage_level: 'L1_DUAL', reason_cn: '期货与宏观双席复核', seats: ['commodities', 'analyst'] },
      'team-advisory'
    );
    assert.ok(banner.includes('team-triage-banner'));
    assert.ok(banner.includes('仅使用本会话上下文，隔离内部账户'));

    const cards = shared.renderTeamSeatCards([
      { seat_id: 'commodities', speaker_name_cn: '司南', seat_title_cn: '大宗与跨市策略官', stance: 'bullish', summary_cn: '基差走强支撑近月。' },
      { seat_id: 'cro', speaker_name_cn: '黑豹', seat_title_cn: '红队风控官', stance: 'cautious', summary_cn: '警惕高波动回撤。' }
    ]);
    assert.ok(cards.includes('team-seat-grid'));
    assert.ok(cards.includes('司南'));
    assert.ok(cards.includes('is-cautious'));

    const actions = shared.renderWorkbenchActionBar([
      { action: 'open_stock', target: '600519', label: '查看贵州茅台' }
    ]);
    assert.ok(actions.includes('data-wb-action="open_stock"'));
    assert.ok(actions.includes('data-wb-target="600519"'));
    console.log(JSON.stringify({ ok: true }));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout.strip())["ok"] is True
