"""Single-source-of-truth Prism Platform Capability Manual for the Native Agent.

Whenever a user asks how a Prism module works, where a button lives, how THS/EastMoney
linkage or T+1 shadow trading operates, or how to configure notifications/persona/OCR,
the ``platform_guide`` Agent tool queries this structured manual so answers stay 100%
aligned with the live shipped application without bloating every turn's system prompt.
"""

from __future__ import annotations

import re
from typing import Any

from .futures_global import GLOBAL_BENCHMARKS
from .futures_workspace import UNIVERSE
from .release import APP_VERSION

DOMESTIC_FUTURES_COUNT = len(UNIVERSE)
GLOBAL_FUTURES_COUNT = len(GLOBAL_BENCHMARKS)
TOTAL_FUTURES_COUNT = DOMESTIC_FUTURES_COUNT + GLOBAL_FUTURES_COUNT

TOPIC_IDS = (
    "overview",
    "lhb_board",
    "trade_suite",
    "futures_global",
    "radar_intel",
    "market_kline",
    "screener_indicators",
    "copilot_privacy",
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
        ],
        "summary": (
            "Prism 是一套面向 A 股与大宗商品期货的一体化深度投研与半自动执行协同工作台，"
            "由八大核心工作区、顶栏『?』分场景交互导览、全站专业术语白话悬浮词典与右侧随行 Agent（快捷键 ⌘K / Ctrl+K）组成。"
        ),
        "sections": [
            f"全域速查：在行情或期货工作区点击顶栏『速查 /』，或按 /、⌘P（Ctrl+P），可直达 A 股、自选、{DOMESTIC_FUTURES_COUNT} 个国内期货品种、{GLOBAL_FUTURES_COUNT} 个全球外盘基准及工作区。",
            "1. 行情工作区 (/prism?mode=market)：A 股实时盘口、多周期 K 线、量价体检和产业链传导。市场全景展示涨跌家数、涨跌停、炸板率、情绪温度及 ETF 份额申赎，个股详情提供防雷日历与五年估值和股息率分位。",
            "2. 盘后龙虎榜 (/prism?mode=lhb)：每日收盘汇总沪深北交易所公开龙虎榜与上期/上期能源/郑商所期货主力持仓龙虎榜，提炼机构专用席位净买入榜、知名游资动向、拉萨散户集中营风险预警及个股买五/卖五席位拆解。",
            f"3. 期货研究 (/futures)：覆盖国内六大交易所 {DOMESTIC_FUTURES_COUNT} 个活跃品种与 {GLOBAL_FUTURES_COUNT} 个全球外盘基准（共 {TOTAL_FUTURES_COUNT} 品种）。可查看内外盘比价、期现基差、仓单、技术指标、会员席位及细分产业链画布上的龙头和中盘弹性联动标的。",
            "4. 风向雷达 (/prism?mode=radar)：7×24h 宏观/政策/大宗催化三级分级（T0核弹/T1强催化/T2快讯）、24h跨市场资金锚（含WTI油/布油/美黄金/伦铜）、Gemini 全球联网早午晚作战简报、新风向右下角淡入提醒及 T0 浏览器桌面通知。",
            "5. 圈内情报 (/prism?mode=intel)：群聊/调研线索结构化拆解（空仓/底仓/重仓分支）、客观盘口温度计核验、到期自动实盘对账，以及个人微信长按转发直入情报池。",
            "6. 全市场选股与指标实验室 (/prism?mode=screener & /prism?mode=indicators)：5日均量线×换手率×量比六大实战口诀一键扫描全A股，支持中文自然语言直译量化公式。",
            "7. 实盘与模拟舱 (/prism?mode=trade)：以损定量算仓与同花顺/东方财富条件单配方、A股 T+1 影子模拟盘（真实印花税/佣金/隔日解冻对账）、券商持仓截图阅后即焚同步底牌，并支持随行 Agent 直接调用算仓与模拟盘工具。",
            "8. 研究与复盘 (/prism?mode=reports)：深度研报归档库与跨股票/期货可证伪判断复盘账本；全站任意页面点击顶栏『?』可开启分模块新手指引，鼠标悬停带虚线的专业指标自动弹出白话解释。",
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
            "2. 个股买五 vs 卖五席位穿透：点击榜单任意股票，右侧自动展开当日买方前五与卖方前五营业部/机构席位明细，自动标注『机构专用』、『深/沪股通北向』、『知名游资席位（桑田路/溧阳路/章盟主/方新侠等）』及『拉萨散户T0集中营』，并支持一键跳转个股 K 线、算条件单或交给随行 Agent 拆解席位。",
            "3. 期货主力持仓龙虎榜（切换顶部『期货主力持仓榜』标签）：汇总上期所、上期能源与郑商所核心品种前 20 名会员多空总持仓比、当日多空增减净变动及头部期货席位（中信期货/国泰君安/永安/东证等）净增减动向，点击任意品种直达期货深度详情。",
            "4. 随行 Agent 联动：可直接对 Agent 提问『总结今天盘后龙虎榜机构买了哪些票』、『看看某只股票今天龙虎榜买五卖五席位』或『今天期货龙虎榜多空主力增减哪边占优』，Agent 会自动调用 dragon_tiger_summary 读取实时席位数据作答。",
        ],
    },
    "trade_suite": {
        "topic": "trade_suite",
        "title": "实盘与模拟三件套（T+1影子模拟盘 · 以损定量条件单 · 持仓截图同步）与 Agent 半自动投资闭环",
        "entry_path": "/prism?mode=trade",
        "keywords": [
            "t+1",
            "模拟盘",
            "影子",
            "算仓",
            "条件单",
            "同花顺",
            "东方财富",
            "东财",
            "联动",
            "持仓导入",
            "持仓截图",
            "ocr",
            "自动投资",
            "下单",
            "交易",
            "印花税",
            "价格笼子",
            "实盘",
        ],
        "summary": (
            "中国证监会严禁第三方软件代客托管券商交易密码或无人值守自动下单（违规抓包接口极易导致券商封号）。"
            "因此 Prism 采用合规机构最安全的『AI 算准参数 + 模拟盘先验胜率 + 本人手机 10 秒确认条件单』半自动闭环。"
        ),
        "sections": [
            "【功能一：A 股 T+1 影子模拟盘（切换顶部『T+1 模拟盘』标签）】\n"
            "• 作用：给用户和 Agent 一个 100% 还原真实 A 股摩擦成本的『实盘前试验田』与『策略跟单记账本』。\n"
            "• 真实规则：严格执行今日买入锁仓冻结、下一交易日（T+1）方可卖出；自动扣除卖出万分之五印花税（ETF免征）、万2.5佣金（最低5元起）及沪市过户费；科创板(688)自动校验 200股起+1股递增，主板/创业板校验 100股整手。\n"
            "• 怎么用：① 手动用法：在左侧输入股票代码（如 000977）、股数（或点 100/200/500/1000 快捷整手），成交价留空即按实时最新盘口撮合，点击『立即模拟买入（计入T+1）』；次日解冻后在持仓行一键点『卖出』或『止损单』；底部可随时重置 10万/30万/100万初始本金。② Agent 联动用法：直接在对话中对 Agent 说『帮我用模拟盘买入 200 股 000977 记录严选启动战法』或『查看我的 T+1 模拟盘持仓与胜率』，Agent 会直接调用 shadow_paper_order / shadow_portfolio_read 自动记账并跟踪净值！",
            "【功能二：以损定量 · 同花顺/东方财富条件单配方（切换顶部『算仓 · 条件单』标签）】\n"
            "• 作用：解决散户『看对方向却买重了亏大钱』或『科创/创业板触发 ±2% 价格笼子废单』的痛点。\n"
            "• 怎么与同花顺/东方财富联动：输入代码、买点模式（突破买入/回踩低吸）及账户总资金、单票上限%、单笔最大止损%（如总资金30万、单笔最多亏1.5%=4500元），系统自动反推精确整手股数、科创/创业板 ±2% 价格笼子保护限价，生成一对一的『同花顺 App（交易→条件单→股价条件 / 止盈止损）』或『东方财富 App（交易→智能条件单）』菜单路径与参数卡。每个数字旁可一键复制，也可点『推送至手机通知』发送到 Bark/企微/飞书，照着填入正版同花顺即可由券商云端自动盯盘触发！\n"
            "• Agent 联动用法：在对话中说『按我的风控帮我算一下 300308 的同花顺突破条件单』，Agent 会自动调用 trade_sizing_ticket 输出精确手数与条件单配方。",
            "【功能三：持仓截图同步底牌（切换顶部『持仓导入』标签）】\n"
            "• 作用：无需手动敲字录入实盘持仓。直接按 Ctrl+V / ⌘V 粘贴同花顺或东方财富持仓页截图（或粘贴文本明细），内存瞬时识别股票代码、持仓股数与成本价，原图阅后即焚（零落盘、零存库）。\n"
            "• 联动效果：核对确认后一键写入『私人仓位底牌』，后续个股 K 线图会自动画出你的持仓成本线与止损线，0-Token 盯盘守望会自动监控破位止损，随行 Agent 回答任何问题时都会自动结合你的真实仓位成数与持仓集中度给建议！",
        ],
    },
    "futures_global": {
        "topic": "futures_global",
        "title": f"期货研究 V2.5（{DOMESTIC_FUTURES_COUNT}国内活跃品种全覆盖 + {GLOBAL_FUTURES_COUNT}全球外盘 + 深度基差/仓单/五维技术指标解读）",
        "entry_path": "/futures",
        "keywords": [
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
            f"1. 全市场 {DOMESTIC_FUTURES_COUNT} 国内品种 + {GLOBAL_FUTURES_COUNT} 全球外盘：国内涵括贵金属、有色、黑色、能源化工、油脂油料软商品、生鲜农副、新能源航运及中金所股指/国债期货全部活跃品种；海外 24h 实时跳动 WTI原油(CL)、布油(OIL)、美黄金(GC)、伦铜(CAD)、美豆(S) 等 {GLOBAL_FUTURES_COUNT} 大基准，并自动按离岸汇率 USD/CNH 折算内外盘进口溢价。",
            "2. 现货基差与仓单库存深度解读：『现货基差』卡自动定级深度现货升水(Back)/平水/期货升水(Contango)，逐条拆解『当前基差水位、为什么形成该基差（现货紧缺vs远期预期/持仓成本）、期现回归对盘面的牵引与安全垫』；『仓单库存』卡自动将郑商所“张”折算为实物吨位，并交叉比对现货基差判断注册仓单增减对近月盘面的实盘压制或软逼仓弹性。",
            "3. 五大技术指标矩阵与前 20 会员持仓对决：『技术面』卡直接输出均线系统(MA5/10/20/60)、MACD(12,26,9)、KDJ(9,3,3)、BOLL布林通道(20,2)与RSI(14)/ATR波幅风控五维信号与中文实战解读；『交易所会员排名』全面覆盖上期所、上期能源及郑商所前 20 名多空持仓力量对比条与买五/卖五主力期货席位增减明细。",
            "4. 买卖方基本面研究与近 30 日机构观点演化：内置买方 vs 卖方主流观点对比卡（支持 AI 深度提炼分歧）与近 30 日公开期货研报演化轨迹。",
            "5. 细分产业链画布：跟踪集运物流、芳烃聚酯、纯碱玻璃、林浆纸和生猪禽蛋等链条。链上 A 股包括龙头与中盘弹性标的，从期货详情点击标的进入个股研究。调用 supply_chain_bridge 可按品种或链条核查映射；futures_spot_history 可核对同日同单位的期现基差及缺失披露日。",
            "6. 期限结构：随行 Agent 可调用 futures_term_structure 查询多个品种的近月、主力、远月合约价格、价差和年化展期收益率。交易所结算日报受限或未覆盖时可使用新浪同日合约行情。仓单按品种换算，新浪曲线采用较早仓单时会标明两个日期。",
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
            "bark",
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
            "3. 多源智能去重与新风向提醒：同一事件在财联社/新浪/东财等多源改写标题刷屏时，系统通过指纹+字面双字符集重叠度(≥0.6)自动合并为『多源共振 ×N』；页面挂着看盘时，新到达的 T0/T1 风向会在右下角淡入淡出浮现提示卡（7秒自动消散），点击雷达筛选栏『开启 T0 浏览器提醒』授权后，即便切到后台标签页，遇到 T0 级爆炸新闻也会弹出系统级桌面通知。",
            "4. 圈内情报池与微信转发入库 (/prism?mode=intel)：粘贴群消息自动拆解应对分支并附盘口温度计；点击右上角『微信转发入库』可绑定专属密钥（iOS 快捷指令或企业微信插件长按转发直入情报池）。",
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
            "股息率",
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
            "1. 多窗格专业 K 线：支持日/周/月线、前复权(QFQ)/不复权切换、滚轮与双指缩放、MA5/10/20/60 均线、BOLL 布林带、右侧筹码分布峰（获利盘比例与平均成本），以及副图成交量 MAVOL5/10 与 MACD/KDJ/RSI 切换；若已在实盘舱或底牌录入该股持仓，K 线自动叠加成本线与止损线。",
            "2. 换手率 × 量比四象限诊断：自动结合近 60 日股价高低分位判定『低位放量吸筹 / 高位分歧出货 / 高位对倒诱多 / 缩量锁仓』。",
            "3. 四层产业链传导与二阶深挖：右侧展示上游资源/商品期货锚、中游制造、下游应用实时涨跌共振，点击『AI 深挖二阶供应链』可穿透披露级客户/瓶颈供应商。",
            "4. 单股指标回测船坞：在个股右侧切换『量化体检与回测』，可一键回测均线/MACD或自定义口诀在该股历史上的触发次数、5日/10日/20日胜率与盈亏比。",
            "5. 防雷日历与五年估值：在个股核心估值区核对 PE、PB 与股息率分位，向下查看财报预约及改期、限售解禁和分红除权。Agent 可用 ashare_calendar 和 equity_valuation_percentiles 指定 as_of，只读该日已披露数据；亏损 PE、ETF 成分估值缺失与样本不足均会注明。",
            "6. ETF 份额申赎：市场全景列出最新净申赎、单位净值及披露滞后。价格回落、成交量未明显放大且份额持续净申购时标记底背离。Agent 可用 etf_share_flows 核查逐日份额、净值和信号。",
            "7. 多股强弱对比：Agent 可用 ashare_observations 一次读取最多 30 个 A 股或 ETF 代码的现价、涨跌幅、成交额、MA20 乖离率、5 日量比及近 20 日高点回撤，并核对来源、行情时点和缺数状态。",
            "8. 批量 K 线：Agent 可用 ashare_kline_batch 查询最多 30 个 A 股、ETF 和指数的日、周、月 K 线。指数请求前复权或后复权时返回不复权行情，实际口径见 effective_adjustment。已收盘日线跨重启复用，首次查询和刷新依赖公开行情源。",
            "9. 全市场广度与情绪：市场全景显示涨跌家数、涨跌停、炸板率和情绪温度。用 market_breadth_sentiment 核对各板限幅、20 日成交额和评分权重，可选行业强弱。用 margin_and_capital_flows 查询沪深融资余额变化、个股融资净买入、融资买入占成交比及可用的主力净流入。",
        ],
    },
    "screener_indicators": {
        "topic": "screener_indicators",
        "title": "全市场量价选股器与指标实验室（自然语言公式直译）",
        "entry_path": "/prism?mode=screener",
        "keywords": ["选股", "扫描", "严选启动", "口诀", "均量线", "指标实验室", "公式", "直译", "screener"],
        "summary": "支持 5300+ 只沪深京 A 股后台分批扫描，内置实战量价口诀与中文自然语言转指标公式。",
        "sections": [
            "1. 六大实战口诀一键快选 (/prism?mode=screener)：内置『严选启动（量上5日均量线 + 换手≥6% + 量比2.8~3.8 + 仅最新1根K线）』、『右侧防坑（叠加真阳线防长上影 + 站上MA20 + 流通市值≥25亿）』、『口诀启动』、『行情加速』、『低位吸筹』、『诱多排查』。",
            "2. 选股命中联动实盘与模拟：扫描结果每一行右侧均提供『行情 / 条件单 / 模拟买 / 分析』四颗快捷按钮，点『条件单』直接带入代码算仓，点『模拟买』一键送入 T+1 影子模拟盘验证战法胜率，点『按画像优中选优』交给 Agent 结合你的排雷清单精选 2~3 只标的。",
            "3. 指标实验室 (/prism?mode=indicators)：输入中文描述（如『5日线上穿10日线，成交量大于5日均量2倍』）即可生成可调参数指标，并用于个股回测或全市场扫描。",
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
        ],
        "summary": "跨页面常驻投研副驾，支持拖拽调宽、敏捷/深度双模切换、阅后即焚识图与零上下文污染的独立问题上报通道。",
        "sections": [
            "1. 敏捷 vs 深度双模：输入框左下角可切换『敏捷』（1~3步快速直出核心结论）与『深度』（调用巨潮公告 PDF 原文逐页核验财务数字并生成完整研报）；模型下拉框仅展示当前已激活可用的大模型，也可在右上角账号菜单『模型偏好与配额』设定个人默认模型。",
            "2. 附图瞬时识别（零上下文污染）：在随行 Agent 输入框直接按 Ctrl+V / ⌘V 粘贴K线图/研报表格/持仓图，或点击左下角『附图』按钮上传图片。系统在当轮用多模态模型瞬时提取结构化文字摘要送入分析，原图字节阅后即焚、绝不存入历史会话数据库，彻底杜绝多轮对话 Token 膨胀与跑偏污染。",
            "3. 独立『问题上报』通道（Bug 反馈不进对话）：遇到界面显示异常或功能报错时，点击 Agent 输入栏右下角『反馈』按钮（或粘贴截图后点提示条一键转入），自动附带当前页面路径、版本号、视口尺寸与近期前端诊断码及问题截图直达运维治理台，完全不占用投研对话上下文。",
            "4. 私人底牌、0-Token 盯盘与隐私物理隔离：点击 Agent 顶栏『底牌』可设置仓位成数与 0-Token 价格/关键词盯盘规则（后台每 45 秒免费行情轮询，零模型消耗）；点击『画像』可套用五大成熟投资流派模板。所有用户私有数据严格按账号物理隔离，Agent 绝不跨账号读取或将私人持仓拼入外部搜索词。",
        ],
    },
}


def lookup_platform_guide(topic: str = "", query: str = "") -> dict[str, Any]:
    """Return matching platform guide chapters in a compact (<3.5KB) payload for the Agent."""
    clean_topic = str(topic or "").strip().lower()
    clean_query = str(query or "").strip().lower()

    matched_keys: list[str] = []
    if clean_topic and clean_topic != "all" and clean_topic in CHAPTERS:
        matched_keys.append(clean_topic)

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

    if clean_topic == "all":
        return {
            "version": APP_VERSION,
            "mode": "catalog_summary",
            "chapters": [
                {
                    "topic": k,
                    "title": CHAPTERS[k]["title"],
                    "entry_path": CHAPTERS[k]["entry_path"],
                    "summary": CHAPTERS[k]["summary"],
                }
                for k in TOPIC_IDS
            ],
            "usage_hint": "如需某一模块的操作细节，请传入具体 topic（如 trade_suite / futures_global / radar_intel）再次查询。",
        }

    if not matched_keys:
        matched_keys = ["overview", "trade_suite"]

    selected = [CHAPTERS[k] for k in matched_keys[:3]]
    return {
        "version": APP_VERSION,
        "matched_topics": [c["topic"] for c in selected],
        "chapters": [
            {
                "topic": c["topic"],
                "title": c["title"],
                "entry_path": c["entry_path"],
                "summary": c["summary"],
                "details": c["sections"],
            }
            for c in selected
        ],
        "available_topics": list(TOPIC_IDS),
    }
