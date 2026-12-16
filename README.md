<div align="center">
  <img src="static/favicon.svg" alt="Prism Logo" width="60" height="60" />
  <h1>Prism</h1>
  <p><strong>可自行部署的开源多资产 AI 投研工作台 · Open-Source Self-Hosted Multi-Asset Research Workbench</strong></p>

  <p>
    <a href="https://github.com/doubleh-ai/prism/actions/workflows/ci.yml"><img src="https://github.com/doubleh-ai/prism/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="https://github.com/doubleh-ai/prism/releases"><img src="https://img.shields.io/github/v/release/doubleh-ai/prism?include_prereleases&label=release" alt="Release" /></a>
    <a href="https://github.com/doubleh-ai/prism/tags"><img src="https://img.shields.io/github/v/tag/doubleh-ai/prism?label=tag&color=2d6b58" alt="Latest Tag" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License" /></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12-3776AB.svg" alt="Python 3.12" /></a>
    <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome" /></a>
  </p>

  <p>
    <a href="#核心能力">核心能力</a> ·
    <a href="#设计原则">设计原则</a> ·
    <a href="#系统架构">系统架构</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#模型与环境变量配置">模型配置</a> ·
    <a href="#文档导航">文档导航</a> ·
    <a href="#开发与贡献">参与贡献</a>
  </p>
</div>

---

**Prism** 是可自行部署的只读行情与 AI 投研工作台。通过七大工作区查看股票、期货与公开市场事件，或结合随行 Agent 研究标的、记录判断并按公开行情复盘。行情保留可核验的来源，个人研究资料按账号隔离。

## 设计原则

| 原则 | 工程落地方式 |
|---|---|
| **事实与推断严格分离** | 行情交易日、公告发布时间与采集时间独立标注；外部数据源缺失或受限时显式提示 `unavailable / stale`，绝不插值、补零或静默编造数字。 |
| **多租户隐私物理隔离** | 每个账号拥有独立的投研画像、私有仓位底牌与个人盯盘规则；Agent 工具层内置防外泄护栏，管理统计仅保留脱敏聚合计数。 |
| **8 大模型厂商隔离直连** | 原生 HTTP 运行器直连 DeepSeek、MiniMax（国内/国际）、Kimi、智谱 GLM、Google Gemini、Claude 与 OpenAI，支持预算熔断、SSE 断线回放与真实取消。 |
| **零重型依赖 · 单机即跑** | Python 3.12 + FastAPI + SQLite WAL + 原生 Vanilla JS（无前端打包编译链、无 Redis/MQ 重中间件），克隆后 1 分钟即可启动完整工作台。 |

---

## 核心能力

### 1. 行情工作区 (`/prism`)

- **跨市场速查（Omni-Jump）**。从股票或期货工作区顶栏打开「速查 /」，也可按 `/` 或 `⌘P`，即时搜索沪深北 A 股、个人自选、80 个国内期货品种、16 个全球外盘基准及工作区并一键直达。
- **核心 ETF 份额申赎**。市场全景按披露日展示净申赎估算金额、单位净值和披露滞后，并标记价格回落时持续净申购的底背离。
- **全市场广度与情绪温度**。市场全景温度计显示涨跌家数、涨跌停、炸板率和情绪温度，数据缺口与过期状态随结果标明。
- **防雷日历与估值分位**。在个股详情核对财报预约及改期、限售解禁和分红除权，查看 PE、PB 与股息率的五年历史分位。可通过接口按历史日期查询当时已披露的数据，数据或口径不足时给出原因。
- **专业多维 K 线与私密标尺**：默认前复权（`QFQ`）支持 `60分 / 日 / 周 / 月` 秒级切换，内置 `BOLL` 布林通道、`VPOC` 筹码峰支撑阻力带、`MAVOL5 / MAVOL10` 双均量线、`MACD / KDJ / RSI` 三窗联动、信号入场边沿去重微标及个人持仓「成本 / 目标 / 止损」私密虚线。
- **四层穿透式产业链深挖与顺价锚**：融合财报 F10 主营构成与微笑曲线议价水位、近 60 日上下游收益率相关系数（`r`）与 `T-1` 领先识别、大宗商品成本/顺价极性 K 线同屏叠图（`+叠K线`），并支持按需调用检索与财报经营评述穿透二阶隐性卡脖子环节与高频跟踪路标。

### 2. 盘后龙虎榜 (`/prism?mode=lhb`)

- **A 股龙虎榜与期货会员持仓**。集中查看沪深北 A 股盘后龙虎榜，以及上期所、上期能源和郑商所重点期货品种的前 20 名会员多空持仓。

### 3. 商品期货极值与海内外因果看盘 (`/futures`)

- **国内 80 活跃品种全覆盖 + 外盘 16 全球定价锚**：完整覆盖 SHFE、INE、DCE、CZCE、GFEX、CFFEX 六大交易所全部 80 个活跃期货品种，并原生接入 **NYMEX WTI 原油、ICE 布伦特原油、COMEX 美黄金/美白银/美精铜、LME 伦铜/伦铝/伦锌/伦镍、CBOT 美豆/美豆油/美豆粕/美玉米** 等 16 个欧美核心合约，实时换算含增值税进口完税价与内外盘价差/比价，内置深度现货基差成因、仓单吨位折算与 MA/MACD/KDJ/BOLL/RSI 五维技术诊断。
- **买卖方基本面与盘面价差**。对读品种的供需叙事、成本锚与高频指标，按同日行情复算螺纹高炉毛利、卷螺差、大豆盘面榨利等加工利润、价差和比价。
- **细分期股产业链**。沿集运物流、芳烃聚酯、纯碱玻璃、林浆纸和生猪禽蛋等链条核查商品、加工利润与相关 A 股。画布同时展示龙头和中盘弹性标的，可跳转个股详情。
- **期现基差、官方仓单与近 30 日机构观点**。整合上期所、上期能源、郑商所、广期所官方仓单日报及大商所公开仓单序列。期现基差可按日回放，玻璃、生猪和鸡蛋采用经校验的单位换算。工作区提供近远月期限结构、近 30 日公开机构研报与定时异动预解读，期货快照接口附连续合约换月调整后收益率及疑似换月日期。

### 4. 全球与盘中突发风向雷达 (`/prism?mode=radar`)

- **6 路中英一手源并行巡检与跨源去重**：后台定时聚合财联社电报、新浪 7×24、东方财富全球快讯、美联储官方新闻稿（Fed RSS）、美国 SEC `8-K` 重大临时披露及 CNBC 全球科技/宏观源，内置跨源近义同题归并与 `T0 / T1 / T2` 反噪音分级，盘中新增催化支持页面浮动提示。
- **24h 跨市场与外盘资金锚（Cross-Asset Tape）**：0 Token 联动离岸人民币（`USD/CNH`）、沪深 300、恒生科指、纳斯达克及 24 小时外盘 WTI 油/布油/美黄金/伦铜与内盘主力涨跌，快速辨别盘中传闻与资金真共振。
- **实时联网溯源与多端推送**。支持按需调用 Google Gemini + `google_search` 核验。可将工作台安装为 PWA，并通过原生 Web Push 接收雷达事件、作战简报和私人盯盘提醒。每台设备可单独设置触发条件。

### 5. 圈内情报池与私人守望 (`/prism?mode=intel`)

- **圈内线索结构化、微信秒传与到期对账**：支持网页粘贴、企业微信加密回调（`AES-256-CBC`）及手机快捷指令 Webhook 秒级投递，自动剥离微信转发昵称时间戳、拆解「空仓 / 底仓 / 重仓」条件分支并叠加实时盘面冷热核验与到期收盘价对账。
- **私有仓位保险箱与 0-Token 守望**：用户可维护仅本人可见的总仓位成数与核心持仓（提问时自动注入本人 Agent 对号入座），并可用一句话自然语言创建 **45 秒周期零 Token 后台盯盘规则**（覆盖个股、指数、期货点位及快讯关键词）。

### 6. 全市场选股与指标实验室 (`/prism?mode=screener`、`/prism?mode=indicators`)

- **量价选股与历史回测**。按均量线、换手率、量比、涨跌幅、流通市值等条件扫描全市场。结果中的「行情」打开个股详情，「分析」将标的交给随行 Agent。「优中选优」核查候选标的的基本面、流动性和风险，并参考已配置的投研画像和回避清单。
- **自然语言指标公式**。将「成交量在 5 日线之上」等条件转为可调参数的指标，用于单股历史回测或全市场扫描。

### 7. 研究与复盘 (`/prism?mode=reports`)

- **多空判断与到期核验**。记录股票、期货与圈内情报的多空方向、目标验证位与失效条件，到期按公开收盘价对账。
- **研报归档**。在已完成的 Agent 回答上点击「收藏研报」即可留档。符合条件的深度研究在正文下方提供归档提示。Agent 可按公司或品种别名检索归档正文和研究记录，结构化知识条目支持全文检索。

### 跨工作区随行 Agent

- **入口与设置**。点击底部浮岛或按 `⌘K` / `Ctrl+K` 打开随行 Agent。控制中心可在底部浮岛、右侧拉手、左栏席位和顶栏入口中选择一项，并配置自动操作、跟随和默认推演深度。
- **敏捷与深度模式**。「敏捷」使用当前工作区的行情、估值与产业链快照快速分析。「深度」可调取公告 PDF 原文和公开市场数据核验。平台操作可查阅手册（`platform_guide`）。
- **工作区联动**。随行 Agent 可按请求创建指标、扫描全市场或指定候选股票、打开 K 线并叠加指标、添加自选和切换工作区。桌面可暂停跟随，手机可从对话回执跳转。
- **A 股与 ETF 批量比较**。随行 Agent 可一次读取最多 30 个候选标的的量价与均线数据，结合成交额、5 日量比和近 20 日高点回撤筛选板块或概念强势标的。
- **跨市场量化观测**。批量读取 A 股、ETF 和指数的 K 线，查询市场广度、沪深融资余额与个券杠杆变化，并比较期货近远月合约价格与可核对日期的仓单覆盖。
- **瞬时识图（零上下文污染）与独立异常上报**：对话框支持粘贴/上传 K 线、研报或盘口截图并在内存中提取单轮结构化摘要，原始 Base64 字节用完即毁不污染多轮历史；同时提供独立「反馈」弹窗附带截图、视口与版本诊断直达管理端。
- **5 套一键投研画像模板**：内置「稳健底仓 · 龙头白马」「主线景气 · 右侧趋势」「产业供需 · 股期联动」「催化快反 · 小仓试错」「低波红利 · 绝对收益」基础模板与个体化纪律记忆卡。

---

## 系统架构

```mermaid
flowchart TB
    subgraph Client["Web 工作台（桌面 + 移动端自适应 · 明暗双主题）"]
        UI_EQ["股票与选股 /prism"]
        UI_FUT["期货因果看盘 /futures"]
        UI_RAD["全球风向雷达 & 圈内情报"]
        UI_AG["随行私人 Agent 侧栏"]
    end

    subgraph Core["FastAPI 核心服务层（多租户会话 · CSRF · 配额熔断）"]
        AGENT["Native Agent<br/>双速模式 · SSE 断线回放 · 投研工具"]
        MKT["股票行情、选股与龙虎榜"]
        FUT["96 品种期货极值 & 内外比价引擎"]
        RADAR["风向雷达 90s 巡检 & 45s 零Token盯盘"]
    end

    subgraph External["外部模型矩阵 · 公开行情源 · 触达通道"]
        LLM["8 大隔离模型槽位<br/>DeepSeek · MiniMax · Kimi · GLM<br/>Gemini · Claude · OpenAI"]
        SRC["公开市场与监管信源<br/>沪深港美行情 · 交易所仓单 · 巨潮公告<br/>Fed RSS · SEC 8-K · Google Search"]
        PUSH["浏览器 Web Push 服务<br/>VAPID 验证与消息加密"]
    end

    DB[("SQLite (WAL 并发模式)<br/>账号隔离画像/底牌 · 会话事件流<br/>期货日线/仓单 · 复盘对账账本")]

    Client <--> Core
    AGENT <--> LLM
    MKT <--> SRC
    FUT <--> SRC
    RADAR <--> SRC
    RADAR --> PUSH
    Core <--> DB
```

---

## 快速开始

> **零密钥即可完整体验**：无需配置任何大模型 API Key，即可直接启动并浏览实时股票行情、盘后龙虎榜、条件选股、96 品种内外盘期货极值、全球风向雷达与圈内情报池；AI 对话可随时按需注入任意一家模型 Key 开启。

### 方式一：本地源码启动（推荐，Python 3.12）

```bash
git clone https://github.com/doubleh-ai/prism.git
cd prism

# 1. 创建虚拟环境并安装核心依赖
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# 2. 配置独立数据目录与初始账号
mkdir -p "$HOME/.local/share/prism-dev"
export STOCK_DATA_DIR="$HOME/.local/share/prism-dev"
export STOCK_LOG_FILE="$STOCK_DATA_DIR/app.log"
export ADMIN_USER=local-admin
read -r -s -p "Set local password: " ADMIN_PASS && echo
export ADMIN_PASS

# 3. 一键启动服务（默认监听 http://127.0.0.1:8088）
make PYTHON=.venv/bin/python run
```

启动后在浏览器打开 `http://127.0.0.1:8088` 登录，点击右上角 **`?`** 即可开启交互式功能导览。

### 方式二：Docker 容器部署

```bash
docker build -t prism:latest .
docker run -d --name prism \
  -p 8088:8088 \
  -v "$(pwd)/prism-data:/app/data" \
  -v "$(pwd)/prism-logs:/app/logs" \
  -e ADMIN_USER=admin \
  -e ADMIN_PASS=change-me-strong-password \
  -e DEEPSEEK_API_KEY=your-deepseek-key \
  prism:latest
```

> 生产公网部署建议前置 Nginx / Caddy 启用 HTTPS，并设置 `PRISM_COOKIE_SECURE=1` 与 `PRISM_ALLOWED_ORIGINS`。应用直接从进程环境变量读取配置，**不会自动读取磁盘 `.env` 文件**（[`.env.example`](.env.example) 仅作为配置清单参考）。

### 启用只读 MCP

自托管实例可通过 `PRISM_MCP_READ_TOKEN` 启用 24 项只读工具。工具包括批量 K 线、ETF 实时 IOPV 与折溢价率、盘中分时量能节奏与市场情绪、单季扣非与 ROE 拐点财务摘要、申万煤炭/钢铁行业成分（`ashare_industry_constituents`）、融资与资金流、多交易所期货期限结构与仓单/现货基差、事件雷达宏观主题映射及政策发布层级与量化条款标记，以及估值、财报日历、ETF 份额和工具健康状态。令牌须使用 32–512 个可打印且无空格的 ASCII 字符，并由客户端通过 `Authorization: Bearer` 发送。配置令牌后，高频查询默认启用有效期内内存 SWR 缓存并按交易时段定时预热常用传感器（上海交易日 09:15–15:15 每 75 秒、其余时段每 15 分钟，维护排空时自动暂停；设置 `PRISM_DISABLE_MCP_WARMER=1` 可关闭后台预热），缓存命中完整保留原始观测日期与缺数标记。浏览器工作区使用现有登录会话。HTTP 与 stdio 连接方式见 [只读 MCP API](docs/API.md#standalone-read-only-mcp)。

量化选股的「央企高股息」预设按披露筛选国务院国资委控股且股息率至少 3.5% 的 A 股。随行 Agent 与只读 MCP 共用 `ashare_sasac_dividend_screen`，可核对实际控制人、主要股东、分红口径与连续分红年数。

受限的 `GET /api/internal/mcp/symbols` 仅返回公开证券代码和名称。客户端可在本地按名称或拼音首字母查找，无需传输搜索词。目录读取与工具调用共享每进程每分钟 360 次的限额，`platform_health_probe` 免扣配额。

期货研究可按市场和产业筛选。境内涨跌分布排除过期、当日换月和缺失数据。在只读接口上，`futures_snapshot` 可用 `history_limit` 请求不超过 320 根同源日线。

在沪铜详情可问「基差和月差是否都支持近端走强？」，逐项查看证据、日期和缺口。保存后按原规则复盘。沪铜联合判断只核对目标日的原合约组合，换月不计胜负。其他品种按各自的复盘规则选择可比观测。
`ashare_fundamentals` 提供近四季度市销率（`ps_ttm`）及营业总收入披露兜底，和 `equity_valuation_percentiles` 一样可用 `as_of` 查看历史时点可用数据。没有可用历史披露时，基本面可返回 `pit_filtered_unavailable`。

日 K 线与已定稿的现货历史保存在 `STOCK_DATA_DIR` 对应数据目录的 SQLite 缓存，可跨进程重启复用。股票和 ETF 的只读 MCP 复权 K 线可附同日原始收盘价（`raw_close`）及复权因子（`adj_factor`），指数复权请求按原始点位读取。行情链会隔离异常报价，高频读取按交易阶段调整 SWR 缓存有效期。

---

## 模型与环境变量配置

所有模型服务商均采用**独立密钥槽位与独立协议适配器**，严禁跨厂商混用凭证。完整模板见 [`.env.example`](.env.example)：

| 变量名 | 用途说明 | 协议适配器 |
|---|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek 官方 API Key（`deepseek-chat` / `deepseek-reasoner`） | Anthropic Messages HTTP |
| `MINIMAX_CN_API_KEY` / `MINIMAX_API_KEY` | MiniMax 国内直连 / 国际站官方 API Key | Anthropic Messages HTTP |
| `KIMI_API_KEY` | Moonshot Kimi 官方 API Key（如 `kimi-k2`） | Anthropic Messages HTTP |
| `GLM_API_KEY` | 智谱清言 BigModel 官方 API Key（如 `glm-4.6`） | Anthropic Messages HTTP |
| `GEMINI_API_KEY` | Google AI Studio / Gemini 官方 Key（支持原生推理与雷达 `google_search` 溯源） | Gemini `generateContent` HTTP |
| `ANTHROPIC_API_KEY` | Anthropic Claude 官方 API Key | Anthropic Messages HTTP |
| `OPENAI_API_KEY` + `OPENAI_MODEL` | OpenAI 官方 API Key（需同时显式指定 `OPENAI_MODEL`，如 `gpt-4.1`） | OpenAI Responses HTTP |
| `PRISM_DEFAULT_MODEL` | 全站默认模型槽位 ID（用户也可在前端自由切换个人偏好模型） | 可选 |
| `STOCK_DATA_DIR` | SQLite 数据库与本地缓存目录 | 推荐设置 |
| `ADMIN_USER` / `ADMIN_PASS` | 首次启动自动创建的初始登录账号（也可使用 `scripts/create_user.py`） | 首次启动 |
| `PRISM_TUSHARE_TOKEN` | 可选 Tushare Pro Token，补充期货扩展量化数据复核 | 可选 |
| `PRISM_MCP_READ_TOKEN` / `PRISM_DISABLE_MCP_WARMER` | 可选独立只读 MCP Bearer 令牌（32–512 位 ASCII）；配置后默认启用定时传感器预热，设 `PRISM_DISABLE_MCP_WARMER=1` 可关闭预热 | 可选 |
| `PRISM_WECOM_CORP_ID` / `PRISM_WECOM_CALLBACK_TOKEN` / `PRISM_WECOM_ENCODING_AES_KEY` | 可选企业微信「微信插件」应用接收消息回调凭证，支持个人微信直接长按转发入库圈内情报池 | 可选（也可在管理台在线配置） |
| `PRISM_VAPID_PRIVATE_KEY` / `PRISM_VAPID_SUBJECT` | 可选 Web Push 私钥（32 字节 P-256 标量的 Base64URL 编码）和联系地址（`mailto:` 或 `https://`） | 默认生成并在 SQLite 保存密钥，联系地址为 `mailto:prism-notify@example.com` |
| `PRISM_COOKIE_SECURE` / `PRISM_ALLOWED_ORIGINS` | 生产 HTTPS Cookie 保护与允许的浏览器 Origin 白名单 | 生产推荐 |

Web Push 需要 HTTPS（本机回环地址可用于调试）和支持 Push API 的浏览器。在「风向雷达 → PWA 推送」安装应用、启用本机推送或向已订阅设备发送测试消息。自托管时保留持久化 SQLite 或稳定的 `PRISM_VAPID_PRIVATE_KEY`，更换密钥后设备需要重新订阅。

iOS/iPadOS 16.4 及以上需要先把网页添加到主屏幕，再从主屏幕打开并授权。[WebKit 主屏幕 Web Push 支持说明](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/)

---

## 文档导航

| 主题 | 文档链接 |
|---|---|
| 快速上手、模块导览与日常工作流 | [项目指南](docs/PROJECT_GUIDE.md) · [功能支持边界](docs/CAPABILITY_STATUS.md) |
| 系统架构、代码目录地图与扩展指南 | [架构与代码地图](docs/ARCHITECTURE.md) |
| Native Agent 状态机、预算控制与 SSE 回放 | [Native Agent 框架](docs/native-agent-framework.md) · [平台能力目录](docs/platform-capabilities.md) |
| 国内 80 活跃期货 + 16 全球外盘数据源矩阵、复权与价差口径 | [期货数据源矩阵](docs/FUTURES_DATA_SOURCES.md) · [期货研究说明](docs/futures-research.md) |
| 持仓风险检查、研究质量与诚实溯源边界 | [持仓与风险检查](docs/portfolio-risk.md) · [研究质量评估](docs/research-quality.md) |
| HTTP API 路由契约与安全边界 | [API Reference](docs/API.md) · [监控与管理边界](docs/monitoring-boundaries.md) |
| 产品克制原则、UI 视觉规范与发布流程 | [产品原则](docs/product-principles.md) · [界面规范](docs/ui-guidelines.md) · [发布规范](docs/release-process.md) |
| 历次版本演进记录 | [CHANGELOG.md](CHANGELOG.md) |

---

## 开发与贡献

欢迎提交 Issue 与 Pull Request！本项目采用**固定双分支（`dev` → PR → `main`）+ SemVer Tag 发布流**，提交前请运行仓库内置的一键门禁（需 Python 3.12 与 Node.js 22+）：

```bash
# 1. 安装锁定依赖与开发检查工具，并启用本地 Git 钩子
make install-dev
make hooks

# 2. 运行提交前全量门禁（开源卫生扫描 + 密钥隔离验证 + Ruff + Node 前端契约 + 核心 Pytest）
make check

# 3. 运行带覆盖率的全量测试套件
make test-cov
```

- **贡献规范**：详见 [CONTRIBUTING.md](CONTRIBUTING.md)、[AGENTS.md](AGENTS.md) 与 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
- **安全上报**：如发现潜在安全问题，请按 [SECURITY.md](SECURITY.md) 私密上报，请勿在公开 Issue 中贴出漏洞利用细节或任何真实密钥。
- **合规与免责声明**：Prism 仅用于个人与团队投资研究辅助、公开信息聚合与逻辑复盘，**不构成任何投资建议、收益承诺或自动化交易指令**。外部免费行情源与大语言模型输出均可能存在延迟、缺口或偏差，请始终以交易所及上市公司法定原始披露为准独立决策。

## License

Copyright © Prism Contributors. Licensed under the [Apache License 2.0](LICENSE).
