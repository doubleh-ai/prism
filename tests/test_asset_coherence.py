"""Reject mixed cached assets when independently verified UI fixes are integrated."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest


def test_runtime_shell_login_and_diagnostics_share_asset_generation():
    root = Path(__file__).resolve().parent.parent
    shell = (root / "templates/app.html").read_text()
    versions = re.findall(r'(?:src|href)="/static/[^"?]+\?v=([^"#]+)(?:#[^"]*)?"', shell)
    assert versions and len(set(versions)) == 1, "Mixed UI generations can revive retired entry points"
    version = versions[0]
    core = (root / "static/js/app.core.js").read_text()
    sw = (root / "static/sw.js").read_text()
    login = (root / "templates/login.html").read_text()
    assert re.search(r"_clientAssetVersion: '([^']+)'", core).group(1) == version
    assert re.search(r"CACHE_NAME\s*=\s*'prism-(?:shell|workbench)-v(\d+)'", sw).group(1) == version
    assert f"path + '?v={version}'" in sw
    assert f"app.css?v={version}" in login
    for name in ("futures", "partials/futures-journal"):
        markup = (root / f"templates/{name}.html").read_text()
        assert set(re.findall(r'/static/[^"?]+\?v=([^"#]+)', markup)) == {version}, name


def test_worker_upgrade_preserves_other_products_caches():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    subprocess.run([node, str(Path(__file__).with_name("service_worker_cache.cjs"))], check=True, timeout=15)


def test_platform_guide_tours_glossary_and_counts_stay_synchronized():
    """Guard against stale variety/workspace counts, broken `?` tours, manual drift, or missing hover glossary."""
    from server.futures_global import GLOBAL_BENCHMARKS
    from server.futures_workspace import UNIVERSE
    from server.platform_guide import CHAPTERS, lookup_platform_guide

    root = Path(__file__).resolve().parent.parent
    dom_n = len(UNIVERSE)
    glb_n = len(GLOBAL_BENCHMARKS)

    # 1. Zero stale 46-variety or 7-day institutional copy across UI, manual, and README
    stale_re = re.compile(
        r"(?:/\s*46\s*个活跃品种|\b46\s*个?(?:活跃|主力)?品种|46\s*品种期货|近\s*7\s*日收录的公开研报)"
    )
    for p in [
        *sorted((root / "static/js").rglob("*.js")),
        *sorted((root / "templates").rglob("*.html")),
        root / "server/platform_guide.py",
        root / "README.md",
        root / "docs/CAPABILITY_STATUS.md",
    ]:
        hit = stale_re.search(p.read_text("utf-8"))
        assert not hit, f"Stale copy '{hit.group(0)}' found in {p.relative_to(root)}"

    # 2. Agent platform_guide.py counts, valid URLs, and routing
    overview = CHAPTERS["overview"]
    assert "七大核心工作区" in overview["summary"]
    numbered_sections = re.findall(r"^([0-9]+)\. ", "\n".join(overview["sections"]), re.MULTILINE)
    assert numbered_sections == list("1234567")
    assert str(dom_n) in CHAPTERS["futures_global"]["summary"]
    assert str(glb_n) in CHAPTERS["futures_global"]["summary"]
    valid_modes = {
        "market",
        "lhb",
        "radar",
        "intel",
        "reports",
        "screener",
        "indicators",
        "library",
    }
    blob = str(CHAPTERS)
    for m_param in re.findall(r"/prism\?mode=([a-z0-9_]+)", blob):
        assert m_param in valid_modes, f"Invalid mode '{m_param}' in platform_guide.py"
    assert "lhb_board" in lookup_platform_guide(query="盘后龙虎榜怎么看")["matched_topics"]
    assert "screener_indicators" in lookup_platform_guide(query="指标实验室在哪里")["matched_topics"]
    for query in ("如何查看防雷日历", "ETF份额净申购底背离", "估值分位和股息率"):
        assert lookup_platform_guide(query=query)["matched_topics"][0] == "market_kline"
    assert lookup_platform_guide(query="细分产业链中盘弹性标的")["matched_topics"][0] == "futures_global"

    # 3. Guided tours (`app.tour.js` + `futures.js`) and Hover Glossary (`app.radar.js`)
    tour_js = (root / "static/js/app.tour.js").read_text("utf-8")
    assert set(re.findall(r"^    ([a-z]+): \[", tour_js, re.MULTILINE)) == valid_modes - {"library"}
    futures_js = (root / "static/js/futures.js").read_text("utf-8")
    assert "七大工作区" in tour_js and "七大工作区" in futures_js
    assert "OVERVIEW_TOUR_STEPS" in futures_js and "DETAIL_TOUR_STEPS" in futures_js
    assert "radar.total_products" in futures_js
    radar_js = (root / "static/js/app.radar.js").read_text("utf-8")
    for term in (
        "龙虎榜净额",
        "机构专用",
        "折合实物量",
        "进口平价",
        "MACD 趋势动能 (12,26,9)",
        "限售解禁",
        "份额净申赎",
        "聪明钱底背离",
        "五年估值分位",
        "股息率TTM",
    ):
        assert f"'{term}'" in radar_js, f"Missing hover glossary term '{term}' in app.radar.js"
