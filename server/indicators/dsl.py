"""User-defined technical/fundamental indicator DSL — whitelist evaluator.

A node is a dict with exactly one key. The key selects an operator or base
indicator; the value is its argument (scalar, list of sub-nodes, or window).
Evaluation is recursive and whitelist-only — there is no eval/exec, so a
malformed DSL cannot execute arbitrary code.

Example — "5日线上穿20日线 且 量>5日均量2倍":
    {"and":[
      {"cross_up":[{"ma":5},{"ma":20}]},
      {"gt":[{"vol"},{"mul":[2,{"ma_vol":5}]}]}
    ]}
"""

import math
import re

import numpy as np
import pandas as pd


class DSLError(Exception):
    """Malformed or non-whitelisted DSL."""


class MissingData(DSLError):
    """Required inputs are unavailable; this is not a negative signal."""


def required_fundamentals(node):
    if isinstance(node, dict):
        fields = {node["fund"]} if isinstance(node.get("fund"), str) else set()
        for value in node.values():
            fields.update(required_fundamentals(value))
        return fields
    if isinstance(node, (list, tuple)):
        return set().union(*(required_fundamentals(value) for value in node))
    return set()


def uses_turnover_rate(node) -> bool:
    if isinstance(node, dict):
        if "turnover_rate" in node:
            return True
        return any(uses_turnover_rate(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_turnover_rate(value) for value in node)
    return False


def uses_vol_ratio(node) -> bool:
    if isinstance(node, dict):
        if "vol_ratio" in node:
            return True
        return any(uses_vol_ratio(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_vol_ratio(value) for value in node)
    return False


def uses_barslast(node) -> bool:
    if isinstance(node, dict):
        if "barslast" in node:
            return True
        return any(uses_barslast(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_barslast(value) for value in node)
    return False


_QUANT_PRO_OPS = frozenset({"turnover_rate", "vol_ratio", "price_pos"})


def uses_quant_pro_dsl(node) -> bool:
    if isinstance(node, dict):
        if _QUANT_PRO_OPS & set(node.keys()):
            return True
        return any(uses_quant_pro_dsl(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_quant_pro_dsl(value) for value in node)
    return False


def _align(df, x):
    """Return x as a Series aligned to df.index (scalars broadcast)."""
    if isinstance(x, pd.Series):
        return x.reindex(df.index)
    return pd.Series([x] * len(df), index=df.index, dtype=float)


# ── base indicators: (df, fund, arg) -> Series ──


def _b_price(df, fund, col):
    if col in df.columns:
        return df[col].astype(float)
    raise DSLError(f"unknown price field: {col!r}")


def _b_ma(df, fund, n):
    return df["close"].rolling(int(n)).mean()


def _b_ema(df, fund, n):
    return df["close"].ewm(span=int(n), adjust=False).mean()


def _b_vol(df, fund, _):
    return df["volume"].astype(float)


def _b_amount(df, fund, _):
    if "amount" in df.columns:
        return df["amount"].astype(float)
    return pd.Series(float("nan"), index=df.index)


def _b_mavol(df, fund, n):
    return df["volume"].rolling(int(n)).mean()


def _b_vol_ratio(df, fund, n):
    win = max(1, int(n) if n not in (None, "", 0) else 5)
    vol = df["volume"].astype(float)
    prior_ma = vol.rolling(win).mean().shift(1)
    series = (vol / prior_ma.replace(0, pd.NA)).astype(float)
    live_vr = (fund or {}).get("live_volume_ratio")
    if (fund or {}).get("apply_live_last_bar") and live_vr is not None and len(series):
        try:
            vrf = float(live_vr)
            if math.isfinite(vrf) and vrf >= 0:
                series = series.copy()
                series.iloc[-1] = vrf
        except (TypeError, ValueError):
            pass
    return series


def _b_turnover_rate(df, fund, _):
    if "turnover_rate" in df.columns and df["turnover_rate"].notna().any():
        series = df["turnover_rate"].astype(float).copy()
    else:
        fs_raw = (fund or {}).get("float_shares")
        float_shares = None
        try:
            if fs_raw is not None and math.isfinite(float(fs_raw)) and float(fs_raw) > 0:
                float_shares = float(fs_raw)
        except (TypeError, ValueError):
            float_shares = None
        if not float_shares:
            raise MissingData("缺少流通股本/换手率数据，无法计算换手率指标")
        series = (df["volume"].astype(float) / float_shares * 100.0).astype(float)
    live_tr = (fund or {}).get("live_turnover_rate")
    if (fund or {}).get("apply_live_last_bar") and live_tr is not None and len(series):
        try:
            trf = float(live_tr)
            if math.isfinite(trf) and trf >= 0:
                series = series.copy()
                series.iloc[-1] = trf
        except (TypeError, ValueError):
            pass
    return series


def _b_price_pos(df, fund, n):
    win = max(2, int(n) if n not in (None, "", 0) else 60)
    min_p = min(win, 10)
    lo = df["low"].astype(float).rolling(win, min_periods=min_p).min()
    hi = df["high"].astype(float).rolling(win, min_periods=min_p).max()
    span = (hi - lo).replace(0, pd.NA)
    pos = ((df["close"].astype(float) - lo) / span * 100.0).astype(float)
    return pos.mask(lo.notna() & hi.notna() & hi.eq(lo), 50.0)


def _b_rsi(df, fund, n):
    delta = df["close"].diff()
    n = int(n)
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)
    gain = pd.Series(float("nan"), index=df.index)
    loss = pd.Series(float("nan"), index=df.index)
    if len(delta) > n:
        # The first n changes seed Wilder's recursive averages at index n.
        gain.iloc[n] = gains.iloc[1 : n + 1].mean(skipna=False)
        loss.iloc[n] = losses.iloc[1 : n + 1].mean(skipna=False)
        for i in range(n + 1, len(delta)):
            gain.iloc[i] = (gain.iloc[i - 1] * (n - 1) + gains.iloc[i]) / n
            loss.iloc[i] = (loss.iloc[i - 1] * (n - 1) + losses.iloc[i]) / n
    rs = gain / loss.where(loss.ne(0))
    result = 100 - 100 / (1 + rs)
    result = result.mask(loss.eq(0) & gain.gt(0), 100)
    return result.mask(loss.eq(0) & gain.eq(0), 50)


def _b_kdj_k(df, fund, n):
    low = df["low"].rolling(int(n)).min()
    high = df["high"].rolling(int(n)).max()
    rsv = (df["close"] - low) / (high - low).replace(0, pd.NA) * 100
    return rsv.ewm(alpha=1 / 3, adjust=False).mean()


def _boll(sign):
    """Build a boll_mid/upper/lower builder. sign: 0 mid, +1 upper, -1 lower."""

    def fn(df, fund, args):
        n = int(args[0]) if isinstance(args, (list, tuple)) else int(args)
        k = float(args[1]) if isinstance(args, (list, tuple)) and len(args) > 1 else 2.0
        mid = df["close"].rolling(n).mean()
        std = df["close"].rolling(n).std()
        if sign == 0:
            return mid
        return mid + sign * k * std

    return fn


def _b_macd_dif(df, fund, args):
    f, s = int(args[0]), int(args[1])
    return df["close"].ewm(span=f, adjust=False).mean() - df["close"].ewm(span=s, adjust=False).mean()


def _b_macd_dea(df, fund, args):
    f, s, sig = int(args[0]), int(args[1]), int(args[2])
    dif = df["close"].ewm(span=f, adjust=False).mean() - df["close"].ewm(span=s, adjust=False).mean()
    return dif.ewm(span=sig, adjust=False).mean()


def _b_codelike(df, fund, prefix):
    ticker = (fund or {}).get("ticker") or df.attrs.get("ticker") or ""
    code = re.sub(r"^(?:sh|sz|bj)\.?|\.?(?:sh|sz|bj)$", "", str(ticker).strip(), flags=re.I)
    matched = bool(code) and code.startswith(str(prefix))
    return pd.Series(matched, index=df.index, dtype="boolean")


def _b_namelike(df, fund, substr):
    name = (fund or {}).get("name") or df.attrs.get("name") or ""
    matched = bool(name) and str(substr).upper() in str(name).upper()
    return pd.Series(matched, index=df.index, dtype="boolean")


_FUNDS = {"pe", "pb", "roe", "revenue_growth", "market_cap", "dividend_yield"}

_BASE = {
    "price": _b_price,
    "ma": _b_ma,
    "ema": _b_ema,
    "vol": _b_vol,
    "amount": _b_amount,
    "ma_vol": _b_mavol,
    "vol_ratio": _b_vol_ratio,
    "turnover_rate": _b_turnover_rate,
    "price_pos": _b_price_pos,
    "rsi": _b_rsi,
    "kdj_k": _b_kdj_k,
    "boll_mid": _boll(0),
    "boll_upper": _boll(1),
    "boll_lower": _boll(-1),
    "macd_dif": _b_macd_dif,
    "macd_dea": _b_macd_dea,
    "codelike": _b_codelike,
    "namelike": _b_namelike,
}


# ── operators ──


def _cross_up(df, a, b):
    return _comparison(a, b, "gt") & _comparison(a.shift(1), b.shift(1), "le")


def _cross_down(df, a, b):
    return _comparison(a, b, "lt") & _comparison(a.shift(1), b.shift(1), "ge")


def _comparison(a, b, method):
    return getattr(a, method)(b).astype("boolean").mask(a.isna() | b.isna(), pd.NA)


def _truth(value):
    return value.ne(0).astype("boolean").mask(value.isna(), pd.NA)


def _barslast(df, cond):
    truth = _truth(cond).fillna(False).to_numpy(dtype=bool)
    result = np.full(len(df), np.nan)
    last_true = None
    for i, active in enumerate(truth):
        if active:
            last_true = i
        if last_true is not None:
            result[i] = i - last_true
    return pd.Series(result, index=df.index)


def _ztprice(df, prev, rate):
    return np.floor(prev.astype(float) * (1.0 + rate.astype(float)) * 100.0 + 0.5 + 1e-9) / 100.0


def _dtprice(df, prev, rate):
    return np.floor(prev.astype(float) * (1.0 - rate.astype(float)) * 100.0 + 0.5 + 1e-9) / 100.0


def _if_else(df, cond, a, b):
    truth = _truth(cond)
    dtype = "boolean" if is_signal(a) and is_signal(b) else float
    return a.astype(dtype).where(truth, b.astype(dtype)).mask(truth.isna())


def _ref(df, a, n):
    if isinstance(n, int):
        if n < 0:
            raise DSLError("ref offset must be nonnegative")
        return a.shift(n)

    offsets = np.trunc(n.to_numpy(dtype=float, na_value=np.nan))
    positions = np.arange(len(df))
    valid = np.isfinite(offsets) & (offsets >= 0) & (offsets <= positions)
    take = positions[valid] - offsets[valid].astype(int)
    result = (
        pd.Series(pd.NA, index=df.index, dtype="boolean")
        if is_signal(a)
        else pd.Series(np.nan, index=df.index)
    )
    result.iloc[positions[valid]] = a.iloc[take].array
    return result


def _rolling_extreme(df, a, n, *, highest):
    if isinstance(n, int):
        if n < 1:
            raise DSLError("highest and lowest windows must be positive")
        rolling = a.rolling(n)
        return rolling.max() if highest else rolling.min()

    windows = n.to_numpy(dtype=float, na_value=np.nan)
    values = a.to_numpy(dtype=float, na_value=np.nan)
    reduce_window = np.nanmax if highest else np.nanmin
    result = np.full(len(df), np.nan)
    for i in np.flatnonzero(np.isfinite(windows) & (windows >= 0)):
        w = int(windows[i])
        start = max(0, i - w + 1) if w else 0
        window = values[start : i + 1]
        if not np.isnan(window).all():
            result[i] = reduce_window(window)
    return pd.Series(result, index=df.index)


def _to_int(node):
    """Extract an int window from a const node or raw number."""
    if isinstance(node, pd.Series):
        s = node.dropna()
        if len(s):
            return int(s.iloc[-1])
    if isinstance(node, dict) and "const" in node:
        return int(node["const"])
    if isinstance(node, (int, float)):
        return int(node)
    raise DSLError(f"expected a window size, got {node!r}")


def _to_float(node):
    """Extract a float from a const/param node result or raw scalar."""
    if isinstance(node, pd.Series):
        return float(node.dropna().iloc[-1]) if len(node.dropna()) else 0.0
    if isinstance(node, (int, float)):
        return float(node)
    raise DSLError(f"expected a scalar, got {node!r}")


# operator -> (arity, fn). fn takes (df, *aligned_or_int_args).
_OPS = {
    # arithmetic
    "add": (2, lambda df, a, b: a + b),
    "sub": (2, lambda df, a, b: a - b),
    "mul": (2, lambda df, a, b: a * b),
    "div": (2, lambda df, a, b: a / b.replace(0, pd.NA)),
    # comparison -> bool
    "gt": (2, lambda df, a, b: _comparison(a, b, "gt")),
    "lt": (2, lambda df, a, b: _comparison(a, b, "lt")),
    "ge": (2, lambda df, a, b: _comparison(a, b, "ge")),
    "le": (2, lambda df, a, b: _comparison(a, b, "le")),
    "eq": (2, lambda df, a, b: _comparison(a, b, "eq")),
    # logic
    "and": (2, lambda df, a, b: _truth(a) & _truth(b)),
    "or": (2, lambda df, a, b: _truth(a) | _truth(b)),
    "not": (1, lambda df, a: ~_truth(a)),
    "if_else": (3, _if_else),
    # time-series events
    "cross_up": (2, _cross_up),
    "cross_down": (2, _cross_down),
    "series_ma": (2, lambda df, a, n: a.rolling(_to_int(n)).mean()),
    "series_ema": (2, lambda df, a, n: a.ewm(span=_to_int(n), adjust=False).mean()),
    "highest": (2, lambda df, a, n: _rolling_extreme(df, a, n, highest=True)),
    "lowest": (2, lambda df, a, n: _rolling_extreme(df, a, n, highest=False)),
    "ref": (2, _ref),
    "barslast": (1, _barslast),
    "ztprice": (2, _ztprice),
    "dtprice": (2, _dtprice),
    "pct_change": (2, lambda df, a, n: (a / a.shift(_to_int(n)) - 1) * 100),
    "slope": (2, lambda df, a, n: a - a.shift(_to_int(n))),
    "count": (2, lambda df, a, n: _truth(a).rolling(_to_int(n)).sum()),
    "within": (2, lambda df, a, n: _truth(a).rolling(_to_int(n)).max().astype("Float64").astype("boolean")),
    "range_pct": (
        2,
        lambda df, a, n: (
            (a.rolling(_to_int(n)).max() - a.rolling(_to_int(n)).min()) / a.replace(0, pd.NA) * 100
        ),
    ),
}
_DYNAMIC_WINDOWS = {"ref", "highest", "lowest"}


def _param_value(arg, params):
    if isinstance(arg, str):
        key, default = arg, None
    elif isinstance(arg, (list, tuple)) and arg:
        key, default = str(arg[0]), arg[1] if len(arg) > 1 else None
    elif isinstance(arg, dict):
        key, default = str(arg.get("key", "")), arg.get("default")
    else:
        raise DSLError(f"invalid param node: {arg!r}")
    if not key:
        raise DSLError("empty param key")
    return params.get(key, default)


def _resolve_base_arg(arg, df, fund, params):
    """Resolve param nodes nested inside base indicator arguments.

    Base indicators accept scalar/window arguments instead of full expression
    nodes, so parameterized forms like {"ma":{"param":["window", 20]}} need a
    light pre-pass before calling the indicator builder.
    """
    if isinstance(arg, dict):
        if set(arg.keys()) == {"param"}:
            val = _param_value(arg["param"], params)
            if val is None:
                raise DSLError(f"missing param: {arg['param']!r}")
            return val
        return {k: _resolve_base_arg(v, df, fund, params) for k, v in arg.items()}
    if isinstance(arg, list):
        return [_resolve_base_arg(v, df, fund, params) for v in arg]
    if isinstance(arg, tuple):
        return tuple(_resolve_base_arg(v, df, fund, params) for v in arg)
    return arg


def eval_node(node, df, fund, params=None):
    """Recursively evaluate a DSL node against df (OHLCV) + fund (dict)."""
    if params is None:
        params = {}
    # Bare scalars (e.g. the `2` in {"mul":[2, {...}]}) are treated as constants.
    if isinstance(node, bool):
        return _align(df, node)
    if isinstance(node, (int, float)):
        return _align(df, node)
    if not isinstance(node, dict) or len(node) != 1:
        raise DSLError(f"invalid node: {node!r}")
    op, arg = next(iter(node.items()))

    if op == "const":
        return _align(df, arg)
    if op == "param":
        val = _param_value(arg, params)
        if val is None:
            raise DSLError(f"missing param: {arg!r}")
        return _align(df, val)
    if op == "fund":
        if arg not in _FUNDS:
            raise DSLError(f"unknown fundamental: {arg!r}")
        v = fund.get(arg)
        return pd.Series([float("nan") if v in (None, "") else float(v)] * len(df), index=df.index)
    if op in _BASE:
        return _BASE[op](df, fund, _resolve_base_arg(arg, df, fund, params))
    if op in _OPS:
        arity, fn = _OPS[op]
        if not isinstance(arg, list) or len(arg) != arity:
            raise DSLError(f"{op!s} expects {arity:d} args, got {arg!r}")
        vals = [eval_node(a, df, fund, params) for a in arg]
        aligned = [_align(df, v) for v in vals]
        if op in _DYNAMIC_WINDOWS:
            window = arg[1]
            if isinstance(window, (int, float)) or (
                isinstance(window, dict) and window.keys() in ({"const"}, {"param"})
            ):
                return fn(df, aligned[0], _to_int(aligned[1]))
        return fn(df, *aligned)
    raise DSLError(f"unknown operator: {op!r}")


def evaluate(dsl, df, fund=None, params=None):
    """Evaluate the top-level DSL node. Returns a pd.Series.

    Raises DSLError on any malformed/non-whitelisted node. ``df`` must have
    columns open/high/low/close/volume; ``fund`` is a dict of fundamentals.
    """
    if fund is None:
        fund = {}
    missing = []
    for field in required_fundamentals(dsl):
        if field not in _FUNDS:
            raise DSLError(f"unknown fundamental: {field!r}")
        try:
            valid = math.isfinite(float(fund.get(field)))
        except (TypeError, ValueError):
            valid = False
        if not valid:
            missing.append(field)
    if missing:
        raise MissingData("缺少指标所需基本面数据: " + ", ".join(sorted(missing)))
    for col in ("close", "high", "low", "volume"):
        if col not in df.columns:
            raise DSLError(f"df missing column: {col!s}")
    return eval_node(dsl, df, fund, params or {})


def is_signal(dsl_result):
    """A signal is a boolean Series; a plot is numeric."""
    return str(dsl_result.dtype).startswith("bool")


def validate(dsl, params=None):
    """Dry-run a DSL against synthetic OHLCV + fundamentals. Returns True iff
    it evaluates without DSLError (i.e. only uses whitelisted ops/base)."""
    n = 60
    df = pd.DataFrame(
        {
            "open": np.linspace(10, 15, n),
            "high": np.linspace(11, 16, n),
            "low": np.linspace(9, 14, n),
            "close": np.linspace(10, 15, n),
            "volume": np.linspace(1e6, 2e6, n),
            "amount": np.linspace(1e7, 2e7, n),
        }
    )
    fund = {k: 10.0 for k in _FUNDS}
    fund.update(float_shares=1e8, ticker="600519", name="示例股份")
    try:
        r = evaluate(dsl, df, fund, params or {})
        return isinstance(r, pd.Series)
    except DSLError:
        return False
