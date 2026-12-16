"""Industry chain graph API — query, search, geo-distribution.

Phase 6: Each astock analysis can feed new nodes/edges into the graph,
building a global industry knowledge map over time.
"""

import json
import re

from fastapi import APIRouter, HTTPException, Request

from .auth import require_auth
from .database import get_db
from .industry_context import build_industry_context

router = APIRouter(prefix="/api/industry")


@router.get("/research")
async def research_evidence(request: Request, q: str = "", before: int | None = None, limit: int = 20):
    from .industry_research import evidence_graph

    return evidence_graph(require_auth(request), query=q, before=before, limit=limit)


def _slug(name: str) -> str:
    """Normalise a name into a stable node ID."""
    return re.sub(r"[^a-z0-9-]", "-", name.strip().lower())[:80]


def _category_stats(db) -> list[dict]:
    """Return enriched per-chain stats for navigation and overview cards."""
    rows = [
        dict(r)
        for r in db.execute(
            """
        SELECT
            category,
            COUNT(*) AS node_count,
            COUNT(DISTINCT country) AS country_count,
            COUNT(DISTINCT NULLIF(source_ticker, '')) AS ticker_count,
            ROUND(AVG(confidence), 3) AS avg_confidence,
            SUM(CASE WHEN tier = 0 THEN 1 ELSE 0 END) AS upstream_count,
            SUM(CASE WHEN tier = 1 THEN 1 ELSE 0 END) AS midstream_count,
            SUM(CASE WHEN tier = 2 THEN 1 ELSE 0 END) AS downstream_count,
            MAX(COALESCE(market_share, 0)) AS max_market_share
        FROM industry_nodes
        GROUP BY category
        ORDER BY node_count DESC, category ASC
        """
        ).fetchall()
    ]
    edge_counts = {
        r["category"]: r["edge_count"]
        for r in db.execute(
            """
            SELECT s.category AS category, COUNT(*) AS edge_count
            FROM industry_edges e
            JOIN industry_nodes s ON e.source_node_id = s.id
            GROUP BY s.category
            """
        ).fetchall()
    }
    from .futures_equity_bridge import INDUSTRY_TO_FUTURES

    for row in rows:
        cat = row["category"]
        row["edge_count"] = edge_counts.get(cat, 0)
        row["linked_futures"] = INDUSTRY_TO_FUTURES.get(cat, [])
        row["top_nodes"] = [
            dict(r)
            for r in db.execute(
                """
            SELECT id, name, source_ticker, tier, country, description,
                   market_share, confidence
            FROM industry_nodes
            WHERE category = ?
            ORDER BY tier ASC, name ASC
            LIMIT 4
            """,
                [cat],
            ).fetchall()
        ]
    return rows


def _research_view(value):
    """Legacy seed confidence and links are background, not verified evidence."""
    if isinstance(value, list):
        return [_research_view(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: _research_view(item) for key, item in value.items()}
    if "avg_confidence" in out:
        out["avg_confidence"] = None
    if "max_market_share" in out:
        out["max_market_share"] = None
    if "confidence" in out:
        out["confidence"] = None
        out["evidence_status"] = "unverified_background" if out.get("source_date") == "seed" else "unverified"
    if "market_share" in out:
        # This legacy field lacks period, denominator and source references.
        out["market_share"] = None
    if out.get("evidence") == "seed" or out.get("source_date") == "seed":
        out["evidence_status"] = "unverified_background"
        if "relation" in out:
            out["relation"] = "background_link"
    return out


@router.get("/graph")
async def graph(
    ticker: str = "",
    category: str = "",
    country: str = "",
    q: str = "",
    depth: int = 2,
    min_confidence: float = 0.2,
):
    """Filter a graph and expand explicit roots without dangling edges."""
    if not 0 <= depth <= 4 or not 0 <= min_confidence <= 1:
        raise HTTPException(400, "invalid graph bounds")
    wheres = ["1=1"]
    params = []
    if category:
        wheres.append("category = ?")
        params.append(category)
    if country:
        wheres.append("country = ?")
        params.append(country.upper())
    with get_db() as db:
        pool = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM industry_nodes WHERE " + " AND ".join(wheres) + " ORDER BY tier, name", params
            ).fetchall()
        ]
        all_edges = [
            dict(row)
            for row in db.execute(
                "SELECT e.*, s.name AS source_name, t.name AS target_name FROM industry_edges e "
                "JOIN industry_nodes s ON e.source_node_id=s.id "
                "JOIN industry_nodes t ON e.target_node_id=t.id ORDER BY e.id"
            ).fetchall()
        ]
    candidates = {node["id"]: node for node in pool}
    roots = pool
    if ticker:
        roots = [node for node in roots if node.get("source_ticker") == ticker]
    if q:
        query = q.casefold()
        roots = [
            node
            for node in roots
            if any(
                query in str(node.get(key) or "").casefold()
                for key in ("name", "description", "category", "source_ticker")
            )
        ]
    selected = {node["id"] for node in roots}
    if ticker or q:
        frontier = set(selected)
        for _ in range(depth):
            adjacent = set()
            for edge in all_edges:
                source, target = edge["source_node_id"], edge["target_node_id"]
                if source in frontier and target in candidates:
                    adjacent.add(target)
                if target in frontier and source in candidates:
                    adjacent.add(source)
            frontier = adjacent - selected
            selected.update(frontier)
            if not frontier:
                break
    nodes = [node for node in pool if node["id"] in selected]
    edges = [
        edge
        for edge in all_edges
        if edge["source_node_id"] in selected and edge["target_node_id"] in selected
    ]
    return _research_view(
        {
            "nodes": nodes,
            "edges": edges,
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "summary": {
                "category": category,
                "country": country,
                "ticker": ticker,
                "node_count": len(nodes),
                "edge_count": len(edges),
                "country_count": len({node.get("country") for node in nodes if node.get("country")}),
                "ticker_count": len(
                    {node.get("source_ticker") for node in nodes if node.get("source_ticker")}
                ),
            },
            "evidence_status": "background_requires_verification",
            "confidence_filter_applied": False,
        }
    )


@router.get("/overview")
async def overview():
    """Aggregated industry-map overview for the research workbench."""
    with get_db() as db:
        totals = dict(
            db.execute(
                """
            SELECT
                COUNT(DISTINCT category) AS industry_count,
                COUNT(*) AS node_count,
                COUNT(DISTINCT country) AS country_count,
                COUNT(DISTINCT NULLIF(source_ticker, '')) AS ticker_count,
                ROUND(AVG(confidence), 3) AS avg_confidence
            FROM industry_nodes
            """
            ).fetchone()
        )
        edge_total = db.execute("SELECT COUNT(*) AS cnt FROM industry_edges").fetchone()["cnt"]
        totals["edge_count"] = edge_total
        categories = _category_stats(db)
        countries = [
            dict(r)
            for r in db.execute(
                """
            SELECT
                country,
                COUNT(*) AS node_count,
                COUNT(DISTINCT category) AS industry_count,
                COUNT(DISTINCT NULLIF(source_ticker, '')) AS ticker_count
            FROM industry_nodes
            WHERE country IS NOT NULL AND country != ''
            GROUP BY country
            ORDER BY node_count DESC, country ASC
            """
            ).fetchall()
        ]
        nodes = [
            dict(r)
            for r in db.execute(
                """
            WITH deg AS (
                SELECT id, SUM(cnt) AS degree FROM (
                    SELECT source_node_id AS id, COUNT(*) AS cnt
                    FROM industry_edges GROUP BY source_node_id
                    UNION ALL
                    SELECT target_node_id AS id, COUNT(*) AS cnt
                    FROM industry_edges GROUP BY target_node_id
                )
                GROUP BY id
            )
            SELECT n.*, COALESCE(deg.degree, 0) AS degree
            FROM industry_nodes n
            LEFT JOIN deg ON deg.id = n.id
            ORDER BY COALESCE(deg.degree, 0) DESC, n.name ASC
            LIMIT 18
            """
            ).fetchall()
        ]
    return _research_view(
        {
            "totals": totals,
            "categories": categories,
            "countries": countries,
            "key_nodes": nodes,
        }
    )


@router.get("/context")
async def live_context(request: Request):
    """Return the current user's live signals from other Prism features."""
    username = require_auth(request)
    return build_industry_context(username)


@router.get("/geo")
async def geo():
    """Return geo-region data for world-map rendering."""
    with get_db() as db:
        regions = [
            dict(r)
            for r in db.execute("SELECT * FROM geo_regions ORDER BY continent, country_name").fetchall()
        ]
    # Attach node counts per country
    with get_db() as db:
        counts = {}
        for r in db.execute(
            "SELECT country, COUNT(*) AS cnt FROM industry_nodes WHERE country IS NOT NULL GROUP BY country"
        ).fetchall():
            counts[r["country"]] = r["cnt"]
    for reg in regions:
        reg["node_count"] = counts.get(reg["country_code"], 0)
        try:
            reg["key_industries"] = json.loads(reg["key_industries"])
        except Exception:
            reg["key_industries"] = []
    return {"regions": regions}


@router.get("/search")
async def search(q: str = "", limit: int = 20):
    """Full-text search on industry node names, tickers, categories and roles."""
    if not q:
        return {"results": []}
    q = q.strip()
    limit = max(1, min(100, limit))
    if len(q) > 40:
        q = q[:40]
    with get_db() as db:
        rows = [
            dict(r)
            for r in db.execute(
                """
            SELECT * FROM industry_nodes
            WHERE name LIKE ?
               OR description LIKE ?
               OR category LIKE ?
               OR source_ticker LIKE ?
            ORDER BY
                CASE
                    WHEN source_ticker = ? THEN 0
                    WHEN source_ticker LIKE ? THEN 1
                    WHEN name LIKE ? THEN 2
                    ELSE 3
                END,
                name ASC
            LIMIT ?
            """,
                [f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%", q, f"{q}%", f"{q}%", limit],
            ).fetchall()
        ]
    return _research_view({"results": rows})


@router.get("/ticker/{ticker}/chain")
async def ticker_chain(ticker: str, depth: int = 3):
    """Return bounded background paths, without asserting commercial relations."""
    result = await graph(ticker=ticker, depth=depth, min_confidence=0)
    return {**result, "ticker": ticker, "depth": depth}


@router.get("/categories")
async def categories():
    """Distinct industry chains with node counts — populates the sidebar list."""
    with get_db() as db:
        rows = _category_stats(db)
    return _research_view({"categories": rows})


@router.get("/node/{node_id}")
async def node_detail(node_id: str):
    """A node plus its upstream suppliers and downstream customers (detail drawer)."""
    with get_db() as db:
        row = db.execute("SELECT * FROM industry_nodes WHERE id=?", [node_id]).fetchone()
        if not row:
            raise HTTPException(404, "节点不存在")
        node = dict(row)
        upstream = [
            dict(r)
            for r in db.execute(
                "SELECT n.*, e.relation FROM industry_edges e "
                "JOIN industry_nodes n ON e.source_node_id = n.id "
                "WHERE e.target_node_id = ?",
                [node_id],
            ).fetchall()
        ]
        downstream = [
            dict(r)
            for r in db.execute(
                "SELECT n.*, e.relation FROM industry_edges e "
                "JOIN industry_nodes n ON e.target_node_id = n.id "
                "WHERE e.source_node_id = ?",
                [node_id],
            ).fetchall()
        ]
    return _research_view({"node": node, "upstream": upstream, "downstream": downstream})


@router.post("/seed")
async def reseed(request: Request):
    """Reload curated seed chains via the authenticated operations gateway only."""
    from .auth import require_admin
    from .industry_seed import seed_all

    require_admin(request)
    with get_db() as db:
        db.execute("DELETE FROM industry_edges WHERE evidence = 'seed'")
        db.execute("DELETE FROM industry_nodes WHERE source_date = 'seed'")
        seed_all(db)
    return {"ok": True}


_NAME_CATEGORY_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    ("AI算力与服务器", 1, re.compile(r"信息|算力|通信|光迅|网络|软件|数据|云|互联|智能|智算|服务器|光电")),
    ("半导体", 1, re.compile(r"微电|半导|集成|芯片|芯|硅|存储|华创|封测|电子材料")),
    ("消费电子与智能硬件", 1, re.compile(r"精密|声学|光学|显示|触控|终端|科技|数码")),
    ("锂电池", 1, re.compile(r"锂|电池|正极|负极|隔膜|电解|储能|新能")),
    ("光伏", 1, re.compile(r"光伏|硅料|太阳能|组件|逆变")),
    ("电网设备与算力电力", 1, re.compile(r"电气|电网|电缆|特高压|变压器|开关|继电")),
    ("人形机器人与精密制造", 1, re.compile(r"机器人|传动|减速|伺服|数控|轴承|机械|自动化|智造|装备")),
    ("家电与出海智造", 1, re.compile(r"电器|智家|空调|照明|家居|厨电")),
    ("医药生物与创新器械", 1, re.compile(r"药|生物|医疗|医药|健康|诊断|器械|眼科|疫苗")),
    ("贵金属", 0, re.compile(r"黄金|银业|贵金属")),
    ("有色金属", 0, re.compile(r"铜|铝|矿业|有色|钨|钼|锡|镍|钴|锌|稀土")),
    ("煤炭电力与高股息能源", 0, re.compile(r"煤|神华|电力|水电|火电|核电|能源")),
    ("能源化工", 1, re.compile(r"石化|石油|化工|化学|新材|化纤|轮胎|塑|氨纶")),
    ("黑色冶炼", 1, re.compile(r"钢铁|特钢|铁矿|焦化|冶金")),
    ("建材氯碱", 1, re.compile(r"玻璃|纯碱|水泥|建材|防水|涂料|管业")),
    ("农牧饲渔", 1, re.compile(r"牧|农|种业|饲料|粮|食品|乳|肉")),
    ("白酒", 1, re.compile(r"茅台|五粮|老窖|汾酒|酒|酿")),
    ("航运港口", 1, re.compile(r"海控|航运|轮船|港口|海运|物流|外运")),
)


def _infer_category_from_name(name: str) -> tuple[str, int]:
    for cat, default_tier, pat in _NAME_CATEGORY_RULES:
        if pat.search(name or ""):
            return cat, default_tier
    return "AI算力与服务器", 1


def _build_stock_radar_sync(owner: str, raw_ticker: str) -> dict:
    from .futures_equity_bridge import INDUSTRY_TO_FUTURES
    from .industry_deep import (
        compute_60d_chain_correlations,
        fetch_f10_business_profile,
        get_cached_deep_chain,
        infer_chain_from_em_industry,
    )
    from .industry_research import evidence_graph
    from .industry_seed import CHAINS, seed_all
    from .private_agent import fetch_fast_quotes

    m = re.match(r"^(?:sh|sz|bj)?(\d{6})(?:\.(?:sh|sz|bj))?$", raw_ticker.strip(), re.I)
    clean_code = m.group(1) if m else raw_ticker.strip().upper()

    with get_db() as db:
        cat_cnt = db.execute("SELECT COUNT(DISTINCT category) FROM industry_nodes").fetchone()[0]
        if int(cat_cnt or 0) < len(CHAINS):
            seed_all(db)
        all_nodes = [
            dict(r) for r in db.execute("SELECT * FROM industry_nodes ORDER BY tier, name").fetchall()
        ]
        all_edges = [dict(r) for r in db.execute("SELECT * FROM industry_edges ORDER BY id").fetchall()]

    self_node = next((n for n in all_nodes if n.get("source_ticker") == clean_code), None)
    initial_q = fetch_fast_quotes([clean_code])
    self_quote = initial_q.get(clean_code) or {}
    stock_name = str(self_quote.get("name") or (self_node.get("name") if self_node else "") or clean_code)
    f10_profile = fetch_f10_business_profile(clean_code)

    if self_node:
        match_kind = "curated"
        category = str(self_node.get("category") or "")
        self_tier = int(self_node.get("tier") if self_node.get("tier") is not None else 1)
        self_role = str(self_node.get("description") or "")
        self_id = self_node["id"]
    else:
        match_kind = "inferred"
        em_match = infer_chain_from_em_industry(
            str(f10_profile.get("em_industry") or ""),
            list(f10_profile.get("chain_themes") or []),
            stock_name,
        )
        if em_match:
            category, self_tier = em_match
            self_role = str(f10_profile.get("em_industry") or "基于财报主营行业自动匹配同链上下游")
        else:
            category, self_tier = _infer_category_from_name(stock_name)
            self_role = "基于主营赛道自动匹配同链上下游参照"
        self_id = ""

    cat_nodes = [n for n in all_nodes if n.get("category") == category]
    node_by_id = {n["id"]: n for n in cat_nodes}
    direct_up_ids = {
        e["source_node_id"]
        for e in all_edges
        if e["target_node_id"] == self_id and e["source_node_id"] in node_by_id
    }
    direct_down_ids = {
        e["target_node_id"]
        for e in all_edges
        if e["source_node_id"] == self_id and e["target_node_id"] in node_by_id
    }

    upstream_raw = [
        n
        for n in cat_nodes
        if n["id"] != self_id and (n["id"] in direct_up_ids or int(n.get("tier") or 0) < self_tier)
    ]
    upstream_raw.sort(key=lambda n: (0 if n["id"] in direct_up_ids else 1, int(n.get("tier") or 0)))

    peers_raw = [
        n
        for n in cat_nodes
        if n["id"] != self_id
        and n.get("source_ticker") != clean_code
        and int(n.get("tier") if n.get("tier") is not None else 1) == self_tier
        and n["id"] not in direct_up_ids
        and n["id"] not in direct_down_ids
    ]

    downstream_raw = [
        n
        for n in cat_nodes
        if n["id"] != self_id and (n["id"] in direct_down_ids or int(n.get("tier") or 0) > self_tier)
    ]
    downstream_raw.sort(key=lambda n: (0 if n["id"] in direct_down_ids else 1, int(n.get("tier") or 0)))

    futs_def = INDUSTRY_TO_FUTURES.get(category, [])
    eq_codes = [
        str(n["source_ticker"])
        for bucket in (upstream_raw[:4], peers_raw[:4], downstream_raw[:4])
        for n in bucket
        if n.get("source_ticker") and re.fullmatch(r"\d{6}", str(n["source_ticker"]))
    ]
    fut_codes = [str(f["symbol"]).upper() for f in futs_def[:4] if f.get("symbol")]
    batch_quotes = fetch_fast_quotes(list(dict.fromkeys([clean_code, *eq_codes, *fut_codes])))
    sq = batch_quotes.get(clean_code) or self_quote
    corr_info = compute_60d_chain_correlations(clean_code, eq_codes)
    corr_by_tk = corr_info.get("by_ticker") or {}

    def _fmt_stage(items: list[dict], direct_set: set[str]) -> list[dict]:
        out = []
        for n in items[:4]:
            tk = str(n.get("source_ticker") or "")
            q = batch_quotes.get(tk) if tk else None
            cmeta = corr_by_tk.get(tk) or {}
            out.append(
                {
                    "name": n.get("name") or tk,
                    "ticker": tk if re.fullmatch(r"\d{6}", tk) else "",
                    "role": n.get("description") or "",
                    "country": n.get("country") or "CN",
                    "direct": n["id"] in direct_set,
                    "price": q.get("price") if q else None,
                    "change_pct": q.get("change_pct") if q else None,
                    "corr_60d": cmeta.get("corr_60d"),
                    "leads_self": bool(cmeta.get("leads_self")),
                }
            )
        return out

    up_list = _fmt_stage(upstream_raw, direct_up_ids)
    peer_list = _fmt_stage(peers_raw, set())
    down_list = _fmt_stage(downstream_raw, direct_down_ids)

    def _avg_pct(rows: list[dict]) -> float | None:
        vals = [float(r["change_pct"]) for r in rows if isinstance(r.get("change_pct"), (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else None

    self_pct = float(sq["change_pct"]) if isinstance(sq.get("change_pct"), (int, float)) else None
    up_avg = _avg_pct(up_list)
    peer_avg = _avg_pct(peer_list)
    down_avg = _avg_pct(down_list)

    verdict_tag = "链内同步运行"
    verdict_tone = "sync"
    verdict_summary = "上下游与同赛道标的涨跌节奏整体一致，可结合量能与技术分位择机应对。"
    if self_pct is not None and peer_avg is not None and self_pct - peer_avg >= 2.4:
        verdict_tag = "板块领涨先锋"
        verdict_tone = "lead"
        verdict_summary = (
            f"本股 ({self_pct:+.2f}%) 显著强于同业均值 ({peer_avg:+.2f}%)，具备日内资金主攻辨识度。"
        )
    elif self_pct is not None and up_avg is not None and up_avg >= 1.8 and self_pct <= 0.6:
        verdict_tag = "上游先行异动 · 滞涨差"
        verdict_tone = "lag_opportunity"
        verdict_summary = f"上游供给端均值 ({up_avg:+.2f}%) 已率先走强而本股 ({self_pct:+.2f}%) 尚未跟随，留意景气传导补涨或成本挤压。"
    elif self_pct is not None and peer_avg is not None and peer_avg >= 1.8 and (peer_avg - self_pct) >= 1.8:
        verdict_tag = "同业走强 · 存在补涨差"
        verdict_tone = "lag_opportunity"
        verdict_summary = f"同赛道对标均值 ({peer_avg:+.2f}%) 表现活跃，本股 ({self_pct:+.2f}%) 弹性暂落后，可做对比叠图观察。"
    elif self_pct is not None and peer_avg is not None and self_pct <= -2.0 and peer_avg >= 0.3:
        verdict_tag = "逆板块走弱 · 排查分化"
        verdict_tone = "divergent_weak"
        verdict_summary = f"同业均值 ({peer_avg:+.2f}%) 偏稳但本股 ({self_pct:+.2f}%) 独立承压，谨防个股特定筹码或业绩压力。"

    # Commodity anchors with Cost vs Revenue Pass-Through polarity
    is_revenue_commodity = self_tier == 0 or category in {"有色金属", "贵金属", "航运港口"}
    commodities = []
    for f in futs_def[:4]:
        sym = str(f.get("symbol") or "").upper()
        fq = batch_quotes.get(sym) or {}
        fchg = float(fq["change_pct"]) if isinstance(fq.get("change_pct"), (int, float)) else None
        # Special case: SC crude oil for shipping is fuel cost even though EC is revenue
        polarity = (
            "cost_input"
            if (category == "航运港口" and sym == "SC")
            else ("revenue_driver" if is_revenue_commodity else "cost_input")
        )
        polarity_label = "产品顺价锚" if polarity == "revenue_driver" else "原料成本锚"
        impact_tone = "neutral"
        impact_note = "价格平稳"
        if fchg is not None:
            if polarity == "cost_input":
                if fchg <= -0.8:
                    impact_tone = "favorable"
                    impact_note = "原料回调·成本缓和"
                elif fchg >= 1.5:
                    impact_tone = "pressure"
                    impact_note = "原料走高·关注顺价"
            else:
                if fchg >= 0.8:
                    impact_tone = "favorable"
                    impact_note = "商品走强·顺价增厚"
                elif fchg <= -1.2:
                    impact_tone = "pressure"
                    impact_note = "商品回调·价格承压"
        commodities.append(
            {
                "symbol": sym,
                "name": f.get("name") or sym,
                "role": f.get("role") or "",
                "polarity": polarity,
                "polarity_label": polarity_label,
                "price": fq.get("price"),
                "change_pct": fchg,
                "impact_tone": impact_tone,
                "impact_note": impact_note,
            }
        )

    # Include any user-discovered evidence relations for this ticker
    discovered = []
    try:
        ev = evidence_graph(owner, query=clean_code, limit=4)
        for rel in (ev.get("edges") or ev.get("relations") or [])[:4]:
            src = rel.get("source_name") or rel.get("from_entity") or ""
            dst = rel.get("target_name") or rel.get("to_entity") or ""
            if src and dst:
                discovered.append(f"{src} → {dst}")
    except Exception:
        pass

    tier_map = {0: "上游资源/核心件", 1: "中游制造/整机", 2: "下游终端/运营"}
    return {
        "ticker": clean_code,
        "name": stock_name,
        "category": category,
        "match_kind": match_kind,
        "tier": self_tier,
        "tier_label": tier_map.get(self_tier, "链内核心环节"),
        "role": self_role,
        "self_change_pct": self_pct,
        "resonance": {
            "tag": verdict_tag,
            "tone": verdict_tone,
            "summary": verdict_summary,
            "upstream_avg_pct": up_avg,
            "peer_avg_pct": peer_avg,
            "downstream_avg_pct": down_avg,
        },
        "stages": {
            "upstream": up_list,
            "peers": peer_list,
            "downstream": down_list,
        },
        "commodities": commodities,
        "discovered_relations": discovered,
        "f10_profile": {
            "report_date": f10_profile.get("report_date") or "",
            "em_industry": f10_profile.get("em_industry") or "",
            "products": f10_profile.get("products") or [],
            "avg_gross_margin_pct": f10_profile.get("avg_gross_margin_pct"),
            "overseas_pct": f10_profile.get("overseas_pct"),
            "smile_verdict": f10_profile.get("smile_verdict") or "",
            "smile_tone": f10_profile.get("smile_tone") or "neutral",
            "chain_themes": f10_profile.get("chain_themes") or [],
        },
        "quant_lead_lag": {
            "best_sync_ticker": corr_info.get("best_sync_ticker") or "",
            "best_sync_r": corr_info.get("best_sync_r"),
            "best_lead_ticker": corr_info.get("best_lead_ticker") or "",
            "best_lead_r": corr_info.get("best_lead_r"),
        },
        "deep_chain": get_cached_deep_chain(clean_code),
    }


@router.get("/stock-radar/{ticker}")
async def stock_chain_radar(ticker: str, request: Request):
    """Return 3-stage live supply-chain lead-lag, F10 margin anatomy & commodity pass-through radar."""
    from starlette.concurrency import run_in_threadpool

    owner = require_auth(request)
    if not re.fullmatch(r"[A-Za-z0-9.\-]{1,16}", ticker.strip()):
        raise HTTPException(400, "invalid ticker")
    return await run_in_threadpool(_build_stock_radar_sync, owner, ticker)


@router.post("/stock-radar/{ticker}/deep-mine")
async def stock_chain_deep_mine(ticker: str, request: Request, force: bool = False):
    """Penetrate 2nd-order supply-chain bottlenecks, counterparties & leading indicators for a stock."""
    from starlette.concurrency import run_in_threadpool

    from .auth import verify_csrf
    from .industry_deep import (
        deep_mine_stock_chain,
        fetch_f10_business_profile,
        infer_chain_from_em_industry,
    )
    from .private_agent import fetch_fast_quotes

    owner = require_auth(request)
    verify_csrf(request)
    if not re.fullmatch(r"[A-Za-z0-9.\-]{1,16}", ticker.strip()):
        raise HTTPException(400, "invalid ticker")
    m = re.match(r"^(?:sh|sz|bj)?(\d{6})(?:\.(?:sh|sz|bj))?$", ticker.strip(), re.I)
    clean_code = m.group(1) if m else ticker.strip().upper()
    if not re.fullmatch(r"\d{6}", clean_code):
        raise HTTPException(400, "仅支持 6 位 A 股代码穿透深挖")

    def _run() -> dict:
        with get_db() as db:
            nd = db.execute(
                "SELECT name, category FROM industry_nodes WHERE source_ticker=? LIMIT 1",
                [clean_code],
            ).fetchone()
        q = fetch_fast_quotes([clean_code]).get(clean_code) or {}
        f10 = fetch_f10_business_profile(clean_code)
        sname = str(q.get("name") or (nd["name"] if nd else "") or clean_code)
        cat = str(nd["category"]) if (nd and nd["category"]) else ""
        if not cat:
            em_m = infer_chain_from_em_industry(
                str(f10.get("em_industry") or ""),
                list(f10.get("chain_themes") or []),
                sname,
            )
            cat = em_m[0] if em_m else _infer_category_from_name(sname)[0]
        return deep_mine_stock_chain(clean_code, sname, cat, f10, force=bool(force), owner=owner)

    try:
        deep = await run_in_threadpool(_run)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"深层产业链穿透暂未完成（{type(exc).__name__}）") from None
    return {"ok": True, "ticker": clean_code, "deep_chain": deep}
