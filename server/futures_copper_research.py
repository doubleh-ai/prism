"""Copper evidence by question and a dated, fixed-contract basis/curve test."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from decimal import Decimal

from . import (
    exchange_futures,
    futures,
    futures_basis,
    futures_evidence,
    futures_institutional_views,
    futures_inventory,
    futures_parameters,
    futures_spread,
)
from . import (
    futures_generic_research as generic,
)
from .source_urls import public_source_url

LABELS = {
    "price": "市场行情",
    "technical": "技术面",
    "positioning": "持仓变化",
    "inventory": "仓单",
    "basis": "期现基差",
    "spread": "跨期月差",
    "institutions": "机构观点",
}
UNIT = futures._QUOTE_UNITS["CU"]
RULE = "cu-basis-spread-v1"
CURVE = ("basis", "spread")
DIRECTIONS = {"near_strength": "近端走强", "near_weakness": "近端走弱"}


def dimensions(question, topics):
    """Keep the original single-metric presets and their historical choices."""
    if re.search("综合研究|综合分析|全面分析|多维|全景", question):
        return list(LABELS)
    wanted = set(topics)
    for key, pattern in (
        ("price", "行情|市场|盘面|走势|期价"),
        ("technical", "技术|EMA|均线"),
        ("positioning", "资金|持仓|增仓|减仓|净流入|净流出|成交量"),
        ("inventory", "库存"),
        ("spread", "近月|远月|跨月|月间价差"),
        ("institutions", "机构|研报|券商"),
    ):
        if re.search(pattern, question, re.I):
            wanted.add(key)
    if "基本面" in question:
        wanted.update(("inventory", *CURVE))
    if len(wanted) == 1 and wanted == set(topics) and "basis" not in wanted:
        return []
    return [key for key in LABELS if key in wanted]


def _section(key, text, *, day=None, unit=None, evidence=(), status="available"):
    return dict(
        key=key,
        label=LABELS[key],
        status=status,
        text=text,
        data_date=day,
        unit=unit,
        evidence=list(evidence),
    )


def _contract(code, period=None):
    """The spot table can use bare YYMM, while the exchange reports cuYYMM."""
    if not isinstance(code, str) or not re.fullmatch(r"(?:CU)?[0-9]{2}(?:0[1-9]|1[012])", code, re.I):
        return None
    if period and code[-4:] < period.strftime("%y%m"):
        return None
    return "CU" + code[-4:]


def _dated_source(key, row, period):
    source = row.get("source")
    if (
        not isinstance(source, dict)
        or not source.get("name")
        or source.get("status", "collected") != "collected"
    ):
        return False
    expected = {
        "inventory": futures_inventory.shfe_report_url,
        "basis": futures_basis.page_url,
        "spread": lambda d: exchange_futures.report_url("CU", d),
    }
    return source.get("url") == expected[key](period)


def _exchange_legs(row, period):
    """Keep the two dated documents and the exact priced months underlying the selection."""
    calendar, report = row.get("contract_months"), row.get("settlement_report")
    for doc, url in (
        (calendar, futures_parameters.report_url("contract_dates", period)),
        (report, exchange_futures.report_url("CU", period)),
    ):
        if (
            not isinstance(doc, dict)
            or doc.get("status") != "collected"
            or doc.get("data_as_of") != period.isoformat()
            or doc.get("source_url") != url
            or doc.get("date_provenance") == "request_parameter"
        ):
            return None
    months = calendar.get("months")
    if not isinstance(months, list) or not 2 <= len(months) <= 60:
        return None
    legs = {}
    for item in months:
        if not isinstance(item, dict):
            return None
        code, price = _contract(item.get("contract"), period), item.get("settlement")
        if not code or code in legs or (price is not None and (not generic._finite(price) or price <= 0)):
            return None
        legs[code] = price
    priced = sorted(code for code, price in legs.items() if price is not None)
    # A settlement present only in the original report disappears in the join.
    # Validate identities even if the reports happen to have the same row count.
    if "submitted_codes" in report or "submitted_contracts" in report:
        codes = report.get("submitted_codes")
        if (
            not isinstance(codes, list)
            or len(codes) > len(legs)
            or report.get("submitted_contracts") != len(codes)
        ):
            return None
        submitted = {_contract(code, period) for code in codes}
        if len(submitted) != len(codes) or not set(priced) <= submitted <= legs.keys():
            return None
    if any(
        calendar.get(k, n) != n
        for k, n in (("count", len(legs)), ("listed_contracts", len(legs)), ("priced_contracts", len(priced)))
    ):
        return None
    if len(priced) < 2 or any(
        _contract(row.get(f"{side}_contract")) != code or row.get(f"{side}_settlement") != legs[code]
        for side, code in (("near", priced[0]), ("far", priced[-1]))
    ):
        return None
    keys = ("status", "data_as_of", "source_url", "body_sha256")
    return {
        "contract_months": {
            **{k: calendar[k] for k in keys if k in calendar},
            "months": [{"contract": code, "settlement": legs[code]} for code in sorted(legs)],
        },
        "settlement_report": {
            k: report[k] for k in (*keys, "submitted_contracts", "submitted_codes") if k in report
        },
    }


def _prices(key, row, *, summary=False):
    """Return only legs which reconstruct the published difference."""
    day = row.get("data_as_of")
    period = generic._day(day)
    if not period or row.get("requested_date") not in (None, day):
        return None
    if key == "basis":
        high, low, result = "spot_price", "futures_price", "basis"
        main = _contract(row.get("futures_contract"), period)
        if not main:
            return None
        contracts = {"futures_contract": main}
    else:
        high, low, result = "far_settlement", "near_settlement", "far_minus_near"
        near, far = _contract(row.get("near_contract"), period), _contract(row.get("far_contract"), period)
        if not near or not far or near >= far:
            return None
        contracts = {
            "near_contract": near,
            "far_contract": far,
        }
        if not summary:
            reports = _exchange_legs(row, period)
            if not reports or row.get("pair_selection") != futures_spread.PAIR_SELECTION:
                return None
            contracts.update(pair_selection=futures_spread.PAIR_SELECTION, **reports)
    if row.get("quote_unit") != UNIT or not all(generic._finite(row.get(k)) for k in (high, low, result)):
        return None
    if (
        row[high] <= 0
        or row[low] <= 0
        or Decimal(str(row[high])) - Decimal(str(row[low])) != Decimal(str(row[result]))
    ):
        return None
    if key == "basis":
        published = row.get("source_published_basis")
        if not generic._finite(published) or not futures_basis._consistent(row[result], published):
            return None
        contracts["source_published_basis"] = published
    return {**contracts, high: row[high], low: row[low], result: row[result], "quote_unit": UNIT}


def valid_inventory(row, cutoff, *, original=None):
    """Do not downgrade a sourced observation to a legacy, unlabelled warehouse subtotal."""
    period = generic._day(row.get("data_as_of"))
    qty = row.get("quantity")
    if (
        not period
        or type(qty) is not int
        or qty < 0
        or row.get("unit") != futures_inventory.SHFE_UNITS["CU"]
        or row.get("segment") not in ("铜", "铜仓库")
        or row.get("requested_date") not in (None, period.isoformat())
    ):
        return False
    if row.get("basis") == "仓库" and not (original or {}).get("source_url"):
        return not any(k in row for k in ("symbol", "source", "retrieved_at", "collected_at"))
    stamp = generic._instant(row.get("retrieved_at") or row.get("collected_at"))
    return bool(
        row.get("symbol") == "CU"
        and row.get("basis") == "总计"
        and _dated_source("inventory", row, period)
        and stamp
        and period <= stamp.date()
        and stamp <= cutoff
    )


def valid_settlement(row, cutoff):
    # Earlier standalone settlement summaries carried only two identified legs, never a joint rule.
    if not any(
        k in row
        for k in (
            "symbol",
            "source",
            "collected_at",
            "pair_selection",
            "contract_months",
            "settlement_report",
        )
    ):
        return bool(_prices("spread", row, summary=True))
    period = generic._day(row.get("data_as_of"))
    return bool(period and _proof("spread", row, period, cutoff))


def _rankings(row, day):
    """Compare disclosed columns separately, never infer a net flow from different samples."""
    report = (row.get("exchange_daily") or {}).get("member_positioning") or {}
    code = _contract(report.get("contract"), generic._day(day))
    url = public_source_url(report.get("source_url"))
    if report.get("status") != "collected" or not code or not url or report.get("data_as_of") != day:
        return None
    lines = []
    for key, label in (("long", "持买"), ("short", "持卖")):
        side = (report.get("sides") or {}).get(key) or {}
        n, total = side.get("ranked_members"), side.get("quantity_sum")
        if (
            side.get("status") == "collected"
            and type(n) is int
            and 0 < n <= 20
            and type(total) is int
            and total >= 0
        ):
            lines.append(f"{label}前 {n} 名合计 {total} 手")
    if lines:
        return dict(
            label="会员排名",
            value=f"{code} " + "，".join(lines) + "。各列样本独立。",
            data_date=day,
            as_of=row["collected_at"],
            source_name="上海期货交易所",
            source_url=url,
        )
    return None


def _reading(key, row, local):
    """A bad provider row affects that dimension only."""

    def gap(text, status="unavailable"):
        return _section(key, text, status=status, day=day), []

    period = generic._day(row.get("data_as_of"))
    day = period.isoformat() if period else None
    series = key in {"price", "technical", "positioning"}
    if row.get("series_status" if series else "status") != "collected" or not period:
        return gap("未取得可核对的披露。")
    if row.get("symbol") != "CU" or period > local.date():
        return gap("品种或数据日期与本次研究不符。", "conflict")
    if not futures_evidence.is_fresh(day, local.date()):
        return gap(f"数据止于 {day}，等待更新。", "stale")
    source = row.get("source")
    stamp = generic._instant(row.get("collected_at") or row.get("retrieved_at"))
    if (
        not isinstance(source, dict)
        or not source.get("name")
        or not public_source_url(source.get("url"))
        or source.get("status", "collected") != "collected"
    ):
        return gap("缺少可核对的来源。")
    if not stamp or stamp > local or stamp.date() < period:
        return gap("缺少有效采集时点。")
    unit, choices = UNIT, []
    if series:
        if key == "price" and stamp.date() == period and stamp.hour < 16:
            latest = row.get("latest") or {}
            price = latest.get("close")
            if (
                row.get("series_symbol") == "CU0"
                and row.get("series_type") == "continuous"
                and latest.get("date") == day
                and generic._finite(price)
                and price > 0
            ):
                text = f"连续行情参考 {price} {UNIT}，尚未取得盘后收盘凭据。"
                return _section(
                    key,
                    text,
                    day=day,
                    unit=UNIT,
                    evidence=[generic._evidence("行情参考", text, row, day, local)],
                ), []
        close, reason = generic._first_close(row, period, "CU", local)
        if close is None:
            return gap(reason + "。")
        if key == "price":
            _, text, _, _, actions = generic._price(row, "CU", local)
            choices = [generic._choice("CU", cid, row, day, close, unit) for cid in actions]
        elif key == "technical":
            signal = futures_evidence._technical(
                {
                    "market": {
                        "status": "collected",
                        "data_as_of": day,
                        "source": source,
                        "values": {"close": close, "quote_unit": unit},
                    },
                    "technicals": {"data_as_of": day, "values": row.get("workspace_technicals")},
                },
                local.date(),
                futures_evidence.FRESH_DAYS,
            )
            if signal["status"] != "collected":
                return gap(signal["reason"])
            text = (
                f"{signal['label']}。连续收盘 {close}，20 日和 60 日指数均线分别为 "
                f"{signal['ema20']}、{signal['ema60']} {unit}。"
            )
        else:
            positioning = row.get("positioning") or {}
            interest, delta, volume = (
                positioning.get(k) for k in ("open_interest", "open_interest_change", "volume")
            )
            if not generic._finite(interest) or interest < 0:
                return gap("缺少连续日线持仓量。")
            unit = "手"
            text = f"连续持仓 {interest} 手"
            text += f"，较上期 {delta:+g} 手。" if generic._finite(delta) else "，上期变化待核。"
            if generic._finite(volume) and volume >= 0:
                text += f"成交量 {volume} 手。"
            text += "换月会影响持仓变化。"
    elif key == "inventory":
        reading = generic._inventory(row)
        if not reading or not valid_inventory(row, local):
            return gap("沪铜仓单的统计范围、单位或数量无法核对。", "conflict")
        _, text, value, unit, _ = reading
        text = f"上期所{row['segment']}仓单总计，" + text
        choices = [generic._choice("CU", "inventory_down", row, day, value, unit)]
    else:
        prices = _prices(key, row)
        if not prices or not _dated_source(key, row, period):
            return gap("合约、单位或两项报价与差值不一致。", "conflict")
        if key == "basis":
            text = f"现货 {prices['spot_price']} 减主力 {prices['futures_contract']} 期价 {prices['futures_price']}，基差 {prices['basis']:+g} {unit}。"
        else:
            text = (
                f"有结算价的最远月 {prices['far_contract']} {prices['far_settlement']} 减最近月 "
                f"{prices['near_contract']} {prices['near_settlement']}，结算月差 {prices['far_minus_near']:+g} {unit}。"
            )
    evidence = [generic._evidence(LABELS[key], text, row, day, local)]
    if key == "positioning" and (ranking := _rankings(row, day)):
        evidence.append(ranking)
        text += ranking["value"]
    return _section(key, text, day=day, unit=unit, evidence=evidence), choices


def _views(views, local, gaps, conflicts):
    labels = {"bullish": "偏多", "bearish": "偏空", "neutral": "中性"}
    evidence, sides = [], set()
    for item in views.get("items") or []:
        stance = item.get("stance")
        day = item.get("published_on")
        if (
            stance not in labels
            or not public_source_url(item.get("url"))
            or not futures_evidence.is_fresh(day, local.date(), futures_institutional_views.WINDOW_DAYS - 1)
            or not all(item.get(k) for k in ("institution", "horizon", "summary"))
        ):
            continue
        sides.add(stance)
        text = f"{item['institution']}（{day}，{item['horizon']}）{labels[stance]}，{item['summary']}"
        if item.get("condition"):
            text += f"。条件为{item['condition']}"
        evidence.append(
            dict(
                label="机构观点",
                value=text,
                data_date=day,
                as_of=None,
                source_name=item["institution"],
                source_url=item["url"],
            )
        )
    if not evidence:
        return _section(
            "institutions",
            "缺少在有效期内可归属的机构观点。",
            status="stale" if views.get("status") == "stale" else "unavailable",
        )
    if {"bullish", "bearish"} <= sides:
        conflicts.append("机构同时有偏多和偏空观点，需分别核对期限与条件。")
    for stance in ("bullish", "bearish"):
        if stance not in sides:
            gaps.append(f"机构观点缺少可核对的{labels[stance]}一方。")
    return _section(
        "institutions",
        "；".join(e["value"] for e in evidence),
        day=max(e["data_date"] for e in evidence),
        evidence=evidence,
    )


async def analyze(wanted, local, *, clock):
    readers = {}
    if set(wanted) & {"price", "technical", "positioning", "spread"}:
        readers["market"] = futures.snapshot("CU", workspace=True)
    if "institutions" in wanted:
        readers["institutions"] = asyncio.to_thread(futures_institutional_views.views, "CU", local)
    if "basis" in wanted:
        readers["basis"] = futures_basis.snapshot("CU")
    if "inventory" in wanted:
        readers["inventory"] = futures_inventory.snapshot("CU")
    results = await asyncio.gather(*(generic._read(req) for req in readers.values()))
    rows = {k: r if isinstance(r, dict) else {} for k, r in zip(readers, results, strict=True)}
    if "spread" in wanted:
        # Use the quoted market day. If the continuous series is missing, ask for the dated basis day.
        day = next(
            (
                rows[k].get("data_as_of")
                for k in ("market", "basis")
                if k in rows
                and rows[k].get("symbol") == "CU"
                and rows[k].get("series_status" if k == "market" else "status") == "collected"
                and futures_evidence.is_fresh(rows[k].get("data_as_of"), local.date())
            ),
            None,
        )
        if day:
            result = await generic._read(futures_spread.spread("CU", day))
            rows["spread"] = result if isinstance(result, dict) else {}
            if rows["spread"].get("data_as_of") != day:
                rows["spread"] = {}
    if clock:
        local = clock().astimezone(generic.SHANGHAI)
    sections, gaps, conflicts, choices = [], [], [], []
    for key in wanted:
        try:
            if key == "institutions":
                part = _views(rows[key], local, gaps, conflicts)
            else:
                reader = "market" if key in {"price", "technical", "positioning"} else key
                part, actions = _reading(key, rows.get(reader, {}), local)
                choices.extend(actions)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            part = _section(key, "来源字段不完整，暂不能核对。", status="unavailable")
        sections.append(part)
        if part["status"] != "available":
            (conflicts if part["status"] == "conflict" else gaps).append(f"{part['label']} · {part['text']}")
    if "positioning" in wanted:
        gaps.append("持仓变化不能确认资金净流入或多空方向。")
    available = {s["key"]: s["data_date"] for s in sections if s["status"] == "available"}
    if len({v for k, v in available.items() if k != "institutions"}) > 1:
        conflicts.append("披露日期不一致，各项按标注日期独立阅读。")
    if all(k in available for k in CURVE):
        if available["basis"] != available["spread"]:
            gaps.append("基差与月差日期不同，不能保存联合判断。")
        else:
            if rows["basis"]["basis"] * rows["spread"]["far_minus_near"] > 0:
                conflicts.append("基差和月差的近端强弱信号相反，现货对主力与远近月结算口径不同。")
            joint = _choices(rows, generic._day(available["basis"]), local)
            if not joint:
                gaps.append("联合判断需要同日盘后证据，主力合约也须在当天有结算价的合约清单内。")
            choices[:0] = joint
    evidence = [entry for section in sections for entry in section["evidence"]]
    text = " ".join(f"{s['label']}（{s['data_date'] or '待核'}）{s['text']}" for s in sections)
    status = (
        "available"
        if evidence
        else "stale"
        if any(s["status"] == "stale" for s in sections)
        else "unavailable"
    )
    return {
        **generic._outcome(status, "沪铜 · " + "、".join(LABELS[k] for k in wanted), text, evidence),
        "as_of": local.isoformat(),
        "sections": sections,
        "conflicts": conflicts,
        "gaps": gaps,
        "choices": choices,
    }


def _target(day):
    target = day + timedelta(days=5)
    while target.weekday() >= 5:
        target += timedelta(days=1)
    return target


def _proof(key, row, period, cutoff):
    if (
        row.get("status") != "collected"
        or row.get("symbol") != "CU"
        or row.get("data_as_of") != period.isoformat()
        or not generic._confirmed(row.get("collected_at"), period, cutoff)
    ):
        return None
    src = row.get("source")
    prices = _prices(key, row)
    if not prices or not _dated_source(key, row, period):
        return None
    return {
        **prices,
        "symbol": "CU",
        "status": "collected",
        "data_as_of": period.isoformat(),
        "collected_at": row["collected_at"],
        "source": {k: src.get(k) for k in ("name", "url", "kind")},
    }


def _choices(rows, period, local):
    basis, spread = (_proof(key, rows[key], period, local) for key in CURVE)
    target = _target(period)
    if not basis or not spread or target <= local.date() or not _listed(basis, spread):
        return []
    base = dict(
        version=RULE,
        symbol="CU",
        metric="basis_spread",
        period=period.isoformat(),
        as_of=local.isoformat(),
        target=target.isoformat(),
        unit=UNIT,
        value=basis["basis"],
        spread=spread["far_minus_near"],
        futures_contract=basis["futures_contract"],
        near_contract=spread["near_contract"],
        far_contract=spread["far_contract"],
        proof={"basis": basis, "spread": spread},
    )
    choices = []
    for direction, label in DIRECTIONS.items():
        up, down = ("高于", "低于") if direction == "near_strength" else ("低于", "高于")
        rule = (
            f"{target} 上海时间 16:00 后核对当日数据。现货减 {base['futures_contract']} 基差须{up} {base['value']} {UNIT}，"
            f"{base['far_contract']} 减 {base['near_contract']} 结算月差须{down} {base['spread']} {UNIT}。"
            "两项反向才判反证，分歧或持平只记录，换月不判。"
        )
        choices.append(
            dict(
                id=direction,
                label=f"沪铜{label}（基差与月差）",
                rule=rule,
                baseline={**base, "direction": direction},
            )
        )
    return choices


def _listed(basis, spread):
    return any(
        item["contract"] == basis["futures_contract"] and item["settlement"] is not None
        for item in spread["contract_months"]["months"]
    )


def proof_issue(choice, as_of, saved_at):
    base = choice.get("baseline") or {}
    period = generic._day(base.get("period"))
    cutoff, saved = generic._instant(as_of), generic._instant(saved_at)
    proof = base.get("proof") or {}
    if (
        period
        and cutoff
        and saved
        and cutoff <= saved
        and saved.date() < _target(period)
        and isinstance(proof, dict)
        and all(isinstance(proof.get(k), dict) for k in CURVE)
    ):
        expected = _choices(proof, period, cutoff)
        if any(
            c["id"] == choice["id"] and c["baseline"] == base and c["rule"] == choice.get("rule")
            for c in expected
        ):
            return None
    return generic._outcome(
        "unverifiable", "原联合基线待核", "合约、方向、报价凭据或封存时点与原规则不一致，不判胜负。"
    )


async def review(choice, local, *, clock):
    base = choice.get("baseline") or {}
    started = choice.get("tracking_started_at", base.get("as_of"))
    if issue := proof_issue(choice, choice.get("baseline_as_of", started), started):
        return issue
    day = base["target"]
    target = generic._day(day)
    if local.date() < target or (local.date() == target and local.hour < 16):
        return generic._outcome("pending", "等待目标日盘后披露", f"等待 {day} 上海时间 16:00 后核验。")
    results = await asyncio.gather(
        generic._read(futures_basis.snapshot("CU", observed=day)),
        generic._read(futures_spread.spread("CU", day)),
    )
    if clock:
        local = clock().astimezone(generic.SHANGHAI)
    evidence, compared = [], {}
    for key, row in zip(CURVE, results, strict=True):
        if not isinstance(row, dict) or row.get("status") != "collected" or row.get("data_as_of") != day:
            continue
        if row.get("quote_unit") != base["unit"]:
            return generic._outcome(
                "unverifiable", "计价口径变化", f"{day} {LABELS[key]}单位不一致，不判胜负。"
            )
        verified = _proof(key, row, target, local)
        if not verified:
            continue
        old = base["proof"][key]
        src, original = verified["source"], old["source"]
        if any(src[k] != original[k] for k in ("name", "kind")):
            return generic._outcome(
                "unverifiable", "来源变化", f"{day} {LABELS[key]}与原来源不一致，不跨来源判定。"
            )
        value = verified["basis" if key == "basis" else "far_minus_near"]
        compared[key] = verified
        legs = (
            verified["futures_contract"]
            if key == "basis"
            else f"{verified['far_contract']} 减 {verified['near_contract']}"
        )
        evidence.append(generic._evidence(LABELS[key], f"{legs} {value:+g} {UNIT}", verified, day, local))
    if len(compared) != 2:
        return generic._outcome(
            "pending",
            "等待目标日双项凭据",
            f"尚未核实 {day} 同口径的盘后基差和月差，不以后续交易日替代。",
            evidence,
        )
    basis, spread = compared["basis"], compared["spread"]
    if not _listed(basis, spread):
        return generic._outcome(
            "pending", "主力合约待核", f"{day} 主力不在同日有结算价的合约清单内。", evidence
        )
    if any(
        item["contract"] in (base["near_contract"], base["far_contract"]) and item["settlement"] is None
        for item in spread["contract_months"]["months"]
    ):
        return generic._outcome(
            "pending", "等待原合约结算价", f"{day} 原合约仍在挂牌，缺少结算价不能确认换月。", evidence
        )
    if (
        basis["futures_contract"] != base["futures_contract"]
        or spread["near_contract"] != base["near_contract"]
        or spread["far_contract"] != base["far_contract"]
    ):
        return {
            **generic._outcome(
                "unverifiable", "合约已变更", f"{day} 主力或远近月合约已变化，不跨合约判定。", evidence
            ),
            "reason_code": "cu_contract_roll",
        }
    basis_change, spread_change = basis["basis"] - base["value"], spread["far_minus_near"] - base["spread"]
    explanation = (
        f"{base['period']} 至 {day}，{base['futures_contract']} 基差由 {base['value']} 变为 {basis['basis']} {UNIT}；"
        f"{base['far_contract']} 减 {base['near_contract']} 月差由 {base['spread']} 变为 {spread['far_minus_near']} {UNIT}。"
    )
    if basis_change * spread_change >= 0:
        return generic._outcome("observed", "信号分歧或持平，不计胜负", explanation, evidence)
    if (basis_change > 0) == (base["direction"] == "near_strength"):
        return generic._outcome("supported", "双项支持原判断", explanation, evidence)
    return generic._outcome("contradicted", "双项反驳原判断", explanation, evidence)
