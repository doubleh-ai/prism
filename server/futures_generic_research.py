"""Question-led observations and date-anchored reviews for non-specialist futures journals."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import futures, futures_basis, futures_evidence, futures_inventory, futures_margins, futures_spread
from .source_urls import public_source_url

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
    if symbol == "CU":
        items[:0] = [
            ("综合研究", "沪铜行情、技术、持仓、仓单、基差、月差和机构观点是否一致？"),
            ("基差与月差", "沪铜基差和月差能否相互印证？"),
        ]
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


def _instant(raw):
    try:
        stamp = datetime.fromisoformat(raw)
        return stamp.astimezone(SHANGHAI) if stamp.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _confirmed(raw, day, cutoff):
    stamp = _instant(raw)
    return bool(
        stamp
        and day
        and cutoff
        and datetime(day.year, day.month, day.day, 16, tzinfo=SHANGHAI) <= stamp <= cutoff
    )


def missing_close_proof(choice, as_of, saved_at):
    """Old display timestamps could fall back to the request clock. Never infer collection from them."""
    if choice.get("id") in {"near_strength", "near_weakness"}:
        from . import futures_copper_research

        return futures_copper_research.proof_issue(choice, as_of, saved_at)
    if choice.get("id") not in {"close_up", "close_down"}:
        return None
    base = choice.get("baseline") or {}
    period = _day(base.get("period"))
    observed, saved = _instant(as_of), _instant(saved_at)
    if (
        not _confirmed(base.get("collected_at"), period, observed)
        or not saved
        or saved < observed
        or saved.date() >= (_day(base.get("target")) or date.min)
        or not public_source_url(base.get("source_url"))
    ):
        return _outcome(
            "unverifiable",
            "原收盘基线待核",
            "原记录缺少可核实的盘后采集时间、来源或有效封存时点，保留原判断，不计入印证率。",
        )
    return None


def _evidence(label, text, row, observed, local):
    src = row["source"] if isinstance(row.get("source"), dict) else {}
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
    else:
        baseline["collected_at"] = row["collected_at"]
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


async def _settlements(symbol, snap, local, *, clock=None):
    day = (snap.get("latest") or {}).get("date")
    if not futures_evidence.is_fresh(day, local.date()):
        return _outcome("unavailable", "缺少可核验的交易日", "等待更新的日线后核对近远月结算价差。")
    obs = await _read(futures_spread.spread(symbol, day)) or {}
    if obs.get("status") != "collected" or obs.get("data_as_of") != day:
        return _outcome(
            "unavailable", "未取得同日结算价差", obs.get("reason") or "缺少合约日历或当日结算价。"
        )
    if symbol == "CU":
        from . import futures_copper_research

        if clock:
            local = clock().astimezone(SHANGHAI)
        if not futures_copper_research.valid_settlement(obs, local):
            return _outcome("unavailable", "月差待核", "合约、结算价或同日来源不一致。")
    val = obs["far_minus_near"]
    unit = obs["quote_unit"]
    shape = "远月升水" if val > 0 else "远月贴水" if val < 0 else "远近月持平"
    text = f"{day} 远月 {obs['far_contract']} 结算价 {obs['far_settlement']} 减近月 {obs['near_contract']} 结算价 {obs['near_settlement']}，价差 {val:+g} {unit}。"
    return _outcome("available", shape, text, [_evidence("远月减近月", f"{val:+g} {unit}", obs, day, local)])


def _price(snap, symbol, cutoff):
    latest = snap.get("latest") or {}
    close = latest.get("close") if isinstance(latest, dict) else None
    if snap.get("series_status") != "collected" or not _finite(close) or close <= 0:
        return None
    unit = futures._QUOTE_UNITS[symbol]
    pct = snap.get("workspace_percentiles") or {}
    rank = pct.get("close_pct_5y")
    day = _day(latest.get("date"))
    if not day:
        return None
    confirmed, reason = _first_close(snap, day, symbol, cutoff)
    if confirmed is None:
        return latest["date"], f"行情参考 {close} {unit}。{reason}，暂不能保存为收盘判断。", close, unit, ()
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

    async def analyze(self, question: str, cutoff: datetime, *, clock=None) -> dict:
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
        if re.search("利润|套利|同比|环比基差|基差收敛", question):
            return unsupported
        if symbol == "CU":
            from . import futures_copper_research

            wanted = futures_copper_research.dimensions(question, topics)
            if wanted:
                return {**base, **await futures_copper_research.analyze(wanted, local, clock=clock)}
        if not topics or "净流入" in question:
            return unsupported
        if "spread" in topics:
            result = await _settlements(
                symbol, await _read(futures.snapshot(symbol, workspace=True)) or {}, local, clock=clock
            )
            if clock and symbol == "CU":
                base["as_of"] = clock().astimezone(SHANGHAI).isoformat()
            return {**base, **result}
        readers = {
            "price": lambda: futures.snapshot(symbol, workspace=True),
            "inventory": lambda: futures_inventory.snapshot(symbol),
            "basis": lambda: futures_basis.snapshot(symbol),
        }
        rows = await asyncio.gather(*(_read(readers[t]()) for t in topics))
        if clock and ("price" in topics or symbol == "CU"):
            local = clock().astimezone(SHANGHAI)
            base["as_of"] = local.isoformat()
        evidence, choices, parts = [], [], []
        stale = False
        for topic, row in zip(topics, rows, strict=True):
            title = TOPICS[topic][0]
            row = row or {}
            if (
                topic == "inventory"
                and symbol == "CU"
                and not futures_copper_research.valid_inventory(row, local)
            ):
                row = {}
            reading = (
                _price(row, symbol, local)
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
            item = _evidence(name + title, text, row, day, local)
            if topic == "price":
                item["as_of"] = row.get("collected_at") if _instant(row.get("collected_at")) else None
            evidence.append(item)
            choices.extend(_choice(symbol, cid, row, day, value, unit) for cid in actions)
        status = "available" if evidence else "stale" if stale else "unavailable"
        return {
            **base,
            **_outcome(
                status, name + " · " + "、".join(TOPICS[k][0] for k in topics), "".join(parts), evidence
            ),
            "choices": choices,
        }

    async def review(self, choice: dict, cutoff: datetime, *, clock=None) -> dict:
        if cutoff.utcoffset() is None:
            raise ValueError("cutoff requires a timezone")
        local = cutoff.astimezone(SHANGHAI)
        if self.symbol == "CU" and choice.get("id") in {"near_strength", "near_weakness"}:
            from . import futures_copper_research

            return await futures_copper_research.review(choice, local, clock=clock)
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
        if not inv:
            issue = missing_close_proof(
                choice,
                choice.get("baseline_as_of", started or base.get("collected_at")),
                started or base.get("collected_at"),
            )
            if issue:
                return issue
        if started:
            when = datetime.fromisoformat(started).astimezone(SHANGHAI).date()
            if when < period or when >= target:
                return _outcome(
                    "unverifiable", "封存时点不适用", f"判断须在 {period} 至 {target} 上海时间零点前封存。"
                )
        if inv:
            if local.date() < target:
                return _outcome("pending", "尚未到达目标核验日", f"等待 {target} 起首次披露。")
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
            if self.symbol == "CU":
                from . import futures_copper_research

                if clock:
                    local = clock().astimezone(SHANGHAI)
                if not futures_copper_research.valid_inventory(observed, local, original=base):
                    return _outcome(
                        "pending", "仓单凭据待核", "等待同日来源、采集时点和数量均可核验的沪铜仓单。"
                    )
            day, value, label = observed["data_as_of"], observed.get("quantity"), "仓单"
        else:
            # Missing weekdays are not proof of an exchange holiday.
            expected = target
            while expected.weekday() >= 5:
                expected += timedelta(days=1)
            if local.date() < expected or (local.date() == expected and local.hour < 16):
                return _outcome("pending", "等待收盘", f"等待 {expected} 上海时间 16:00 后核验日线。")
            observed = await _read(futures.snapshot(self.symbol, workspace=True)) or {}
            if clock:
                local = clock().astimezone(SHANGHAI)
            value, reason = _first_close(observed, expected, self.symbol, local)
            if value is None:
                return _outcome("pending", "等待完整日线", f"{expected} {reason}。")
            day, label = expected.isoformat(), "连续收盘价"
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


def _first_close(snap, expected: date, symbol: str, cutoff: datetime) -> tuple[float | None, str]:
    """Require a single unambiguous close on the first eligible date."""
    if not isinstance(snap, dict) or snap.get("series_status") != "collected":
        return None, "日线尚未采集，等待数据源恢复"
    if not _confirmed(snap.get("collected_at"), expected, cutoff):
        return None, "需核实上海时间 16:00 起采集的日线"
    source = snap.get("source") or {}
    if (
        snap.get("symbol") != symbol
        or snap.get("series_type") != "continuous"
        or snap.get("series_symbol") != symbol + "0"
        or not isinstance(source, dict)
        or source.get("status", "collected") != "collected"
        or not public_source_url(source.get("url"))
    ):
        return None, "连续日线的品种或来源无法确认"
    latest = snap.get("latest")
    if not isinstance(latest, dict) or snap.get("data_as_of") != latest.get("date"):
        return None, "日线日期与来源不一致"
    last_day = _day(latest.get("date"))
    if not last_day or not expected <= last_day <= _instant(snap["collected_at"]).date():
        return None, "日线覆盖日期与采集时间不一致"
    bars = snap.get("bars", [])
    if not isinstance(bars, list):
        return None, "日线格式异常，等待来源核对"
    closes = []
    covered = False
    for bar in [*bars, snap.get("latest")]:
        day = _day(bar.get("date")) if isinstance(bar, dict) else None
        if day and day > last_day:
            return None, "日线晚于来源标记的最新日期"
        if day and day <= expected:
            covered = True
        if day == expected:
            closes.append(bar.get("close"))
    if not covered:
        return None, "不在现有历史窗口的覆盖范围内"
    if not closes or any(not _finite(price) or price <= 0 for price in closes):
        return None, "缺少有效收盘价，等待当日数据补齐"
    if len(set(closes)) != 1:
        return None, "同日收盘价不一致，等待来源核对"
    return closes[0], ""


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
