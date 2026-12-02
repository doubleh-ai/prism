"""Deterministic deep card insights for Spot Basis, Warrant Inventory, Technical Matrix, and Member Rankings.

Strictly derives plain-Chinese analytical explanations from verified ``collected`` observations on a futures
card without inventing missing numbers or issuing trading instructions.
"""

from __future__ import annotations

import math
from typing import Any

from . import futures_ontology

# Verified CZCE standard warrant ("张") -> physical quantity conversion notes
CZCE_WARRANT_LOT_NOTES: dict[str, tuple[float, str]] = {
    "CF": (40.0, "吨（1张标准仓单≈185包≈8手期货≈40吨皮棉）"),
    "SR": (10.0, "吨（1张=10吨白糖）"),
    "TA": (5.0, "吨（1张=5吨PTA）"),
    "MA": (10.0, "吨（1张=10吨甲醇）"),
    "FG": (20.0, "吨（1张=20吨平板玻璃）"),
    "SA": (20.0, "吨（1张=20吨纯碱）"),
    "SH": (30.0, "吨（1张=30吨折百烧碱）"),
    "UR": (20.0, "吨（1张=20吨尿素）"),
    "OI": (10.0, "吨（1张=10吨菜籽油）"),
    "RM": (10.0, "吨（1张=10吨菜籽粕）"),
    "PF": (5.0, "吨（1张=5吨涤纶短纤）"),
    "PK": (5.0, "吨（1张=5吨花生仁）"),
    "CJ": (5.0, "吨（1张=5吨红枣）"),
}


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _fmt(v: float | None, digits: int = 2) -> str:
    if v is None:
        return "—"
    if abs(v) >= 1000 and digits <= 2 and v == round(v, 0):
        return f"{int(round(v)):,}"
    s = f"{v:.{digits}f}".rstrip("0").rstrip(".")
    return s or "0"


def build_basis_insight(symbol: str, card: dict) -> dict | None:
    basis_obs = card.get("basis") or {}
    if basis_obs.get("status") != "collected" or not isinstance(basis_obs.get("values"), dict):
        return None
    v = basis_obs["values"]
    spot = _num(v.get("spot_price"))
    fut = _num(v.get("futures_price"))
    basis = _num(v.get("basis"))
    rate = _num(v.get("basis_rate_pct"))
    if rate is None:
        rate = _num(v.get("basis_pct"))
    if rate is None and spot and spot > 0 and basis is not None:
        rate = (basis / spot) * 100.0
    unit = str(v.get("quote_unit") or "")
    contract = str(v.get("futures_contract") or "主力合约").upper()
    if spot is None or fut is None or basis is None or rate is None:
        return None

    meta = futures_ontology.get(symbol)
    seasonal = meta.seasonal_anchor if meta else ""

    if rate >= 5.0:
        badge, tone = f"深度现货升水 (+{rate:.2f}%)", "bull"
        level_text = (
            f"现货报价 {_fmt(spot)} {unit} 显著高于 {contract} 期货价 {_fmt(fut)} {unit}，"
            f"基差 +{_fmt(basis)} {unit}（基差率 +{rate:.2f}%），处于深度现货升水 / 期货深贴水（Back）状态。"
        )
        why_text = (
            f"现货代表即期流通货源成交价，{contract} 代表远期交割预期：当前正基差偏大，通常源于即期上游挺价惜售、刚需拿货支撑现货，"
            f"而期货盘面提前计入了远期新产上市增量、移仓换月或宏观需求走弱折价"
            + (f"（品种季节锚：{seasonal}）。" if seasonal else "。")
        )
        impact_text = (
            "高正基差为期货下方构筑『现货安全垫』（裸空在低位面临交割亏损风险）。越临近交割月期现必然收敛："
            "若后续现货报价稳住不跌，期货易向上补涨修复贴水（偏多支撑）；若终端需求证伪导致现货松动降价，则向期货靠拢。"
        )
    elif rate >= 1.5:
        badge, tone = f"温和现货升水 (+{rate:.2f}%)", "bull"
        level_text = (
            f"现货价 {_fmt(spot)} {unit} 高于 {contract} 期价 {_fmt(fut)} {unit}，"
            f"基差 +{_fmt(basis)} {unit}（+{rate:.2f}%），处于温和现货升水（盘面轻度贴水）健康区间。"
        )
        why_text = (
            f"即期现货端供需相对平衡偏紧，贸易商与上游厂家报价坚挺，而远月 {contract} 保留了一定的宏观与远期供给不确定性折价"
            + (f"（季节节奏：{seasonal}）。" if seasonal else "。")
        )
        impact_text = (
            "适度正基差说明盘面未透支乐观预期，下跌有现货成本托底；若后续去库配合，期价具备向上收基差弹性。"
        )
    elif rate > -1.5:
        badge, tone = f"期现基本平水 ({rate:+.2f}%)", "neutral"
        level_text = (
            f"现货价 {_fmt(spot)} {unit} 与 {contract} 期价 {_fmt(fut)} {unit} 接近，"
            f"基差 {basis:+.2f} {unit}（{rate:+.2f}%），处于期现平水均衡带。"
        )
        why_text = "盘面价格与即期现货主流报价高度一致，市场对短期供需没有明显升贴水背离计价，无风险期现套利空间较窄。"
        impact_text = "平水状态下盘面缺乏单边基差修复驱动，后续方向主要取决于新增供需边际变化（库存去化斜率或产业政策催化）。"
    elif rate > -5.0:
        badge, tone = f"期货升水结构 ({rate:+.2f}%)", "bear"
        level_text = (
            f"现货价 {_fmt(spot)} {unit} 低于 {contract} 期价 {_fmt(fut)} {unit}，"
            f"基差 {_fmt(basis)} {unit}（{rate:.2f}%），呈期货升水（Contango 正向市场）结构。"
        )
        why_text = (
            "远月期货价格包含了仓储费、资金利息等持仓成本，或盘面提前交易远期旺季补库/减产预期，而当下即期现货走货偏缓、跟涨滞后"
            + (f"（季节节奏：{seasonal}）。" if seasonal else "。")
        )
        impact_text = "期货升水达到覆盖仓储利息成本时，容易吸引产业持货商『买现货、空期货』锁利交割（正套盘入场），对盘面上方形成套保压制，需现货放量补涨才能消化升水。"
    else:
        badge, tone = f"深度期货升水 ({rate:+.2f}%)", "bear"
        level_text = (
            f"现货价 {_fmt(spot)} {unit} 大幅低于 {contract} 期价 {_fmt(fut)} {unit}，"
            f"基差 {_fmt(basis)} {unit}（{rate:.2f}%），处于深度期货升水（高溢价）区间。"
        )
        why_text = "即期现货库存消化承压或处于消费淡季低谷，而期货盘面强烈计价远期减产、政策刺激或季节性反转预期，导致期现显著劈叉。"
        impact_text = "深度负基差打开了无风险期现正套窗口（交割库注册仓单抛盘意愿极强）；若后续现货迟迟不跟涨，需警惕盘面高位回落向现货回归。"

    return {
        "badge": badge,
        "tone": tone,
        "basis_rate_pct": round(rate, 2),
        "level_summary": level_text,
        "why_exists": why_text,
        "market_impact": impact_text,
    }


def build_inventory_insight(symbol: str, card: dict) -> dict | None:
    inv_obs = card.get("inventory") or {}
    if inv_obs.get("status") != "collected" or not isinstance(inv_obs.get("values"), dict):
        return None
    v = inv_obs["values"]
    qty = _num(v.get("quantity"))
    chg = _num(v.get("change"))
    unit = str(v.get("unit") or "")
    if qty is None or chg is None:
        return None

    basis_obs = card.get("basis") or {}
    b_vals = (basis_obs.get("values") or {}) if basis_obs.get("status") == "collected" else {}
    basis_rate = _num(b_vals.get("basis_rate_pct"))
    if basis_rate is None and _num(b_vals.get("spot_price")) and _num(b_vals.get("basis")) is not None:
        basis_rate = (float(b_vals["basis"]) / float(b_vals["spot_price"])) * 100.0

    conv_note = ""
    if unit == "张" and symbol.upper() in CZCE_WARRANT_LOT_NOTES:
        mult, desc = CZCE_WARRANT_LOT_NOTES[symbol.upper()]
        est_tons = int(round(qty * mult))
        conv_note = f"折合实物约 {est_tons:,} {desc}"

    if qty == 0:
        badge, tone = "零注册仓单 · 无实盘交割压制", "bull"
        status_text = (
            f"当前交易所已注册标准仓单为 0 {unit}（日变化 {_fmt(chg, 0)} {unit}），交割库暂无显性实盘筹码。"
        )
    elif chg < 0:
        pct_delta = abs(chg) / max(1.0, qty - chg) * 100.0
        badge, tone = f"仓单去化 ({_fmt(chg, 0)} {unit})", "bull"
        status_text = (
            f"当前标准仓单 {_fmt(qty, 0)} {unit}"
            + (f"（{conv_note}）" if conv_note else "")
            + f"，较上期减少 {_fmt(abs(chg), 0)} {unit}（降幅 {pct_delta:.1f}%），显示下游或贸易商正在注销仓单提货。"
        )
    elif chg > 0:
        pct_delta = chg / max(1.0, qty - chg) * 100.0 if qty > chg else 100.0
        badge, tone = f"仓单增加 (+{_fmt(chg, 0)} {unit})", "bear"
        status_text = (
            f"当前标准仓单 {_fmt(qty, 0)} {unit}"
            + (f"（{conv_note}）" if conv_note else "")
            + f"，较上期增加 +{_fmt(chg, 0)} {unit}（增幅 {pct_delta:.1f}%），上游/贸易商正将现货注册进交割库。"
        )
    else:
        badge, tone = f"仓单持平 ({_fmt(qty, 0)} {unit})", "neutral"
        status_text = (
            f"当前标准仓单 {_fmt(qty, 0)} {unit}"
            + (f"（{conv_note}）" if conv_note else "")
            + "，较上一交易日持平（0 变化），短期交割库进出处于观望平衡。"
        )

    if basis_rate is not None and basis_rate >= 2.5:
        if chg <= 0:
            impact_text = (
                f"【期现仓单共振解读】当前现货升水 +{basis_rate:.2f}% 且仓单未增（{_fmt(chg, 0)} {unit}）："
                "产业卖方在现货市场直接出货比盘面交割更划算，新注册仓单动力不足，近月盘面实盘交割抛压较轻，空头缺乏低价仓单筹码。"
            )
        else:
            impact_text = (
                f"【异动信号提示】尽管现货升水 +{basis_rate:.2f}%，但注册仓单逆势增加 +{_fmt(chg, 0)} {unit}，"
                "说明部分现货商开始借助交割渠道兑现库存，需留意现货挺价松动信号。"
            )
    elif basis_rate is not None and basis_rate <= -2.0:
        if chg > 0:
            impact_text = (
                f"【期现正套抛压确认】当前期货升水（基差 {basis_rate:.2f}%）叠加仓单增加 +{_fmt(chg, 0)} {unit}："
                "期现正套窗口吸引现货源源不断转化为盘面标准仓单，构成实打实的上方交割库盖顶压力。"
            )
        else:
            impact_text = (
                f"【期现仓单对照】当前期货升水（基差 {basis_rate:.2f}%），但仓单暂未放量（日变化 {_fmt(chg, 0)} {unit}）；"
                "后续需紧盯仓单预报与注册增量，一旦仓单快速累积将压制盘面升水高度。"
            )
    else:
        if chg < 0:
            impact_text = (
                "标准仓单持续注销流出意味着显性可交割库存减少，减轻近月合约实盘抛压，对期价形成边际支撑。"
            )
        elif chg > 0:
            impact_text = (
                "标准仓单注册增加代表盘面潜在实盘卖方交割力量累积，若缺乏下游接货配合，易压制近月反弹空间。"
            )
        else:
            impact_text = (
                "仓单总量平稳，短期无突发交割挤仓或集中抛储冲击，建议结合社会库存与基差方向综合跟踪。"
            )

    return {
        "badge": badge,
        "tone": tone,
        "converted_note": conv_note,
        "status_summary": status_text,
        "market_impact": impact_text,
    }


def build_technical_insights(market_obs: dict, tech_obs: dict) -> list[dict]:
    if market_obs.get("status") != "collected" or tech_obs.get("status") not in {"collected", "partial"}:
        return []
    m_vals = market_obs.get("values") or {}
    t_vals = tech_obs.get("values") or {}
    close = _num(m_vals.get("close"))
    unit = str(m_vals.get("quote_unit") or "")
    if close is None:
        return []

    items: list[dict] = []

    # 1. Moving Averages (MA5 / MA10 / MA20 / MA60)
    ma5 = _num(t_vals.get("ma5"))
    ma20 = _num(t_vals.get("ma20")) or _num(t_vals.get("ema20"))
    ma60 = _num(t_vals.get("ma60")) or _num(t_vals.get("ema60"))
    if ma20 is not None and ma60 is not None:
        ma_parts = [f"MA5 {_fmt(ma5)}" if ma5 else None, f"MA20 {_fmt(ma20)}", f"MA60 {_fmt(ma60)}"]
        reading_str = " / ".join(p for p in ma_parts if p)
        if ma5 and close > ma5 > ma20 > ma60:
            badge, tone = "均线多头排列", "bull"
            explain = f"最新价 {_fmt(close)} 稳居短中期均线之上（MA5 > MA20 > MA60），趋势顺畅偏强；下方第一支撑看 MA5（{_fmt(ma5)}）与 MA20（{_fmt(ma20)}）。"
        elif ma5 and close < ma5 < ma20 < ma60:
            badge, tone = "均线空头排列", "bear"
            explain = f"最新价 {_fmt(close)} 受制于层层均线压制（MA5 < MA20 < MA60），中期下行通道未改；上方反弹阻力先看 MA5（{_fmt(ma5)}）与 MA20（{_fmt(ma20)}）。"
        elif close >= ma20 and ma20 < ma60:
            badge, tone = "短线转强 · 中期承压", "neutral"
            explain = f"收盘站上 20 日均线（{_fmt(ma20)}）走出短线超跌修复，但上方 60 日均线（{_fmt(ma60)}）仍构成中期分水岭压力，关注能否放量突破。"
        elif close < ma20 and ma20 >= ma60:
            badge, tone = "中多格局 · 短线回踩", "neutral"
            explain = f"中期均线（MA20 ≥ MA60）尚维持多头底色，但短线跌破 20 日线（{_fmt(ma20)}）进入技术休整，紧盯 60 日线（{_fmt(ma60)}）关键防守位。"
        else:
            badge, tone = "均线交织震荡", "neutral"
            explain = (
                f"短中期均线围绕 {_fmt(ma20)}～{_fmt(ma60)} 区间收敛缠绕，多空处于方向选择前的拉锯阶段。"
            )
        items.append(
            {
                "id": "ma",
                "name": "均线系统 (MA5/20/60)",
                "reading": reading_str,
                "badge": badge,
                "tone": tone,
                "explain": explain,
            }
        )

    # 2. MACD (12, 26, 9)
    dif, dea, hist, prev_hist = (
        _num(t_vals.get("macd_dif")),
        _num(t_vals.get("macd_dea")),
        _num(t_vals.get("macd_hist")),
        _num(t_vals.get("macd_prev_hist")),
    )
    if dif is not None and dea is not None and hist is not None:
        reading_str = f"DIF {_fmt(dif)} / DEA {_fmt(dea)} / 柱 {_fmt(hist)}"
        just_gold = prev_hist is not None and prev_hist <= 0 < hist
        just_dead = prev_hist is not None and prev_hist >= 0 > hist
        expanding = prev_hist is not None and abs(hist) > abs(prev_hist)
        if just_gold:
            badge = "零轴上金叉" if dif >= 0 else "水下金叉反弹"
            tone = "bull"
            explain = "DIF 刚刚上穿 DEA 翻出红柱，" + (
                "位于零轴上方属强势趋势加速信号。"
                if dif >= 0
                else "位于零轴下方属弱势格局中的超跌技术反弹信号，高度需成交量配合。"
            )
        elif just_dead:
            badge = "高位死叉转弱" if dif >= 0 else "零轴下死叉寻底"
            tone = "bear"
            explain = "DIF 下穿 DEA 翻绿柱，" + (
                "零轴上方多头动能衰竭转入调整，防范高位回撤。"
                if dif >= 0
                else "零轴下方空头趋势延续，切勿盲目左侧接刀。"
            )
        elif hist > 0:
            badge = "红柱放大 · 多头占优" if expanding else "红柱收敛 · 上攻放缓"
            tone = "bull" if expanding else "neutral"
            explain = (
                f"MACD 维持金叉红柱状态（{'零轴上方多头主升区' if dif >= 0 else '零轴下方修复段'}），"
                + (
                    "红柱继续拉长说明买盘推升动能充沛。"
                    if expanding
                    else "但红柱边际缩短，提示短线追高动能有所衰减。"
                )
            )
        else:
            badge = "绿柱放大 · 空头宣泄" if expanding else "绿柱缩短 · 跌势趋缓"
            tone = "bear" if expanding else "neutral"
            explain = (
                f"MACD 处于死叉绿柱状态（{'零轴上方强势回调' if dif >= 0 else '零轴下方弱势区间'}），"
                + (
                    "绿柱继续放大表明空头抛压仍在释放。"
                    if expanding
                    else "绿柱逐步收敛缩短，显示下杀动能减弱、存在企稳筑底迹象。"
                )
            )
        items.append(
            {
                "id": "macd",
                "name": "MACD 趋势动能 (12,26,9)",
                "reading": reading_str,
                "badge": badge,
                "tone": tone,
                "explain": explain,
            }
        )

    # 3. KDJ (9, 3, 3)
    k_v, d_v, j_v, prev_kd = (
        _num(t_vals.get("kdj_k")),
        _num(t_vals.get("kdj_d")),
        _num(t_vals.get("kdj_j")),
        _num(t_vals.get("kdj_prev_diff")),
    )
    if k_v is not None and d_v is not None and j_v is not None:
        reading_str = f"K {k_v:.1f} / D {d_v:.1f} / J {j_v:.1f}"
        curr_kd = k_v - d_v
        if j_v >= 100.0 or k_v >= 80.0:
            badge, tone = ("超买预警区 (J≥100)" if j_v >= 100 else "高位偏热区"), "warn"
            explain = f"灵敏线 J 达 {j_v:.1f} 进入超买极值带：单边强趋势中可能高位钝化，但震荡市极易触发获利盘短线回吐，不宜情绪化追涨。"
        elif j_v <= 0.0 or k_v <= 20.0:
            badge, tone = ("极度超卖区 (J≤0)" if j_v <= 0 else "低位超卖区"), "bull"
            explain = f"灵敏线 J 跌至 {j_v:.1f} 极度超卖带：短线情绪宣泄较为充分，随时容易触发技术性空头回补反抽，紧盯 K 上穿 D 金叉确认。"
        elif prev_kd is not None and prev_kd <= 0 < curr_kd:
            badge, tone = "KDJ 金叉向上", "bull"
            explain = (
                f"K 线（{k_v:.1f}）自下而上金叉 D 线（{d_v:.1f}），短线摆动节奏转强，有利于日线波段多头延续。"
            )
        elif prev_kd is not None and prev_kd >= 0 > curr_kd:
            badge, tone = "KDJ 死叉向下", "bear"
            explain = f"K 线（{k_v:.1f}）下穿 D 线（{d_v:.1f}）形成短线死叉，波段节奏转入回撤整固。"
        else:
            badge, tone = "中轴常态摆动", "neutral"
            explain = f"K/D/J 位于 20～80 中性区间（{'K > D 偏强震荡' if curr_kd >= 0 else 'K < D 偏弱震荡'}），无极端超买超卖乖离。"
        items.append(
            {
                "id": "kdj",
                "name": "KDJ 随机摆动 (9,3,3)",
                "reading": reading_str,
                "badge": badge,
                "tone": tone,
                "explain": explain,
            }
        )

    # 4. Bollinger Bands (20, 2)
    b_up, b_mid, b_low, pct_b, bw, bw_prev = (
        _num(t_vals.get("boll_upper")),
        _num(t_vals.get("boll_mid")),
        _num(t_vals.get("boll_lower")),
        _num(t_vals.get("boll_pct_b")),
        _num(t_vals.get("boll_bandwidth_pct")),
        _num(t_vals.get("boll_prev_bw_pct")),
    )
    if b_up is not None and b_mid is not None and b_low is not None and pct_b is not None:
        bw_note = ""
        if bw is not None:
            if bw <= 6.0:
                bw_note = f"，带宽仅 {bw:.1f}% 极度收口（变盘突破前兆）"
            elif bw_prev is not None and bw > bw_prev * 1.15:
                bw_note = f"，带宽 {bw:.1f}% 显著开口（趋势波动放大）"
            else:
                bw_note = f"，带宽 {bw:.1f}%"
        reading_str = f"上轨 {_fmt(b_up)} / 中轨 {_fmt(b_mid)} / 下轨 {_fmt(b_low)}"
        if close >= b_up or pct_b >= 98.0:
            badge, tone = "顶破布林上轨", "warn"
            explain = f"收盘价触及/突破布林上轨（{_fmt(b_up)}，通道位置 {pct_b:.0f}%）{bw_note}：若伴随开口放大属强势突破主升，若缩量横盘则防回踩中轨。"
        elif close <= b_low or pct_b <= 2.0:
            badge, tone = "跌穿布林下轨", "bull"
            explain = f"收盘价触及/跌穿布林下轨（{_fmt(b_low)}，通道位置 {pct_b:.0f}%）{bw_note}：若通道走平易迎下轨反抽中轨（{_fmt(b_mid)}），若开口向下则属破位寻底。"
        elif close >= b_mid:
            badge, tone = "布林强势半区", "bull"
            explain = f"价格运行于布林中轨（{_fmt(b_mid)}）与上轨（{_fmt(b_up)}）之间的偏强通道（位置 {pct_b:.0f}%）{bw_note}，中轨构成波段多空支撑线。"
        else:
            badge, tone = "布林弱势半区", "bear"
            explain = f"价格运行于布林中轨（{_fmt(b_mid)}）与下轨（{_fmt(b_low)}）之间的偏弱通道（位置 {pct_b:.0f}%）{bw_note}，反弹未站稳中轨前维持偏空对待。"
        items.append(
            {
                "id": "boll",
                "name": "BOLL 布林通道 (20,2)",
                "reading": reading_str,
                "badge": badge,
                "tone": tone,
                "explain": explain,
            }
        )

    # 5. RSI(14) & ATR(14) Volatility Risk Anchor
    rsi14 = _num(t_vals.get("rsi14"))
    atr14 = _num(t_vals.get("atr14"))
    adx14 = _num(t_vals.get("adx14"))
    if rsi14 is not None or atr14 is not None:
        r_parts = [
            f"RSI14 {rsi14:.1f}" if rsi14 is not None else None,
            f"ATR14 {_fmt(atr14)} {unit}".strip() if atr14 is not None else None,
            f"ADX {adx14:.1f}" if adx14 is not None else None,
        ]
        reading_str = " · ".join(p for p in r_parts if p)
        if rsi14 is not None and rsi14 >= 70:
            badge, tone = "RSI 强势过热 (>70)", "warn"
        elif rsi14 is not None and rsi14 <= 30:
            badge, tone = "RSI 超跌区间 (<30)", "bull"
        elif rsi14 is not None and rsi14 >= 53:
            badge, tone = "多头动量占优", "bull"
        elif rsi14 is not None and rsi14 <= 47:
            badge, tone = "空头动量占优", "bear"
        else:
            badge, tone = "动量中性均衡", "neutral"
        stop_buf = f"（趋势跟踪参考 1.5×ATR 容错间距约 {_fmt(atr14 * 1.5)} {unit}）" if atr14 else ""
        adx_txt = (
            f"ADX={adx14:.1f}（{'≥25 单边趋势明朗，顺势均线优先' if adx14 >= 25 else '<20 震荡无趋势特征明显，高抛低吸优先'}）；"
            if adx14 is not None
            else ""
        )
        rsi_txt = f"14日相对强弱 RSI={rsi14:.1f}，" if rsi14 is not None else ""
        atr_txt = f"近14日平均真实波幅 ATR={_fmt(atr14)} {unit}{stop_buf}。" if atr14 is not None else ""
        items.append(
            {
                "id": "rsi_atr",
                "name": "RSI 强弱 & ATR 波幅风控",
                "reading": reading_str,
                "badge": badge,
                "tone": tone,
                "explain": rsi_txt + adx_txt + atr_txt,
            }
        )

    return items


def build_ranking_insight(rankings_obs: dict) -> dict | None:
    if rankings_obs.get("status") != "collected" or not isinstance(rankings_obs.get("values"), dict):
        return None
    v = rankings_obs["values"]
    sides = v.get("sides") or {}
    long_side = sides.get("long") or {}
    short_side = sides.get("short") or {}
    vol_side = sides.get("volume") or {}
    long_sum = _num(long_side.get("quantity_sum"))
    short_sum = _num(short_side.get("quantity_sum"))
    long_chg = _num(long_side.get("change_sum")) or 0.0
    short_chg = _num(short_side.get("change_sum")) or 0.0
    if long_sum is None or short_sum is None:
        return None

    net_pos = int(round(long_sum - short_sum))
    net_chg = int(round(long_chg - short_chg))
    ls_ratio = round(long_sum / short_sum, 2) if short_sum > 0 else None

    if net_pos > 0 and net_chg > 0:
        badge, tone = f"前20净多 +{net_pos:,}手 (当日增净多)", "bull"
    elif net_pos < 0 and net_chg < 0:
        badge, tone = f"前20净空 {net_pos:,}手 (当日增净空)", "bear"
    elif net_pos >= 0:
        badge, tone = f"前20净多 +{net_pos:,}手 (多空比 {ls_ratio or '—'})", "neutral"
    else:
        badge, tone = f"前20净空 {net_pos:,}手 (多空比 {ls_ratio or '—'})", "neutral"

    summary = (
        f"前20名持买合计 {int(long_sum):,} 手（较上日 {int(long_chg):+,} 手） vs "
        f"持卖合计 {int(short_sum):,} 手（较上日 {int(short_chg):+,} 手），"
        f"多空持仓比 {ls_ratio if ls_ratio is not None else '—'}，当日净持仓变动 {net_chg:+,} 手。"
        + (
            "头部席位多头加仓力度强于空头。"
            if net_chg > 1000
            else "头部席位空头加仓/多头减仓占主导（商品期货空头常含产业套保盘，需结合基差辨别）。"
            if net_chg < -1000
            else "前20名多空增减相对均衡。"
        )
    )
    return {
        "badge": badge,
        "tone": tone,
        "long_sum": int(long_sum),
        "short_sum": int(short_sum),
        "long_chg": int(long_chg),
        "short_chg": int(short_chg),
        "net_pos": net_pos,
        "net_chg": net_chg,
        "ls_ratio": ls_ratio,
        "summary": summary,
        "top_long": (long_side.get("members") or [])[:5],
        "top_short": (short_side.get("members") or [])[:5],
        "top_volume": (vol_side.get("members") or [])[:5],
    }


def attach_card_insights(card: dict) -> dict:
    """Enrich a domestic or global futures card with deterministic basis/inventory/technical/ranking insights."""
    symbol = str(card.get("symbol") or card.get("code") or "")
    card["card_insights"] = {
        "basis": build_basis_insight(symbol, card),
        "inventory": build_inventory_insight(symbol, card),
        "technicals": build_technical_insights(card.get("market") or {}, card.get("technicals") or {}),
        "rankings": build_ranking_insight(card.get("rankings") or {}),
    }
    return card
