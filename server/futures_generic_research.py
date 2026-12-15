"""Question-led observations and date-anchored reviews for non-specialist futures journals."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import futures, futures_basis, futures_evidence, futures_inventory, futures_margins, futures_spread

SHANGHAI = ZoneInfo("Asia/Shanghai")
RULE_VERSION = "ontology-daily-v2"
LEGACY_VERSION = "ontology-daily-v1"
FORBIDDEN_WORDS = ("买入", "卖出", "做多", "做空", "目标价", "止损", "满仓", "加仓", "抄底", "摸顶", "杠杆")
METRICS = {"close_up": "close", "close_down": "close_down", "inventory_down": "inventory_down"}
PAIR_QUERIES = {
    "au_ag_ratio": ("金银比", "金银比"),
    "rb_i_ratio": ("螺矿比", "矿螺|螺矿|铁矿石.*螺纹"),
    "hc_rb_spread": ("卷螺差", "卷螺|热卷.*螺纹"),
    "mto_spread": ("MTO盘面差", "MTO"),
    "fg_sa_margin": ("玻碱原料差", "玻碱|玻璃.*纯碱"),
    "hog_feed_ratio": ("盘面猪料比", "猪料比"),
}
TOPICS = {
    "price": ("收盘与分位", "收盘|趋势|分位|历史位置|历史区间|日线|均线|价格位置"),
    "inventory": ("仓单变化", "仓单"),
    "basis": ("期现基差", "现货|基差|升贴水"),
    "spread": ("期限结构", "近远月|期限结构|跨期|月差"),
}


def presets(symbol: str) -> list[tuple[str, str]]:
    """Advertise only calculations that have a reader for this contract."""
    items = [
        (label, f"{label}处于什么历史分位？")
        for mid, (label, _) in PAIR_QUERIES.items()
        if symbol in futures_margins.SPECS_BY_ID[mid].legs
    ]
    items.append(("收盘与分位", f"{symbol} 最新连续收盘价处于什么历史分位？"))
    if symbol in futures_inventory.COVERED:
        items.append(("仓单变化", f"{symbol} 最近披露的仓单增减如何？"))
    if symbol in futures_basis.BASIS_PRODUCTS and symbol not in futures_basis._MIXED_SPOT_UNITS:
        items.append(("期现基差", f"{symbol} 现货相对主力的基差是多少？"))
    if symbol in futures.futures_parameters.PRODUCTS:
        items.append(("期限结构", f"{symbol} 近远月结算价差是多少？"))
    return items


def _outcome(status, headline, explanation, evidence=None):
    return {"status": status, "headline": headline, "explanation": explanation, "evidence": evidence or []}


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _evidence(label, text, row, observed, local):
    src = row.get("source") or {}
    return {
        "label": label,
        "value": text,
        "data_date": observed,
        "as_of": row.get("collected_at") or row.get("retrieved_at") or local.isoformat(),
        "source_name": src.get("name") or "公开数据",
        "source_url": src.get("url") or "",
    }


def _choice(symbol, choice_id, row, observed, value, unit):
    target = (_day(observed) + timedelta(days=5)).isoformat()
    inv = choice_id == "inventory_down"
    label = futures.PRODUCTS[symbol][0] + ("同口径仓单" if inv else "连续收盘价")
    verb = "高于" if choice_id == "close_up" else "低于"
    baseline = {
        "version": RULE_VERSION,
        "symbol": symbol,
        "metric": METRICS[choice_id],
        "value": value,
        "unit": unit,
        "period": observed,
        "target": target,
        "source_url": (row.get("source") or {}).get("url"),
    }
    if inv:
        baseline.update(segment=row.get("segment"), basis=row.get("basis"))
    return {
        "id": choice_id,
        "label": f"{label}{verb} {value} {unit}",
        "rule": f"自 {target} 起首个有披露的{label}须{verb} {observed} 的 {value} {unit}。",
        "baseline": baseline,
    }


async def _read(awaitable):
    try:
        return await awaitable
    except Exception:
        return {}


async def _pair(mid, local):
    spec = futures_margins.SPECS_BY_ID[mid]
    snaps = await asyncio.gather(*(_read(futures.snapshot(s, workspace=True)) for s in spec.legs))
    histories = {}
    for symbol, snap in zip(spec.legs, snaps, strict=True):
        if not snap or snap.get("series_status") != "collected":
            continue
        recent = snap.get("bars") or [snap.get("latest") or {}]
        full = futures.series_history(symbol)
        bars = full if full and full[-1] == recent[-1] else recent
        histories[symbol] = [b for b in bars if b.get("date", "9999") <= local.date().isoformat()]
    margin = futures_margins.compute_margin(spec, histories, today=local.date())
    if margin["status"] != "collected":
        return _outcome(margin["status"], spec.name + "暂不能核对", margin["reason"])
    day, values = margin["data_as_of"], margin["values"]
    explanation = f"{day} 同日连续收盘 {spec.formula_label} = {values['current']} {spec.unit}。"
    if values["change_1d"] is not None:
        explanation += f"较 {values['previous_date']} 变化 {values['change_1d']:+g} {spec.unit}。"
    pct = values["pct_5y"]
    explanation += (
        f"位于{values['span_label']} {pct}% 分位。"
        if pct is not None
        else "共同样本不足或无波动，暂无历史分位。"
    )
    evidence = [
        _evidence(s + " 连续收盘价", f"{values['leg_closes'][s]} {futures._QUOTE_UNITS[s]}", snap, day, local)
        for s, snap in zip(spec.legs, snaps, strict=True)
    ]
    return _outcome("available", spec.name + " · 同日核对", explanation, evidence)


async def _settlements(symbol, snap, local):
    day = (snap.get("latest") or {}).get("date")
    if not futures_evidence.is_fresh(day, local.date()):
        return _outcome("unavailable", "缺少可核验的交易日", "等待更新的日线后核对近远月结算价差。")
    obs = await _read(futures_spread.spread(symbol, day)) or {}
    if obs.get("status") != "collected" or obs.get("data_as_of") != day:
        return _outcome(
            "unavailable", "未取得同日结算价差", obs.get("reason") or "缺少合约日历或当日结算价。"
        )
    val = obs["far_minus_near"]
    unit = obs["quote_unit"]
    shape = "远月升水" if val > 0 else "远月贴水" if val < 0 else "远近月持平"
    text = f"{day} 远月 {obs['far_contract']} 结算价 {obs['far_settlement']} 减近月 {obs['near_contract']} 结算价 {obs['near_settlement']}，价差 {val:+g} {unit}。"
    return _outcome("available", shape, text, [_evidence("远月减近月", f"{val:+g} {unit}", obs, day, local)])


def _price(snap, symbol):
    latest = snap.get("latest") or {}
    close = latest.get("close")
    if snap.get("series_status") != "collected" or not _finite(close) or close <= 0:
        return None
    unit = futures._QUOTE_UNITS[symbol]
    pct = snap.get("workspace_percentiles") or {}
    rank = pct.get("close_pct_5y")
    text = f"连续收盘 {close} {unit}。"
    text += f"位于{pct.get('span_label', '历史')} {rank}% 分位。" if _finite(rank) else "历史分位暂不可核对。"
    tech = snap.get("workspace_technicals") or {}
    if _finite(tech.get("ema20")) and _finite(tech.get("ema60")):
        text += f"20日与60日指数均线分别为 {tech['ema20']}、{tech['ema60']} {unit}。"
    return latest.get("date"), text, close, unit, ("close_up", "close_down")


def _inventory(row):
    qty, change, unit = row.get("quantity"), row.get("change"), row.get("unit")
    if row.get("status") != "collected" or not _finite(qty) or not unit:
        return None
    text = f"披露仓单 {qty} {unit}，"
    text += f"较前次变化 {change:+g} {unit}。" if _finite(change) else "缺少同口径前值。"
    return row.get("data_as_of"), text, qty, unit, ("inventory_down",)


def _basis(row):
    val, unit = row.get("basis"), row.get("quote_unit")
    if (
        row.get("status") != "collected"
        or not unit
        or not all(_finite(row.get(k)) for k in ("basis", "spot_price", "futures_price"))
    ):
        return None
    text = f"现货 {row['spot_price']} 减主力 {row['futures_contract']} 期价 {row['futures_price']}，基差 {val:+g} {unit}。"
    return row.get("data_as_of"), text, val, unit, ()


class GenericOntologyEngine:
    def __init__(self, symbol: str):
        self.symbol = symbol.strip().upper()

    async def analyze(self, question: str, cutoff: datetime) -> dict:
        if cutoff.utcoffset() is None:
            raise ValueError("cutoff requires a timezone")
        local = cutoff.astimezone(SHANGHAI)
        symbol = self.symbol
        name = futures.PRODUCTS[symbol][0]
        base = {
            "question": question,
            "as_of": local.isoformat(),
            "method": "按问题核对同口径公开数据",
            "choices": [],
            "evidence": [],
        }
        pair = next(
            (mid for mid, (_, pattern) in PAIR_QUERIES.items() if re.search(pattern, question, re.I)), None
        )
        topics = [key for key, (_, pattern) in TOPICS.items() if re.search(pattern, question)]
        unsupported = {
            **base,
            **_outcome("unsupported", f"可核对{name}单项指标", "例如：" + presets(symbol)[0][1]),
        }
        if any(word in question for word in FORBIDDEN_WORDS):
            return unsupported
        if pair:
            if symbol not in futures_margins.SPECS_BY_ID[pair].legs:
                return unsupported
            return {**base, **await _pair(pair, local)}
        if not topics or re.search("利润|套利|同比|环比基差|基差收敛|净流入", question):
            return unsupported
        if "spread" in topics:
            return {
                **base,
                **await _settlements(
                    symbol, await _read(futures.snapshot(symbol, workspace=True)) or {}, local
                ),
            }
        readers = {
            "price": lambda: futures.snapshot(symbol, workspace=True),
            "inventory": lambda: futures_inventory.snapshot(symbol),
            "basis": lambda: futures_basis.snapshot(symbol),
        }
        rows = await asyncio.gather(*(_read(readers[t]()) for t in topics))
        evidence, choices, parts = [], [], []
        stale = False
        for topic, row in zip(topics, rows, strict=True):
            title = TOPICS[topic][0]
            row = row or {}
            reading = (
                _price(row, symbol)
                if topic == "price"
                else _inventory(row)
                if topic == "inventory"
                else _basis(row)
            )
            if not reading or not _day(reading[0]) or _day(reading[0]) > local.date():
                parts.append(f"{title}缺少已核验的数据。")
                continue
            day, text, value, unit, actions = reading
            if not futures_evidence.is_fresh(day, local.date()):
                stale = True
                parts.append(f"{title}数据止于 {day}，等待更新。")
                continue
            parts.append(day + " " + text)
            evidence.append(_evidence(name + title, text, row, day, local))
            choices.extend(_choice(symbol, cid, row, day, value, unit) for cid in actions)
        status = "available" if evidence else "stale" if stale else "unavailable"
        return {
            **base,
            **_outcome(
                status, name + " · " + "、".join(TOPICS[k][0] for k in topics), "".join(parts), evidence
            ),
            "choices": choices,
        }

    async def review(self, choice: dict, cutoff: datetime) -> dict:
        if cutoff.utcoffset() is None:
            raise ValueError("cutoff requires a timezone")
        local = cutoff.astimezone(SHANGHAI)
        base = choice.get("baseline") or {}
        target, period = _day(base.get("target")), _day(base.get("period"))
        metric = base.get("metric")
        inv = metric == "inventory_down"
        unit = base.get("unit")
        if (
            not period
            or not target
            or target != period + timedelta(days=5)
            or base.get("symbol") != self.symbol
            or base.get("version") not in {RULE_VERSION, LEGACY_VERSION}
            or metric not in METRICS.values()
            or METRICS.get(choice.get("id")) != metric
            or not _finite(base.get("value"))
            or not unit
            or (not inv and futures._QUOTE_UNITS.get(self.symbol) != unit)
        ):
            return _outcome("unverifiable", "判断基线无法核对", "品种、核验日、单位或指标与封存规则不一致。")
        started = choice.get("tracking_started_at")
        if started:
            when = datetime.fromisoformat(started).astimezone(SHANGHAI).date()
            if when < period or when >= target:
                return _outcome(
                    "unverifiable", "封存时点不适用", f"判断须在 {period} 至 {target} 上海时间零点前封存。"
                )
        if local.date() < target:
            return _outcome("pending", "尚未到达目标核验日", f"等待 {target} 起首次披露。")
        if inv:
            observed = await _first_inventory(self.symbol, target, local.date())
            if observed is None:
                return _outcome(
                    "pending", "等待同口径首份仓单", f"尚不能确认 {target} 起首次披露的仓单日报。"
                )
            if observed.get("unit") != unit or any(
                base.get(k) and base[k] != observed.get(k) for k in ("segment", "basis")
            ):
                return _outcome(
                    "unverifiable", "仓单口径变化", "仓单单位、统计范围或统计口径与封存记录不一致。"
                )
            day, value, label = observed["data_as_of"], observed.get("quantity"), "仓单"
        else:
            observed = await _read(futures.snapshot(self.symbol, workspace=True)) or {}
            bar = _first_close(observed, target, local)
            if bar is None:
                return _outcome("pending", "等待完整日线", f"尚不能确认 {target} 起首个已收盘交易日。")
            day, value, label = bar["date"], bar["close"], "连续收盘价"
        if not _finite(value):
            return _outcome("pending", "等待有效读数", "当期数值未披露。")
        delta = value - base["value"]
        supported = delta > 0 if metric == "close" else delta < 0
        name = futures.PRODUCTS[self.symbol][0]
        evidence = [_evidence(name + label, f"{value} {unit}", observed, day, local)]
        return _outcome(
            "supported" if supported else "contradicted",
            "原判断得到支持" if supported else "原判断未得到支持",
            f"{name}{label}由 {period} 的 {base['value']} {unit} 变为 {day} 的 {value} {unit}（变化 {delta:+.6g} {unit}）。",
            evidence,
        )


def _first_close(snap, target, local):
    if snap.get("series_status") != "collected":
        return None
    bars = snap.get("bars") or [snap.get("latest") or {}]
    indexed = {d: b for b in bars if (d := _day(b.get("date"))) and d <= local.date()}
    # An expired historical window cannot prove that a newer close was the first.
    if not indexed or min(indexed) > target:
        return None
    day = min((d for d in indexed if d >= target), default=None)
    if not day or (day == local.date() and local.hour < 16):
        return None
    bar = indexed[day]
    if not _finite(bar.get("close")) or bar["close"] <= 0:
        return None
    return bar


async def _first_inventory(symbol, target, today):
    # Advance only past an explicit absence. A timeout is never proof of a holiday.
    try:
        async with asyncio.timeout(15):
            day = target
            while day <= min(today, target + timedelta(days=14)):
                obs = await futures_inventory.snapshot(symbol, observed=day.isoformat())
                if obs.get("status") == "collected":
                    return obs if obs.get("data_as_of") == day.isoformat() else None
                if obs.get("error_code") != "report_not_found":
                    return None
                day += timedelta(days=1)
    except Exception:
        return None
    return None


def for_symbol(symbol: str) -> GenericOntologyEngine:
    return GenericOntologyEngine(symbol)
