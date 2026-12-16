"""Single-source-of-truth Prism Platform Capability Manual for the Native Agent.

The ``platform_guide`` Agent tool queries this manual when a user asks about workspaces,
navigation, notifications, research profiles, image attachments, or feedback.
"""

from __future__ import annotations

import re
from typing import Any

from .futures_global import GLOBAL_BENCHMARKS
from .futures_workspace import UNIVERSE
from .release import APP_VERSION
from .sensor_registry import SENSOR_METADATA

DOMESTIC_FUTURES_COUNT = len(UNIVERSE)
GLOBAL_FUTURES_COUNT = len(GLOBAL_BENCHMARKS)
TOTAL_FUTURES_COUNT = DOMESTIC_FUTURES_COUNT + GLOBAL_FUTURES_COUNT

TOPIC_IDS = (
    "overview",
    "lhb_board",
    "futures_global",
    "radar_intel",
    "market_kline",
    "screener_indicators",
    "copilot_privacy",
    "copilot_actions",
)

CHAPTERS: dict[str, dict[str, Any]] = {
    "overview": {
        "topic": "overview",
        "title": "Prism 投研工作台全站能力总览",
        "entry_path": "/prism",
        "keywords": [
            "总览",
            "功能",
            "有什么用",
            "模块",
            "导航",
            "速查",
            "秒跳",
            "平台",
            "prism",
            "介绍",
            "怎么用",
            "上手",
            "导览",
            "指引",
            "悬浮解释",
            "术语",
            "市场传感器",
            "只读mcp",
            "platform_health_probe",
            "ashare_sasac_dividend_screen",
            "预热",
        ],
        "summary": (
            "Prism 是面向 A 股与大宗商品期货的只读行情与投研工作台，"
            "由七大核心工作区、顶栏『?』分场景交互导览、全站专业术语白话悬浮词典与随行 Agent（默认底部浮岛或快捷键 ⌘K / Ctrl+K）组成。"
        ),
        "sections": [
            f"全域速查：在行情或期货工作区点击顶栏『速查 /』，或按 /、⌘P（Ctrl+P），可直达 A 股、自选、{DOMESTIC_FUTURES_COUNT} 个国内期货品种、{GLOBAL_FUTURES_COUNT} 个全球外盘基准及工作区。",
            "1. 行情工作区 (/prism?mode=market)：A 股实时盘口、多周期 K 线、量价体检和产业链传导。市场全景展示涨跌家数、涨跌停、炸板率、情绪温度及 ETF 份额申赎，个股详情提供防雷日历与五年估值和股息率分位。",
            "2. 盘后龙虎榜 (/prism?mode=lhb)：每日收盘汇总沪深北交易所公开龙虎榜与上期/上期能源/郑商所期货主力持仓龙虎榜，提炼机构专用席位净买入榜、知名游资动向、拉萨散户集中营风险预警及个股买五/卖五席位拆解。",
            f"3. 期货研究 (/futures)：覆盖国内六大交易所 {DOMESTIC_FUTURES_COUNT} 个活跃品种与 {GLOBAL_FUTURES_COUNT} 个全球外盘基准（共 {TOTAL_FUTURES_COUNT} 品种）。可查看内外盘四态比价（同日可比、仅单边折算、产业链关联参照、比价待核，并列展示各腿报价日期、仅含时钟的日期待核提示、历史分位实际跨度与截止日期及离岸汇率时效，样本不足 20 个交易日时不给出虚假分位并完整保留真实 0% 分位，不直接断言进口套利窗口）、期现基差、仓单、技术指标、会员席位及细分产业链画布上的龙头和中盘弹性联动标的。",
            "4. 风向雷达 (/prism?mode=radar)：7×24h 宏观/政策/大宗催化三级分级（T0核弹/T1强催化/T2快讯）、24h跨市场资金锚（含WTI油/布油/美黄金/伦铜）、Gemini 全球联网早午晚作战简报。从『PWA 推送』安装应用并管理多端通知。",
            "5. 圈内情报 (/prism?mode=intel)：群聊/调研线索结构化拆解（空仓/底仓/重仓分支）、客观盘口温度计核验、到期自动实盘对账，以及个人微信长按转发直入情报池。",
            "6. 全市场选股与指标实验室 (/prism?mode=screener & /prism?mode=indicators)：内置六种量价预设和『央企高股息』，支持设置实控人属性和最低股息率，也可用中文自然语言生成量化公式。",
            "7. 研究与复盘 (/prism?mode=reports)：深度研报归档库与跨股票/期货可证伪判断复盘账本（通用期货收盘判断要求基准日与目标日均具备上海时间 16:00 起的原始采集日线，缺凭据旧记录单列「基线待核」且不计入胜率）；全站任意页面点击顶栏『?』可开启分模块新手指引，鼠标悬停带虚线的专业指标自动弹出白话解释。",
            (
                f"只读 MCP 传感器网关 (/api/internal/mcp/*)：开放 {len(SENSOR_METADATA)} 项只读市场与事件工具，"
                "ashare_industry_constituents 按 industry_code 读取申万煤炭、钢铁及三级行业的当前名单，按 data_as_of 区分日期，stale 表示陈旧，纳入日不能还原历史名单。"
                "覆盖 ETF 盘中参考净值（IOPV）与折溢价率、"
                "按披露核验实控人和已实施分红的 A 股筛选（ashare_sasac_dividend_screen）、"
                "盘中分时量能节奏与量价背离、单季扣非净利润同比与 ROE 拐点（ashare_fundamentals 标记超 210 天过期报告期并保留真实零值，"
                "指定 as_of 时按 quarterly_evidence 区分单季直报与累计值推算，缺少当时可见的依据则不提供该值）、"
                "风向雷达宏观主题映射及政策发布层级与正式量化条款（policy_authority_tier / has_hard_numbers），"
                "以及上期所/上期能源/郑商所/广期所官方仓单与大商所公开仓单序列（futures_snapshot 保留零仓单与 report_date）。"
                "期现基差和历史回放新增 14 个品种，玻璃、生猪和鸡蛋使用经校验的单位换算。"
                "基本面支持市销率（ps_ttm）与营业总收入披露兜底。指定 as_of 时按实际公告日筛选，"
                "缺公告日期时以法定披露截止日保守判断；过滤后无可用历史披露时返回 pit_filtered_unavailable。"
                "高频查询按交易阶段调整内存 SWR 的有效期，合并后台刷新并保留原始观测日期与缺数状态。"
                "配置只读令牌后按交易时段自动预热（PRISM_DISABLE_MCP_WARMER=1 可关闭，维护排空时暂停）。"
                "每进程每分钟限 360 次工具调用，platform_health_probe 免扣配额。"
                "platform_health_probe 区分空结果（no_data）、缓存命中（cache_hit）与故障恢复（recovered），仅在实际缓存命中时更新热延迟，返回 800ms 告警和错误可重试标记。"
            ),
        ],
    },
    "lhb_board": {
        "topic": "lhb_board",
        "title": "盘后龙虎榜（沪深北A股机构游资席位汇总 + 期货交易所前20主力持仓榜）",
        "entry_path": "/prism?mode=lhb",
        "keywords": [
            "龙虎榜",
            "盘后",
            "席位",
            "机构专用",
            "游资",
            "拉萨",
            "营业部",
            "深股通",
            "沪股通",
            "买五",
            "卖五",
            "会员排名",
            "期货龙虎榜",
            "lhb",
        ],
        "summary": (
            "每日收盘后自动拉取沪深北证券交易所公开龙虎榜异动披露与国内期货交易所前 20 名结算会员持仓排名，"
            "一站式汇总主力资金去向、机构净买共识与散户接盘风险预警。"
        ),
        "sections": [
            "1. A股盘后龙虎榜汇总（默认标签）：顶部生成当日全市场龙虎榜总览简报（上榜家数、龙虎榜总成交额、全榜席位总净额、机构专用席位合计净额与机构抢筹榜首）；支持按『全部上榜 / 机构净买 / 资金净流入 / 净流出排雷 / 双创弹性』一键筛选并实时搜索代码或上榜原因。",
            "2. 个股买五 vs 卖五席位穿透：点击榜单任意股票，右侧自动展开当日买方前五与卖方前五营业部/机构席位明细，自动标注『机构专用』、『深/沪股通北向』、『知名游资席位（桑田路/溧阳路/章盟主/方新侠等）』及『拉萨散户T0集中营』，并支持一键跳转个股 K 线或交给随行 Agent 拆解席位。",
            "3. 期货主力持仓龙虎榜（切换顶部『期货主力持仓榜』标签）：汇总上期所、上期能源与郑商所核心品种前 20 名会员多空总持仓比、当日多空增减净变动及头部期货席位（中信期货/国泰君安/永安/东证等）净增减动向，点击任意品种直达期货深度详情。",
            "4. 随行 Agent 联动：可直接对 Agent 提问『总结今天盘后龙虎榜机构买了哪些票』、『看看某只股票今天龙虎榜买五卖五席位』或『今天期货龙虎榜多空主力增减哪边占优』，Agent 会自动调用 dragon_tiger_summary 读取实时席位数据作答。",
        ],
    },
    "futures_global": {
        "topic": "futures_global",
        "title": f"期货研究 V2.5（{DOMESTIC_FUTURES_COUNT}国内活跃品种全覆盖 + {GLOBAL_FUTURES_COUNT}全球外盘 + 深度基差/仓单/五维技术指标解读）",
        "entry_path": "/futures",
        "keywords": [
            "可比品种",
            "境内涨跌分布",
            "期货",
            "外盘",
            "原油",
            "黄金",
            "wti",
            "布伦特",
            "nymex",
            "comex",
            "lme",
            "ice",
            "cbot",
            "伦铜",
            "美豆",
            "比价",
            "进口成本",
            "进口平价",
            "沪伦比值",
            "基本面研究",
            "买方",
            "卖方",
            "机构观点",
            "30日",
            "基差",
            "仓单",
            "库存",
            "macd",
            "kdj",
            "布林",
            "atr",
            "adx",
            "换月",
            "换月调整",
            "连续收益",
            "期股联动",
            "细分产业链",
            "中盘弹性",
            "期现对齐",
            "supply_chain_bridge",
            "futures_spot_history",
            "futures_term_structure",
            "展期收益率",
            "近强远弱贴水",
        ],
        "summary": (
            f"全覆盖国内六大期货交易所全部 {DOMESTIC_FUTURES_COUNT} 个活跃交易品种（上期所19、上期能源5、大商所23、郑商所20、广期所5、中金所8）"
            f"与海外 NYMEX/ICE/COMEX/LME/CBOT {GLOBAL_FUTURES_COUNT} 个核心大宗基准（共 {TOTAL_FUTURES_COUNT} 品种），打通期现基差、仓单折算、五维技术诊断与会员持仓博弈。"
        ),
        "sections": [
            "0. 期货总览筛选与境内涨跌分布：支持在全部市场、境内与外盘间切换并按产业原型筛选；顶部涨跌分布条仅统计同一最新交易日有涨跌幅、数据未过期且当日未换月的境内可比品种。",
            f"1. 全市场 {DOMESTIC_FUTURES_COUNT} 国内品种 + {GLOBAL_FUTURES_COUNT} 全球外盘：国内涵括贵金属、有色、黑色、能源化工、油脂油料软商品、生鲜农副、新能源航运及中金所股指/国债期货全部活跃品种；海外按数据源时间展示 WTI原油(CL)、布油(OIL)、美黄金(GC)、伦铜(CAD)、美豆(S) 等 {GLOBAL_FUTURES_COUNT} 大基准，并自动按离岸汇率 USD/CNH 折算内外盘进口溢价。",
            "2. 现货基差与仓单库存深度解读：『现货基差』卡自动定级深度现货升水(Back)/平水/期货升水(Contango)，逐条拆解『当前基差水位、为什么形成该基差（现货紧缺vs远期预期/持仓成本）、期现回归对盘面的牵引与安全垫』；『仓单库存』卡覆盖上期所、上期能源、郑商所、广期所官方仓单日报及大商所公开仓单序列，自动将郑商所“张”折算为实物吨位，并交叉比对现货基差判断注册仓单增减对近月盘面的实盘压制或软逼仓弹性。",
            "3. 五大技术指标矩阵与前 20 会员持仓对决：『技术面』卡直接输出均线系统(MA5/10/20/60)、MACD(12,26,9)、KDJ(9,3,3)、BOLL布林通道(20,2)与RSI(14)/ATR波幅风控五维信号与中文实战解读；『交易所会员排名』全面覆盖上期所、上期能源及郑商所前 20 名多空持仓力量对比条与买五/卖五主力期货席位增减明细。",
            "4. 买卖方基本面研究与近 30 日机构观点演化：内置买方 vs 卖方主流观点对比卡（支持 AI 深度提炼分歧）与近 30 日公开期货研报演化轨迹。",
            (
                "5. 细分产业链画布：跟踪集运物流、芳烃聚酯、纯碱玻璃、林浆纸和生猪禽蛋等链条。链上 A 股包括龙头与中盘弹性标的，从期货详情点击标的进入个股研究。"
                "调用 supply_chain_bridge 可按期货品种、6位A股代码或链条核查映射，返回链路来源（Prism 跨市场产业链图谱）、标的关联期货品种（linked_future / linked_futures）"
                "及 5–80 元中盘弹性区间标记（midcap_price_band_cny / midcap_elastic_candidate）；"
                "futures_spot_history 逐条 items 附带来源与单位，可核对同日同单位的期现基差及缺失披露日。"
            ),
            "6. 期限结构：随行 Agent 可调用 futures_term_structure 查询多个品种的近月、主力、远月合约价格、价差和年化展期收益率。交易所结算日报受限或未覆盖时可使用新浪同日合约行情。仓单按品种换算，新浪曲线采用较早仓单时会标明两个日期。",
            (
                "7. 连续收益与换月调整：期货快照根据历史日线的开盘跳空和持仓变化识别疑似换月日，"
                "给出原始 20 日收益率和剔除疑似换月跳空后的 20 日收益率，并保留事件日期及幅度。"
            ),
            (
                "8. 沪铜可在同一问题中查看基差、月差、行情、技术、持仓、库存和公开机构观点。"
                "近端走强要求基差上升、远月减近月的价差下降，走弱则相反。"
                "联合判断由用户确认保存，复盘要求同一来源、相同合约组合和同日盘后证据，换月或缺报不判输赢。"
            ),
        ],
    },
    "radar_intel": {
        "topic": "radar_intel",
        "title": "风向雷达（T0/T1/T2 催化 · 全球作战简报 · 实时弹窗提醒）与圈内情报池",
        "entry_path": "/prism?mode=radar",
        "keywords": [
            "风向雷达",
            "风向",
            "t0",
            "t1",
            "t2",
            "作战午报",
            "作战早报",
            "作战简报",
            "简报",
            "GLOBAL",
            "弹窗",
            "浏览器提醒",
            "通知",
            "pwa",
            "web push",
            "pwa全端推送",
            "添加到主屏幕",
            "本机推送",
            "设备通知",
            "重复消息",
            "去重",
            "圈内情报",
            "微信转发",
            "企微",
        ],
        "summary": (
            "7×24 小时捕捉全球宏观、A 股政策、美股映射与盘外大宗催化（EIA库存/OPEC+/USDA/LME逼仓），"
            "自动完成去重合并、重要性定级、跨市场盘口核验与多端主动提醒。"
        ),
        "sections": [
            "1. 顶栏双排跨市场资金锚：第一排常驻离岸汇率 USD/CNH、沪深300、恒生科指、纳指100 及 24h 实时 WTI油/布油/美黄金/伦铜（国内休市或夜盘收盘后依然实时跳动，点击直跳对应外盘详情）；第二排动态提取自选股与当前热点期货/A股龙头。",
            "2. GLOBAL 全球作战简报（早/午/晚报）：雷达页顶部横幅，由后台 Gemini + Google Search Grounding 联网溯源自动合成（如盘前早报、12:45 午间作战午报、盘后晚报），浓缩核心宏观主线、当前窗口仓位纪律、3条核心催化及一手新闻出处链接；支持点击『收起要点』或『刷新简报』。",
            "3. 多源智能去重与新风向提醒：同一事件在财联社/新浪/东财等多源改写标题刷屏时，系统通过指纹+字面双字符集重叠度(≥0.6)自动合并为『多源共振 ×N』；页面挂着看盘时，新到达的 T0/T1 风向会在右下角淡入淡出浮现提示卡（7秒自动消散）。",
            "4. PWA 全端推送：点击雷达工具栏『PWA 推送』，按提示安装应用并启用本机推送。iPhone/iPad 先从分享菜单添加到主屏幕，再从主屏幕打开并授权。每台设备可独立设置 T0/T1、自选相关事件、私人盯盘和作战简报，也可发送测试通知或移除订阅。",
            "5. 圈内情报池与微信转发入库 (/prism?mode=intel)：粘贴群消息自动拆解应对分支并附盘口温度计；点击右上角『微信转发入库』可绑定专属密钥（iOS 快捷指令或企业微信插件长按转发直入情报池）。",
        ],
    },
    "market_kline": {
        "topic": "market_kline",
        "title": "个股看盘、机构级多窗格 K 线、四层产业链深挖与单股回测",
        "entry_path": "/prism?mode=market",
        "keywords": [
            "行情",
            "个股",
            "k线",
            "前复权",
            "不复权",
            "复权因子",
            "raw_close",
            "adj_factor",
            "筹码",
            "boll",
            "macd",
            "kdj",
            "rsi",
            "产业链",
            "上下游",
            "深挖",
            "回测",
            "量比",
            "换手率",
            "四象限",
            "防雷日历",
            "财报预约",
            "解禁",
            "除权",
            "etf份额",
            "etf 份额",
            "净申购",
            "净赎回",
            "底背离",
            "估值分位",
            "历史时点",
            "市销率",
            "ashare_fundamentals",
            "pit_filtered_unavailable",
            "行情毛刺",
            "股息率",
            "ashare_sasac_dividend_screen",
            "ashare_calendar",
            "ashare_observations",
            "ashare_kline_batch",
            "market_breadth_sentiment",
            "margin_and_capital_flows",
            "炸板率",
            "涨跌家数比",
            "融资买入占成交比",
            "杠杆拥挤预警",
            "etf_share_flows",
            "equity_valuation_percentiles",
        ],
        "summary": "A 股单标的深度看盘工作台，集成前复权多指标 K 线、F10 营收毛利拆解、四层产业链共振与历史信号回测。",
        "sections": [
            "1. 多窗格专业 K 线：支持日/周/月线、前复权(QFQ)/不复权切换、滚轮与双指缩放、MA5/10/20/60 均线、BOLL 布林带、右侧筹码分布峰（获利盘比例与平均成本），以及副图成交量 MAVOL5/10 与 MACD/KDJ/RSI 切换；在『底牌』手动记录该股的仓位后，K 线可叠加成本线与止损线。",
            "2. 换手率 × 量比四象限诊断：自动结合近 60 日股价高低分位判定『低位放量吸筹 / 高位分歧出货 / 高位对倒诱多 / 缩量锁仓』。",
            "3. 四层产业链传导与二阶深挖：右侧展示上游资源/商品期货锚、中游制造、下游应用实时涨跌共振，点击『AI 深挖二阶供应链』可穿透披露级客户/瓶颈供应商。",
            "4. 单股指标回测船坞：在个股右侧切换『量化体检与回测』，可一键回测均线/MACD或自定义口诀在该股历史上的触发次数、5日/10日/20日胜率与盈亏比。",
            (
                "5. 防雷日历与五年估值：在个股核心估值区核对 PE、PB 与股息率分位，向下查看财报预约及改期、限售解禁和分红除权。"
                "Agent 可在 ashare_calendar、ashare_fundamentals 和 equity_valuation_percentiles 中指定 as_of，按历史时点筛选已披露数据。"
                "基本面提供可见性标记（pit_verified），有可核对的实际公告日期时返回 notice_date。"
                "估值分位会注明亏损 PE、ETF 成分估值缺失与样本不足。"
            ),
            "6. ETF 份额申赎：市场全景列出最新净申赎、单位净值及披露滞后。价格回落、成交量未明显放大且份额持续净申购时标记底背离。Agent 可用 etf_share_flows 核查逐日份额、净值和信号。",
            "7. 多股强弱对比：Agent 可用 ashare_observations 一次读取最多 30 个 A 股或 ETF 代码的现价、涨跌幅、成交额、MA20 乖离率、5 日量比及近 20 日高点回撤，并核对来源、行情时点和缺数状态。session_evidence 记录当日交易所公告依据，开市、休市、未知与个股是否有报价分别核对。",
            (
                "8. 批量 K 线：Agent 可用 ashare_kline_batch 查询最多 30 个 A 股、ETF 和指数的日、周、月 K 线。"
                "股票和 ETF 的复权 K 线可附同日原始收盘价（raw_close）和复权因子（adj_factor），用于核对成交价及连续收益率。"
                "指数请求前复权或后复权时返回不复权行情，实际口径见 effective_adjustment。"
                "已收盘日线跨重启复用，首次查询和刷新依赖公开行情源。"
            ),
            "9. 全市场广度与情绪：市场全景显示涨跌家数、涨跌停、炸板率和情绪温度。用 market_breadth_sentiment 核对各板限幅、20 日成交额和评分权重，可选行业强弱。用 margin_and_capital_flows 查询沪深融资余额变化、个股融资净买入、融资买入占成交比及可用的主力净流入。",
            (
                "10. 行情毛刺隔离：报价检查价格区间及异常跳动，优先返回正常行情或标明过期的可用缓存。"
                "仅剩异常报价时以 suspect_tick 和 anomaly_flags 标记，它不会写入正常报价缓存。"
            ),
            (
                "11. 股息与控股披露：可将个股代码传给 ashare_sasac_dividend_screen 查验实际控制人、主要股东、"
                "分红和股息率。批量初筛可在选股工作区使用『央企高股息』。"
            ),
        ],
    },
    "screener_indicators": {
        "topic": "screener_indicators",
        "title": "全市场量价选股器与指标实验室（自然语言公式直译）",
        "entry_path": "/prism?mode=screener",
        "keywords": [
            "选股",
            "扫描",
            "严选启动",
            "口诀",
            "均量线",
            "指标实验室",
            "公式",
            "直译",
            "screener",
            "国资委",
            "国务院国资委",
            "央企高股息",
            "股息率",
            "ashare_sasac_dividend_screen",
        ],
        "summary": "支持沪深京 A 股后台分批扫描，内置量价及央企高股息预设，可用中文自然语言生成指标公式。",
        "sections": [
            "1. 六大实战口诀一键快选 (/prism?mode=screener)：内置『严选启动（量上5日均量线 + 换手≥6% + 量比2.8~3.8 + 仅最新1根K线）』、『右侧防坑（叠加真阳线防长上影 + 站上MA20 + 流通市值≥25亿）』、『口诀启动』、『行情加速』、『低位吸筹』、『诱多排查』。",
            "2. 查看选股结果：每行的『行情』打开个股详情，『分析』将标的交给随行 Agent。可用『优中选优』让 Agent 比较候选标的的基本面与流动性，有投研画像或排雷清单时一并参考。",
            "3. 指标实验室 (/prism?mode=indicators)：输入中文描述（如『5日线上穿10日线，成交量大于5日均量2倍』）即可生成可调参数指标，并用于个股回测或全市场扫描。",
            (
                "4. 央企高股息：在量化选股点击『央企高股息』预设，筛选披露实控人为国务院国资委且股息率至少 3.5% 的股票。"
                "在『进阶筛选与指标叠加』可调整实控人属性与最低股息率。结果展示控股类别、股息率和连续分红年数。"
                "全市场按中证指数成分与已核验缓存构建有界候选池。"
            ),
            (
                "5. 自然语言选股调用 ashare_sasac_dividend_screen。central_sasac 严格取国务院国资委，"
                "all_central 含财政部、中央汇金等其他中央国有主体，local_sasac 取地方国资，all_state 合并全部国有类别。"
                "可传入证券代码逐只核对。年报分红跨财年挤入同一滚动窗口时，保留较新财年的年报分红和窗口内的其他分红。"
            ),
        ],
    },
    "copilot_privacy": {
        "topic": "copilot_privacy",
        "title": "随行投研 Agent（敏捷/深度双模 · 附图瞬时识别 · 独立问题上报 · 私人记忆与多租户隔离）",
        "entry_path": "/prism",
        "keywords": [
            "agent",
            "随行",
            "敏捷",
            "深度",
            "画像",
            "底牌",
            "盯盘",
            "守望",
            "0-token",
            "图片",
            "截图",
            "识图",
            "bug",
            "上报",
            "反馈",
            "上下文",
            "污染",
            "模型",
            "配额",
            "隐私",
            "研报归档",
            "全文检索",
            "实体别名",
            "knowledge_search",
        ],
        "summary": "跨页面常驻投研副驾，支持拖拽调宽、敏捷/深度双模切换、阅后即焚识图与零上下文污染的独立问题上报通道。",
        "sections": [
            "1. 从底部浮岛或按 ⌘K / Ctrl+K 打开随行 Agent，切换到其他工作区可继续当前会话。"
            "点击面板齿轮进入 Agent 控制中心，可在底部浮岛、右侧拉手、左栏席位和顶栏入口中选择一项，"
            "设定默认推演深度和模型偏好，分别查看个人请求、研究路由共享限制与团队顾问轮次。团队按开轮月归集已确认费用和待核占额。",
            "2. 附图瞬时识别（零上下文污染）：在随行 Agent 输入框直接按 Ctrl+V / ⌘V 粘贴K线图/研报表格/持仓图，或点击左下角『附图』按钮上传图片。系统在当轮用多模态模型瞬时提取结构化文字摘要送入分析，原图字节阅后即焚、绝不存入历史会话数据库，彻底杜绝多轮对话 Token 膨胀与跑偏污染。",
            "3. 独立『问题上报』通道（Bug 反馈不进对话）：遇到界面显示异常或功能报错时，点击 Agent 输入栏右下角『反馈』按钮（或粘贴截图后点提示条一键转入），自动附带当前页面路径、版本号、视口尺寸与近期前端诊断码及问题截图直达运维治理台，完全不占用投研对话上下文。",
            "4. 在控制中心可设置私人仓位、零模型消耗的盯盘规则、投研画像和排雷清单。"
            "所有用户私有数据按账号隔离，Agent 不会跨账号读取或将私人持仓拼入外部搜索词。",
            (
                "5. 历史研究检索：Agent 用 knowledge_search 检索当前账号归档研报的可见正文、研究记录及结构化知识条目。"
                "实体别名可匹配公司简称、证券代码或期货品种名称；结构化条目支持全文索引并保留复核状态。"
            ),
            (
                "6. 多席位投研顾问团（按账号授权开启）：获批 `team_advisory` 权限且后端挂载团队引擎的账号，"
                "可在随行 Agent 输入框输入 `@` 或点击 `@ 席位` 按钮点名 `@投委会`、`@司南`、`@织网`、`@望远` 等专席，或在底部下拉框自由切换「投研团队引擎 (VIP)」与「单模型直连 (原生引擎)」，"
                "按分级分诊调度大宗、量化、多头立论、红队风控与终裁等多席位协同出牌，"
                "并在无状态隔离模式下仅基于公开行情与期现数据输出独立顾问卡片与工作台联动按钮。"
            ),
        ],
    },
    "copilot_actions": {
        "topic": "copilot_actions",
        "title": "拟人化共驾与工作台自动操作清单",
        "entry_path": "/prism",
        "keywords": ["工作台联动", "跟随操作", "共驾", "workbench_action", "ui_intent"],
        "summary": "随行 Agent 可以根据用户指令执行工作台操作，并向浏览器发送现场跳转和任务进度。",
        "sections": [
            "使用 workbench_action(action_id, params) 执行动作。可用动作及其当前参数见 available_actions。",
            "多步操作示例：indicator.create 创建指标，screener.scan 使用返回的 indicator_id 扫描，"
            "market.focus_ticker 使用命中证券代码与指标 ID 打开 K 线。",
            "候选池扫描可传入明确的六位证券代码。后台扫描仍在运行时，可用返回的 job_id 调用 scan_status。",
            "桌面可暂停联动，移动端可按聊天里的操作回执打开现场。账号功能权限与工作台一致。",
            "在 Agent 控制中心或工作台跟随条可切换「慢速演示」和「极速直达」，慢速演示用虚拟鼠标逐步展示操作，极速直达立即完成联动并在回复末尾列出完整修改清单。",
        ],
    },
}


def lookup_platform_guide(topic: str = "", query: str = "") -> dict[str, Any]:
    """Return matching chapters and project current action schemas into the manual."""
    from .workbench_actions import WORKBENCH_ACTIONS

    clean_topic = str(topic or "").strip().lower()
    clean_query = str(query or "").strip().lower()

    actions_by_topic: dict[str, list] = {key: [] for key in TOPIC_IDS}
    all_actions = []
    queried_actions = []
    for spec in WORKBENCH_ACTIONS.values():
        action = spec.describe()
        all_actions.append(action)
        if spec.topic in actions_by_topic and spec.topic != "copilot_actions":
            actions_by_topic[spec.topic].append(action)
        if clean_query and (spec.action_id.lower() in clean_query or spec.label.lower() in clean_query):
            queried_actions.append(spec)
    actions_by_topic["copilot_actions"] = all_actions

    matched_keys: list[str] = []
    if clean_topic and clean_topic != "all" and clean_topic in CHAPTERS:
        matched_keys.append(clean_topic)
    for spec in queried_actions:
        if spec.topic in CHAPTERS and spec.topic not in matched_keys:
            matched_keys.append(spec.topic)

    if clean_query:
        tokens = [t for t in re.split(r"[\s,，。？?！!、/·]+", clean_query) if t]
        scored: list[tuple[int, str]] = []
        for key, chap in CHAPTERS.items():
            score = 0
            haystack = (chap["title"] + " " + chap["summary"] + " " + " ".join(chap["sections"])).lower()
            for kw in chap["keywords"]:
                kw_l = kw.lower()
                if kw_l in clean_query or clean_query in kw_l:
                    score += 5
            for tok in tokens:
                if len(tok) >= 2 and tok in haystack:
                    score += 2
            if score > 0:
                scored.append((score, key))
        scored.sort(key=lambda item: (-item[0], TOPIC_IDS.index(item[1])))
        for _, k in scored[:3]:
            if k not in matched_keys:
                matched_keys.append(k)

    def chapter(key: str, *, catalog: bool = False) -> dict:
        entry = CHAPTERS[key]
        return {
            "topic": key,
            "title": entry["title"],
            "entry_path": entry["entry_path"],
            "summary": entry["summary"],
            "available_actions": actions_by_topic[key],
            **({} if catalog else {"details": entry["sections"]}),
        }

    if clean_topic == "all":
        return {
            "version": APP_VERSION,
            "mode": "catalog_summary",
            "chapters": [chapter(key, catalog=True) for key in TOPIC_IDS],
            "available_actions": all_actions,
            "usage_hint": "查询具体 topic 获取操作细节。查询 copilot_actions 获取完整动作手册和组合示例。",
        }

    selected = matched_keys[:3] or ["overview"]
    return {
        "version": APP_VERSION,
        "matched_topics": selected,
        "chapters": [chapter(key) for key in selected],
        "available_topics": list(TOPIC_IDS),
        **(
            {"available_actions": all_actions}
            if "copilot_actions" in selected
            else {"available_actions": [spec.describe() for spec in queried_actions]}
            if queried_actions
            else {}
        ),
    }
