"""Dated exchange contract settlements and separately ranked member positions.

Only fixed public endpoints are fetched. A settlement curve is an observation,
not a spot basis or an executable spread. Each ranking column has its own
members; their difference cannot identify investor direction or money flow.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from .data_availability import source_failure

HOSTS = {
    "RB": "www.shfe.com.cn",
    "CU": "www.shfe.com.cn",
    "AU": "www.shfe.com.cn",
    "AL": "www.shfe.com.cn",
    "ZN": "www.shfe.com.cn",
    "NI": "www.shfe.com.cn",
    "AG": "www.shfe.com.cn",
    "RU": "www.shfe.com.cn",
    "BU": "www.shfe.com.cn",
    "SC": "www.ine.cn",
    "NR": "www.ine.cn",
    "LU": "www.ine.cn",
    "SN": "www.shfe.com.cn",
    "AO": "www.shfe.com.cn",
    "HC": "www.shfe.com.cn",
    "SS": "www.shfe.com.cn",
    "SP": "www.shfe.com.cn",
    "EC": "www.ine.cn",
    "PB": "www.shfe.com.cn",
    "WR": "www.shfe.com.cn",
    "FU": "www.shfe.com.cn",
    "BR": "www.shfe.com.cn",
    "AD": "www.shfe.com.cn",
    "BC": "www.ine.cn",
}
PRODUCTS = {
    "RB": ("rb_f", "螺纹钢"),
    "CU": ("cu_f", "铜"),
    "AU": ("au_f", "黄金"),
    "AL": ("al_f", "铝"),
    "ZN": ("zn_f", "锌"),
    "NI": ("ni_f", "镍"),
    "AG": ("ag_f", "白银"),
    "RU": ("ru_f", "天然橡胶"),
    "BU": ("bu_f", "石油沥青"),
    "SC": ("sc_f", "原油"),
    "NR": ("nr_f", "20号胶"),
    "LU": ("lu_f", "低硫燃料油"),
    "SN": ("sn_f", "锡"),
    "AO": ("ao_f", "氧化铝"),
    "HC": ("hc_f", "热轧卷板"),
    "SS": ("ss_f", "不锈钢"),
    "SP": ("sp_f", "纸浆"),
    "EC": ("ec_f", "SCFIS欧线"),
    "PB": ("pb_f", "铅"),
    "WR": ("wr_f", "线材"),
    "FU": ("fu_f", "燃料油"),
    "BR": ("br_f", "丁二烯橡胶"),
    "AD": ("ad_f", "铸造铝合金"),
    "BC": ("bc_f", "国际铜"),
}
LIMIT = 2 * 1024 * 1024
PRICE_UNITS = {
    "RB": "元/吨",
    "CU": "元/吨",
    "AU": "元/克",
    "AL": "元/吨",
    "ZN": "元/吨",
    "NI": "元/吨",
    "AG": "元/千克",
    "RU": "元/吨",
    "BU": "元/吨",
    "SC": "元/桶（不含税）",
    "NR": "元/吨",
    "LU": "元/吨",
    "SN": "元/吨",
    "AO": "元/吨",
    "HC": "元/吨",
    "SS": "元/吨",
    "SP": "元/吨",
    "EC": "指数点",
    "PB": "元/吨",
    "WR": "元/吨",
    "FU": "元/吨",
    "BR": "元/吨",
    "AD": "元/吨",
    "BC": "元/吨（不含税）",
}


class ReportNotFound(Exception):
    """A fixed report address redirected to the exchange's missing-report page."""


def report_url(symbol: str, day: date, *, rankings=False):
    host = HOSTS[symbol]
    return f"https://{host}/data/tradedata/future/dailydata/{'pm' if rankings else 'kx'}{day:%Y%m%d}.dat"


def _number(value, *, signed=False, integer=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("invalid exchange number")
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?\d{1,18}(?:\.\d{1,8})?", text):
        raise ValueError("invalid exchange number")
    try:
        result = Decimal(text)
    except InvalidOperation:
        raise ValueError("invalid exchange number") from None
    if (not signed and result < 0) or abs(result) > 10**15 or (integer and result != int(result)):
        raise ValueError("invalid exchange number")
    return int(result) if integer else float(result)


def _grouped_number(value, *, signed=False, integer=False):
    """Parse a reported number that may carry strict thousands separators."""
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError("invalid exchange number")
    text = value.strip()
    if "," in text:
        if not re.fullmatch(r"[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d{1,8})?", text):
            raise ValueError("invalid exchange number")
        text = text.replace(",", "")
    return _number(text, signed=signed, integer=integer)


def _report(raw: bytes, day: date, key: str):
    if not raw or len(raw) > LIMIT:
        raise ValueError("exchange report size")
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or value.get("o_code") != "0000"
        or value.get("report_date") != day.strftime("%Y%m%d")
        or not isinstance(value.get(key), list)
        or len(value[key]) > 20000
        or any(not isinstance(row, dict) for row in value[key])
    ):
        raise ValueError("exchange report date or schema")
    return value[key]


def _parse_contract_rows(rows, symbol: str, day: date):
    product_id, product_name = PRODUCTS[symbol]
    contracts, seen = [], set()
    for row in rows:
        if row.get("PRODUCTID") != product_id:
            continue
        # Summary and TAS rows are separate products, never delivery contracts.
        month = str(row.get("DELIVERYMONTH", "")).strip()
        if not re.fullmatch(r"\d{4}", month):
            continue
        year, number = 2000 + int(month[:2]), int(month[2:])
        if not 1 <= number <= 12 or not day.year - 1 <= year <= day.year + 5 or month in seen:
            raise ValueError("invalid contract month")
        name = str(row.get("PRODUCTNAME", "")).strip()
        allowed_names = {
            "SC": {product_name, "中质含硫原油"},
            "FU": {product_name, "燃料油"},
            "BR": {product_name, "丁二烯橡胶", "合成橡胶"},
            "AD": {product_name, "铸造铝合金", "铝合金"},
            "BC": {product_name, "国际铜"},
        }.get(symbol, {product_name})
        if name not in allowed_names:
            raise ValueError("exchange product mismatch")
        seen.add(month)

        def price(key, row=row):
            value = row.get(key)
            return None if value in (None, "", "--") else (_number(value) or None)

        contracts.append(
            {
                "contract": symbol.lower() + month,
                "delivery_month": f"{year:04d}-{number:02d}",
                "close": price("CLOSEPRICE"),
                "settlement": price("SETTLEMENTPRICE"),
                "volume": _number(row.get("VOLUME"), integer=True),
                "open_interest": _number(row.get("OPENINTEREST"), integer=True),
            }
        )
    if not contracts or len(contracts) > 60:
        raise ValueError("missing exchange contracts")
    return contracts


def parse_contracts(raw: bytes, symbol: str, day: date):
    contracts = _parse_contract_rows(_report(raw, day, "o_curinstrument"), symbol, day)
    summary = _contract_summary(contracts)
    return {
        **summary,
        "status": "collected",
        "data_as_of": day.isoformat(),
        "source_url": report_url(symbol, day),
        "body_sha256": hashlib.sha256(raw).hexdigest(),
        "quote_unit": PRICE_UNITS[symbol],
        "unit_reference_url": "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/?query_params=kx",
        "basis": {"status": "not_collected", "reason": "missing_same_date_same_grade_spot_price"},
        "contract_risk": {"status": "not_evaluated", "reason": "latest_contract_and_broker_terms_required"},
        "notice": "同日报告的具体合约结算价；远月减近月是价差，不是现货基差。成交最活跃合约只按该日成交量选取，非交易建议。保证金、交割与经纪商规则另行核对。",
    }


def _contract_summary(contracts):
    contracts = sorted(contracts, key=lambda row: row["delivery_month"])
    # Tie-breaking is deterministic; this is a dated observation, not an order.
    active = max(contracts, key=lambda row: (row["volume"], row["open_interest"], row["contract"]))
    liquid = [row for row in contracts if row["settlement"] and row["volume"] and row["open_interest"]]
    curve = {"status": "insufficient"}
    if len(liquid) >= 2:
        near, far = liquid[:2]
        spread = float(Decimal(str(far["settlement"])) - Decimal(str(near["settlement"])))
        curve = {
            "status": "collected",
            "near_contract": near["contract"],
            "far_contract": far["contract"],
            "near_settlement": near["settlement"],
            "far_settlement": far["settlement"],
            "far_minus_near": spread,
            "shape": "contango" if spread > 0 else "backwardation" if spread < 0 else "flat",
        }
    return {
        "contracts": contracts,
        "active_contract": active["contract"],
        "active_selection": "largest_reported_daily_volume",
        "curve": curve,
    }


def _daily_value(
    contracts,
    *,
    day,
    source_url,
    raw,
    quote_unit,
    notice,
    source_method="GET",
    date_provenance=None,
):
    """Build the shared collected-report shape for one exchange's daily file."""
    value = {
        **_contract_summary(contracts),
        "status": "collected",
        "data_as_of": day.isoformat(),
        "requested_date": day.isoformat(),
        "source_url": source_url,
        "source_method": source_method,
        "transport_authenticated": False,
        "original_verified": False,
        "body_sha256": hashlib.sha256(raw).hexdigest(),
        "quote_unit": quote_unit,
        "basis": {"status": "not_collected", "reason": "missing_same_date_same_grade_spot_price"},
        "contract_risk": {"status": "not_evaluated", "reason": "latest_contract_and_broker_terms_required"},
        "member_positioning": {
            "status": "not_covered",
            "notice": "本适配器只读取该交易所的每日行情表，不读取会员持仓排名。",
        },
        "notice": notice,
    }
    if date_provenance is not None:
        value["date_provenance"] = date_provenance
    return value


def _unavailable_daily(day, source_url, failure):
    return {
        "status": "unavailable",
        "requested_date": day.isoformat(),
        "source_url": source_url,
        "member_positioning": {"status": "unavailable"},
        **failure,
    }


def parse_rankings(raw: bytes, symbol: str, day: date, contract: str):
    if not re.fullmatch(re.escape(symbol.lower()) + r"\d{4}", contract):
        raise ValueError("invalid ranking contract")
    rows = [row for row in _report(raw, day, "o_cursor") if row.get("INSTRUMENTID") == contract]
    result = _parse_ranking_rows(rows, symbol, day, contract)
    if "sides" in result:
        result["body_sha256"] = hashlib.sha256(raw).hexdigest()
    return result


def _parse_ranking_rows(rows, symbol: str, day: date, contract: str):
    base = {
        "data_as_of": day.isoformat(),
        "source_url": report_url(symbol, day, rankings=True),
        "contract": contract,
    }
    ranked, ranks = [], set()
    for row in rows:
        rank = _number(row.get("RANK"), signed=True, integer=True)
        if rank in {-1, 0, 999}:
            continue
        if not 1 <= rank <= 20 or rank in ranks:
            raise ValueError("duplicate or invalid rank")
        ranks.add(rank)
        ranked.append((rank, row))
    if not ranked:
        return {**base, "status": "not_reported"}
    if ranks != set(range(1, len(ranks) + 1)):
        raise ValueError("noncontiguous ranking")
    sides = {}
    for column, side in [(1, "volume"), (2, "long"), (3, "short")]:
        members, ids, ended = [], set(), False
        for rank, row in sorted(ranked):
            name, ident = row.get(f"PARTICIPANTABBR{column}"), row.get(f"PARTICIPANTID{column}")
            quantity, change = row.get(f"CJ{column}"), row.get(f"CJ{column}_CHG")
            # Each column has its own disclosure length. The official report
            # pads shorter lists with four empty strings, not zero positions.
            if (ident, name, quantity, change) == ("", "", "", ""):
                ended = True
                continue
            if (
                ended
                or not isinstance(name, str)
                or not 1 <= len(name.strip()) <= 120
                or not isinstance(ident, str)
                or not ident
                or ident in ids
            ):
                raise ValueError("invalid member column")
            ids.add(ident)
            members.append(
                {
                    "rank": rank,
                    "member": name.strip(),
                    "quantity": _number(quantity, integer=True),
                    "change": _number(change, signed=True, integer=True),
                }
            )
        sides[side] = {
            "status": "collected" if members else "not_reported",
            "ranked_members": len(members),
            "quantity_sum": sum(row["quantity"] for row in members) if members else None,
            "change_sum": sum(row["change"] for row in members) if members else None,
            "members": members,
        }
    return {
        **base,
        "status": "collected" if any(side["ranked_members"] for side in sides.values()) else "not_reported",
        "sides": sides,
        "notice": "分别为成交、持买、持卖排名各列所披露会员的手数合计；三列会员集合不同，未披露会员不视为零。排名变化含样本进出，不等于同一会员持仓变化或资金净流向；不据此推断全市场方向。",
    }


async def _fetch(client, url, deadline, *, method="GET", content=None, headers=None, redirect_not_found=None):
    if deadline <= asyncio.get_running_loop().time():
        raise TimeoutError()
    request_headers = {"Accept-Encoding": "identity"}
    if headers:
        request_headers.update(headers)
    async with asyncio.timeout_at(deadline):
        raw = bytearray()
        client.cookies.clear()
        async with client.stream(method, url, content=content, headers=request_headers) as response:
            if redirect_not_found is not None and response.is_redirect:
                location = str(response.headers.get("location", ""))
                if location.endswith(redirect_not_found):
                    raise ReportNotFound()
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").casefold() != "identity":
                raise ValueError("exchange content encoding")
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > LIMIT:
                    raise ValueError("exchange report size")
                raw.extend(chunk)
        return bytes(raw)


async def read_settlements(client, symbol, day, deadline):
    if symbol == "M":
        from . import dce_futures

        return await dce_futures.read_daily(client, day, deadline)
    from . import cffex_futures, czce_futures, gfex_futures

    for module in (czce_futures, cffex_futures, gfex_futures):
        if symbol in module.PRODUCTS:
            return await module.read_daily(client, symbol, day, deadline)
    if symbol not in HOSTS:
        return {"status": "not_covered", "member_positioning": {"status": "not_covered"}}
    errors = (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError, TimeoutError, RecursionError)
    try:
        raw = await _fetch(client, report_url(symbol, day), deadline)
        value = parse_contracts(raw, symbol, day)
    except errors as error:
        return {
            "status": "unavailable",
            "requested_date": day.isoformat(),
            "source_url": report_url(symbol, day),
            "member_positioning": {"status": "unavailable"},
            **source_failure(error),
        }
    return value


async def read_daily(client, symbol, day, deadline):
    value = await read_settlements(client, symbol, day, deadline)
    if value["status"] != "collected":
        return value
    if symbol not in HOSTS:
        return value
    errors = (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError, TimeoutError, RecursionError)
    attempts = []
    # A trading bulletin can exist during the night session before that day's
    # rankings. Discover up to three distinct dated reports, only after a 404;
    # never retry transport/schema failures or substitute another contract.
    for offset in range(3):
        requested = day - timedelta(days=offset)
        if offset and deadline <= asyncio.get_running_loop().time():
            break
        try:
            ranks = await _fetch(client, report_url(symbol, requested, rankings=True), deadline)
            result = parse_rankings(ranks, symbol, requested, value["active_contract"])
            attempts.append({"requested_date": requested.isoformat(), "status": result["status"]})
            value["member_positioning"] = {**result, "source_attempts": attempts}
            break
        except errors as error:
            failure = source_failure(error)
            attempts.append({"requested_date": requested.isoformat(), "status": "unavailable", **failure})
            value["member_positioning"] = {
                "status": "unavailable",
                "requested_date": requested.isoformat(),
                "source_url": report_url(symbol, requested, rankings=True),
                "contract": value["active_contract"],
                "source_attempts": attempts,
                **failure,
            }
            if failure["error_code"] != "report_not_found":
                break
    return value
