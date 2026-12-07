"""Indicator DSL evaluator — whitelist + correctness."""

import numpy as np
import pandas as pd
import pytest

from server.indicators.dsl import DSLError, evaluate, is_signal, validate
from server.indicators.formula import compile_formula, formula_history, looks_like_formula


def _df():
    # flat then jump → ma5 crosses above ma20 after step 30
    close = np.array([10.0] * 30 + [15.0] * 30)
    return pd.DataFrame(
        {
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": np.linspace(1e6, 3e6, 60),
        }
    )


def test_ma_evaluates():
    s = evaluate({"ma": 5}, _df())
    assert len(s) == 60
    assert s.tail(10).notna().all()


def test_missing_amount_stays_unknown_through_comparison_and_negation():
    frame = _df()
    assert evaluate({"amount": 0}, frame).isna().all()
    assert evaluate({"not": [{"gt": [{"amount": 0}, 100]}]}, frame).isna().all()
    frame["amount"] = [0.0] + [float("nan")] * (len(frame) - 1)
    actual = evaluate({"amount": 0}, frame)
    assert actual.iloc[0] == 0 and actual.iloc[1:].isna().all()


def test_cross_up_is_signal_and_fires():
    s = evaluate({"cross_up": [{"ma": 5}, {"ma": 20}]}, _df())
    assert is_signal(s)
    assert bool(s.any())  # the jump causes a crossover


@pytest.mark.parametrize(
    ("phrase", "operator"),
    [
        ("KDJ 金叉", "cross_up"),
        ("KDJ死叉", "cross_down"),
        ("均线多头排列", "and"),
        ("站上20日线", "gt"),
        ("收盘价跌破20日线", "cross_down"),
    ],
)
def test_common_indicator_phrases_use_local_rules(monkeypatch, phrase, operator):
    from server.indicators.translator import translate
    from server.services import auxiliary_model

    def forbidden(*args, **kwargs):
        pytest.fail("Known rules must remain local")

    monkeypatch.setattr(auxiliary_model, "run_text", forbidden)
    result = translate(phrase)
    assert result["source"] == "rule"
    assert result["kind"] == "signal"
    assert result["dsl"].keys() == {operator}
    params = {item["key"]: item["value"] for item in result["params"]["items"]}
    assert validate(result["dsl"], params)

    close = np.array([10.0] * 20 + [15.0] * 10 + [12.0] * 10 + [8.0] * 20)
    frame = _df().assign(close=close, open=close, high=close + 0.5, low=close - 0.5)
    signals = evaluate(result["dsl"], frame, params=params)
    assert is_signal(signals) and bool(signals.any())


def test_and_combination_evaluates():
    dsl = {
        "and": [
            {"cross_up": [{"ma": 5}, {"ma": 20}]},
            {"gt": [{"vol": 0}, {"mul": [2, {"ma_vol": 5}]}]},
        ]
    }
    s = evaluate(dsl, _df())
    assert is_signal(s)


def test_plot_kind_is_numeric():
    s = evaluate({"macd_dif": [12, 26]}, _df())
    assert not is_signal(s)


def test_fundamental_broadcast():
    s = evaluate({"gt": [{"fund": "pe"}, {"const": 20}]}, _df(), {"pe": 30})
    assert is_signal(s) and bool(s.all())


def test_unknown_operator_rejected():
    with pytest.raises(DSLError):
        evaluate({"eval": "__import__('os').system('rm -rf /')"}, _df())


def test_validate_good():
    assert validate({"cross_up": [{"ma": 5}, {"ma": 20}]}) is True


def test_validate_bad():
    assert validate({"exec": ["malicious"]}) is False


def test_parameterized_base_indicator_arguments():
    dsl = {"cross_up": [{"ma": {"param": ["fast", 5]}}, {"ma": {"param": ["slow", 20]}}]}
    s = evaluate(dsl, _df(), params={"fast": 5, "slow": 20})
    assert is_signal(s)
    assert bool(s.any())
    assert validate(dsl, {"fast": 5, "slow": 20}) is True


def test_extended_time_series_ops():
    df = _df()
    pct = evaluate({"pct_change": [{"price": "close"}, 5]}, df)
    assert pct.iloc[-1] == 0
    cnt = evaluate({"count": [{"gt": [{"price": "close"}, {"const": 12}]}, 10]}, df)
    assert cnt.iloc[-1] == 10
    recent = evaluate({"within": [{"cross_up": [{"ma": 5}, {"ma": 20}]}, 30]}, df)
    assert bool(recent.iloc[-1])


def _ma_stack_volume_dsl():
    return {
        "and": [
            {
                "and": [
                    {
                        "within": [
                            {"cross_up": [{"ma": {"param": ["fast", 5]}}, {"ma": {"param": ["mid", 10]}}]},
                            {"param": ["sync_window", 1]},
                        ]
                    },
                    {
                        "within": [
                            {"cross_up": [{"ma": {"param": ["mid", 10]}}, {"ma": {"param": ["slow", 20]}}]},
                            {"param": ["sync_window", 1]},
                        ]
                    },
                ]
            },
            {
                "gt": [
                    {"vol": 0},
                    {
                        "mul": [
                            {"param": ["multiplier", 3]},
                            {"ref": [{"ma_vol": {"param": ["baseline_window", 5]}}, 1]},
                        ]
                    },
                ]
            },
        ]
    }


def test_ma_stack_volume_combines_three_conditions_and_excludes_current_volume():
    close = np.array([10.0] * 30 + [30.0])
    df = pd.DataFrame(
        {
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": np.array([100.0] * 30 + [301.0]),
        }
    )
    params = {
        "fast": 5,
        "mid": 10,
        "slow": 20,
        "sync_window": 1,
        "baseline_window": 5,
        "multiplier": 3,
    }

    result = evaluate(_ma_stack_volume_dsl(), df, params=params)
    assert is_signal(result)
    assert bool(result.iloc[-1])
    assert validate(_ma_stack_volume_dsl(), params)

    df.loc[df.index[-1], "volume"] = 300.0
    strict_result = evaluate(_ma_stack_volume_dsl(), df, params=params)
    assert not bool(strict_result.iloc[-1])


def test_natural_language_composite_translation_keeps_all_three_conditions():
    from server.indicators.translator import _rule_translate

    translated = _rule_translate("5日线上穿10日线，10日线上穿20日线，日成交量大于前五日的3倍")
    assert translated is not None
    assert translated["name"] == "多级均线放量共振(5/10/20)"
    values = {item["key"]: item["value"] for item in translated["params"]["items"]}
    assert values == {
        "fast": 5,
        "mid": 10,
        "slow": 20,
        "sync_window": 1,
        "baseline_window": 5,
        "multiplier": 3.0,
    }
    assert translated["dsl"]["and"][0]["and"][0]["within"][0]["cross_up"]
    volume_rhs = translated["dsl"]["and"][1]["gt"][1]["mul"][1]
    assert volume_rhs["ref"][1] == 1


def test_rsi14_wilder_reversal_reference():
    close = [
        10.0,
        10.5,
        11.0,
        11.5,
        12.0,
        12.5,
        13.0,
        13.5,
        14.0,
        14.5,
        15.0,
        15.5,
        16.0,
        16.5,
        15.5,
        14.0,
        12.5,
        11.0,
        10.0,
        9.5,
    ]
    actual = evaluate({"rsi": 14}, pd.DataFrame({"close": close, "high": close, "low": close, "volume": 1.0}))
    assert actual.iloc[:14].isna().all()
    assert actual.iloc[14:].tolist() == pytest.approx(
        [86.6667, 71.3080, 59.8801, 51.0665, 46.1859, 43.9254], abs=1e-3
    )


def test_turnover_rate_vol_ratio_and_price_pos_dsl():
    from server.indicators.dsl import MissingData

    df = pd.DataFrame(
        {
            "open": [10.0] * 9 + [10.2],
            "high": [10.5] * 9 + [11.0],
            "low": [9.5] * 9 + [10.1],
            "close": [10.0] * 9 + [10.9],
            "volume": [1_000_000.0] * 9 + [3_200_000.0],
        }
    )
    with pytest.raises(MissingData):
        evaluate({"gt": [{"turnover_rate": 0}, 6]}, df, {})

    dsl = {
        "and": [
            {
                "and": [
                    {"gt": [{"vol": 0}, {"ma_vol": 5}]},
                    {"gt": [{"turnover_rate": 0}, 6]},
                ]
            },
            {
                "and": [
                    {"ge": [{"vol_ratio": 5}, 2.8]},
                    {"le": [{"vol_ratio": 5}, 3.8]},
                ]
            },
        ]
    }
    # float_shares = 50,000,000 -> last bar turnover_rate = 3.2M / 50M * 100 = 6.4%, vol_ratio = 3.2
    res = evaluate(dsl, df, {"float_shares": 50_000_000.0})
    assert is_signal(res)
    assert bool(res.iloc[-1]) is True
    assert bool(res.iloc[-2]) is False
    assert validate(dsl) is True

    pos = evaluate({"price_pos": 10}, df)
    assert pos.iloc[-1] == pytest.approx((10.9 - 9.5) / (11.0 - 9.5) * 100.0, abs=1e-3)


def test_rule_translate_volume_above_mavol_and_turnover_formulas():
    from server.indicators.translator import _rule_translate

    mav = _rule_translate("成交量在5日线之上")
    assert mav is not None
    assert mav["name"] == "成交量在5日均量之上"

    typo_tr = _rule_translate("换收率大于6")
    assert typo_tr is not None
    assert {i["key"]: i["value"] for i in typo_tr["params"]["items"]}["turnover_min"] == 6.0

    vr_rng = _rule_translate("量比大于2.8到3.8")
    assert vr_rng is not None
    vr_vals = {i["key"]: i["value"] for i in vr_rng["params"]["items"]}
    assert vr_vals["vol_ratio_min"] == 2.8
    assert vr_vals["vol_ratio_max"] == 3.8

    combo = _rule_translate("换收率大于6，量比大于2.8到3.8，成交量在5日线之上")
    assert combo is not None
    assert combo["name"] == "量价启动严选(换手>6%·量比2.8-3.8·量上5日线)"

    trap = _rule_translate("虚涨诱多")
    assert trap is not None
    assert trap["visual"]["marker"] == "▼"


def test_assignment_formula_compiles_both_signal_clauses():
    from server.indicators.translator import translate

    definition = translate("N:=20;均线:=MA(CLOSE,N);XG:CROSS(C,均线) AND VOL>REF(MA(V,5),1)*2;")
    assert definition["name"] == "XG"
    assert definition["kind"] == "signal"
    assert definition["dsl"] == {
        "and": [
            {"cross_up": [{"price": "close"}, {"ma": 20}]},
            {"gt": [{"vol": 0}, {"mul": [{"ref": [{"ma_vol": 5}, 1]}, {"const": 2}]}]},
        ]
    }


def test_formula_paste_normalizes_multiline_comments_fences_and_punctuation():
    source = """```pascal
{ 指标公式
  含多行注释 }
信号：NAMELIKE（‘股份;AND=&amp;’） AND
C &ge; O AND C &lt; H AND C ≠ L；
```"""
    assert looks_like_formula(source)
    name, kind, dsl = compile_formula(source)
    assert (name, kind, formula_history(dsl)) == ("信号", "signal", 1)
    assert validate(dsl)
    df = _df()
    df.attrs["name"] = "示例股份;and=&"
    assert evaluate(dsl, df).all()


@pytest.mark.parametrize(
    "source",
    [
        "NAMELIKE('')",
        "NAMELIKE('12345678901234567')",
        "CODELIKE(688)",
        "IF(C>O, 'yes', 'no')",
        "NAME: '股份'",
        "COUNT(C>O, BARSLAST(C>O))",
        "HHV(C, 0)",
        "REF(C, -1)",
    ],
)
def test_formula_keeps_argument_and_constant_bounds(source):
    assert compile_formula(source) is None


def test_formula_expansion_remains_bounded():
    definitions = ["A0:=C;", *(f"A{i}:=A{i - 1}+A{i - 1};" for i in range(1, 11))]
    assert compile_formula("".join(definitions[:9])) is not None
    assert compile_formula("".join(definitions)) is None
    assert compile_formula("NOT(" * 42 + "C>O" + ")" * 42) is None


@pytest.mark.parametrize("ticker", ["600519", "sh600519", "sh.600519", "600519.SH"])
def test_codelike_normalizes_market_affixes(ticker):
    df = _df()
    df.attrs["ticker"] = ticker
    _, kind, dsl = compile_formula("CODELIKE('600')")
    result = evaluate(dsl, df)
    assert kind == "signal" and is_signal(result)
    assert result.all()
    assert not evaluate(dsl, df, {"ticker": "sz.300750"}).any()


def test_if_signals_and_plots_preserve_missing_conditions():
    df = _df().iloc[:3].copy()
    df["close"] = [np.nan, 10, 15]
    df.attrs["name"] = "示例股份"
    for source, kind, expected in (
        ("IFF(C>12, NAMELIKE('股份'), CODELIKE('688'))", "signal", [pd.NA, False, True]),
        ("IF(C>12, 1, 0)", "plot", [np.nan, 0.0, 1.0]),
        ("IF(C>12, NAMELIKE('股份'), 0)", "plot", [np.nan, 0.0, 1.0]),
    ):
        assert looks_like_formula(source)
        _, kind_out, dsl = compile_formula(source)
        result = evaluate(dsl, df)
        assert kind_out == kind
        assert is_signal(result) == (kind == "signal")
        pd.testing.assert_series_equal(result, pd.Series(expected, index=df.index, dtype=result.dtype))


@pytest.mark.parametrize(("function", "expected"), [("ZTPRICE", 11.06), ("DTPRICE", 9.05)])
def test_limit_prices_round_half_up_and_preserve_missing_inputs(function, expected):
    df = _df().iloc[:3].copy()
    df["close"] = [10.05, np.nan, 10.05]
    df["volume"] = [0.1, 0.1, np.nan]
    assert looks_like_formula(f"{function}(C,V)")
    _, kind, dsl = compile_formula(f"{function}(C,V)")
    assert kind == "plot"
    np.testing.assert_allclose(evaluate(dsl, df), [expected, np.nan, np.nan])


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("BARSLAST(V>0)", [np.nan, np.nan, 0, 1, 2, 0, 1]),
        ("REF(C,BARSLAST(V>0))", [np.nan, np.nan, 20, 20, 20, 16, 16]),
        ("HHV(C,BARSLAST(V>0))", [np.nan, np.nan, 20, 13, 15, 20, 9]),
        ("LLV(C,BARSLAST(V>0))", [np.nan, np.nan, 10, 13, 13, 10, 9]),
    ],
)
def test_dynamic_windows_use_each_bars_offset_and_index(source, expected):
    df = _df().iloc[:7].copy()
    df.index = pd.Index([2, 4, 6, 8, 10, 12, 14])
    df["close"] = [np.nan, 10, 20, 13, 15, 16, 9]
    df["volume"] = [np.nan, 0, 1, 0, np.nan, 1, 0]
    _, kind, dsl = compile_formula(source)
    result = evaluate(dsl, df)
    assert kind == "plot" and not is_signal(result)
    assert result.index.equals(df.index)
    assert formula_history(dsl) == 60
    np.testing.assert_allclose(result, expected)


def test_dynamic_ref_preserves_nullable_signals_and_rejects_invalid_offsets():
    df = _df().iloc[:6].copy()
    df["close"] = [10, np.nan, 20, 21, 22, 23]
    df["volume"] = [-1, 0, 1.9, 4, np.inf, np.nan]
    _, kind, dsl = compile_formula("REF(C>12,V)")
    result = evaluate(dsl, df)
    assert kind == "signal" and is_signal(result)
    pd.testing.assert_series_equal(result, pd.Series([pd.NA] * len(df), index=df.index, dtype="boolean"))
    df.loc[2, "volume"] = 2.9
    df.loc[3, "volume"] = 1
    result = evaluate(dsl, df)
    pd.testing.assert_series_equal(
        result, pd.Series([pd.NA, pd.NA, False, True, pd.NA, pd.NA], index=df.index, dtype="boolean")
    )


@pytest.mark.parametrize("function", ["REF", "HHV", "LLV"])
def test_validate_accepts_dynamic_windows_with_no_true_bars(function):
    _, _, dsl = compile_formula(f"{function}(C,BARSLAST(V<0))")
    assert validate(dsl)
    assert evaluate(dsl, _df()).isna().all()


def test_static_and_parameter_windows_keep_strict_minimum_periods():
    df = _df()
    for op in ("highest", "lowest"):
        dsl = {op: [{"price": "close"}, {"param": ["window", 2]}]}
        result = evaluate(dsl, df)
        assert pd.isna(result.iloc[0]) and result.iloc[1] == 10.0
        with pytest.raises(DSLError):
            evaluate(dsl, df, params={"window": 0})
    result = evaluate({"ref": [{"price": "close"}, {"const": 0}]}, df)
    pd.testing.assert_series_equal(result, df["close"])


def test_natural_volume_breakout_preserves_price_and_volume():
    from server.indicators.translator import translate

    definition = translate("放量突破20日线")
    price, volume = definition["dsl"]["and"]
    assert "cross_up" in price
    assert "gt" in volume
    assert {item["key"]: item["value"] for item in definition["params"]["items"]} == {
        "window": 20,
        "baseline_window": 5,
        "multiplier": 2,
    }


async def test_scan_combines_indicators_with_independent_parameters():
    from server.indicators import scanner

    primary = {
        "id": "minimum-price",
        "name": "价格下限",
        "kind": "signal",
        "dsl": {"gt": [{"price": "close"}, {"param": ["threshold", 11]}]},
        "params": {"items": [{"key": "threshold", "value": 11}]},
    }
    secondary = {
        "id": "maximum-price",
        "name": "价格上限",
        "kind": "signal",
        "dsl": {"lt": [{"price": "close"}, {"param": ["threshold", 19]}]},
        "params": {"items": [{"key": "threshold", "value": 19}]},
    }
    tickers = ["000001", "600000"]
    job = scanner.create_job("owner", primary, {"scope": "custom", "tickers": tickers, "exclude_st": False})

    async def build_df(ticker, *args, **kwargs):
        frame = _df()
        frame["t"] = np.arange(len(frame)) + 1793404800
        frame["close"] = 12 if ticker == tickers[0] else 20
        return frame, {}

    await scanner._run_job(job, primary, build_df, (secondary,))
    finished = scanner.get_job(job["id"], "owner")
    assert finished["status"] == "completed"
    assert finished["total"] == finished["processed"] == 2
    assert [row["ticker"] for row in finished["matches"]] == [tickers[0]]


def test_parse_tencent_quote_metrics_extracts_turnover_and_vol_ratio():
    from server.market.tencent_provider import parse_tencent_quote_metrics

    fields = [""] * 52
    fields[1] = "浪潮信息"
    fields[2] = "000977"
    fields[3] = "50.00"
    fields[4] = "48.00"
    fields[6] = "640000"  # lots -> 64,000,000 shares
    fields[30] = "20261127150003"
    fields[37] = "320000"  # 10k CNY -> 3.2B CNY
    fields[38] = "6.40"
    fields[44] = "500.00"  # 50B CNY float mcap -> 1,000,000,000 shares
    fields[49] = "3.15"

    m = parse_tencent_quote_metrics(fields)
    assert m["turnover_rate"] == pytest.approx(6.40)
    assert m["volume_ratio"] == pytest.approx(3.15)
    assert m["float_market_cap"] == pytest.approx(500.0)
    assert m["float_shares"] == pytest.approx(1_000_000_000.0)
