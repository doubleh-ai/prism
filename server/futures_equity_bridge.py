"""Cross-market supply-chain canvas and lead-lag divergence bridge (Futures ↔ Spot ↔ Margin ↔ A-Shares).

Connects the futures universe to:
1. Their 4-stage industrial transmission flow (Upstream Resource -> Midstream Margin Valve ->
   Current Futures/Spot/Inventory -> Downstream Application & Mapped A-Share Leaders);
2. Prism's curated A-share industry graph (`/api/industry/*` categories & tickers);
3. Read-only cached equity quotes in ``MarketCache`` to surface verifiable futures-vs-equity
   lead-lag divergence without making blocking external stock-API calls during `/card` reads.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from . import futures, futures_margins, futures_ontology


@dataclass(frozen=True)
class EquityAnchor:
    ticker: str
    name: str
    role: str
    stage: str  # "upstream" | "midstream" | "downstream"


@dataclass(frozen=True)
class SupplyChainDef:
    id: str
    name: str
    industry_category: str
    upstream_futures: tuple[str, ...]
    midstream_margins: tuple[str, ...]
    downstream_futures: tuple[str, ...]
    equities: tuple[EquityAnchor, ...]
    transmission_note: str


SUPPLY_CHAINS: dict[str, SupplyChainDef] = {
    "ferrous": SupplyChainDef(
        id="ferrous",
        name="黑色煤焦钢与铁合金链",
        industry_category="黑色冶炼",
        upstream_futures=("JM", "I"),
        midstream_margins=("rb_raw_margin", "coke_margin", "hc_rb_spread", "rb_i_ratio", "rb_jm_ratio"),
        downstream_futures=("J", "RB", "HC", "WR", "SF", "SM"),
        equities=(
            EquityAnchor("601088", "中国神华", "煤炭资源龙头", "upstream"),
            EquityAnchor("600985", "淮北矿业", "炼焦煤主力矿企", "upstream"),
            EquityAnchor("600019", "宝钢股份", "板材高炉龙头", "downstream"),
            EquityAnchor("000932", "华菱钢铁", "普特钢代表钢企", "downstream"),
            EquityAnchor("601699", "潞安环能", "喷吹煤与焦煤资源", "upstream"),
            EquityAnchor("000983", "山西焦煤", "炼焦煤开采与洗选", "upstream"),
            EquityAnchor("600740", "山西焦化", "焦炉开工与焦炭售价敏感", "midstream"),
            EquityAnchor("601686", "友发集团", "焊接钢管与镀锌管加工", "downstream"),
            EquityAnchor("002478", "常宝股份", "能源用无缝钢管加工", "downstream"),
            EquityAnchor("600569", "安阳钢铁", "高炉冶炼与平板材", "midstream"),
            EquityAnchor("601225", "陕西煤业", "优质动力煤与化工用煤龙头", "upstream"),
        ),
        transmission_note="焦煤/铁矿决定高炉铁水成本底，焦化毛利反映钢焦博弈；盘面炼钢毛利走阔易刺激钢厂复产并拉动硅铁锰硅招标。",
    ),
    "nonferrous": SupplyChainDef(
        id="nonferrous",
        name="有色金属冶炼与加工链",
        industry_category="有色金属",
        upstream_futures=("AO",),
        midstream_margins=("al_ao_margin",),
        downstream_futures=("CU", "BC", "AL", "AD", "ZN", "PB", "NI", "SN", "SS"),
        equities=(
            EquityAnchor("601899", "紫金矿业", "全球铜金矿业龙头", "upstream"),
            EquityAnchor("600362", "江西铜业", "铜冶炼与加工龙头", "midstream"),
            EquityAnchor("601600", "中国铝业", "氧化铝—电解铝一体化", "midstream"),
            EquityAnchor("000807", "云铝股份", "绿电水电铝弹性标的", "downstream"),
            EquityAnchor("000603", "盛达资源", "银铅锌多金属矿开采", "upstream"),
            EquityAnchor("000630", "铜陵有色", "铜冶炼加工与铜精矿", "midstream"),
            EquityAnchor("600595", "中孚实业", "电解铝及铝精深加工", "midstream"),
            EquityAnchor("603876", "鼎胜新材", "铝箔加工与电池铝箔", "downstream"),
            EquityAnchor("000333", "美的集团", "白电空调铜管与铝箔终端龙头", "downstream"),
            EquityAnchor("000651", "格力电器", "空调压缩机与紫铜管终端龙头", "downstream"),
        ),
        transmission_note="上游矿端与氧化铝供给约束决定成本支撑，电解铝4500万吨产能天花板下，氧化铝让利直接增厚冶炼端盈利。",
    ),
    "new_energy": SupplyChainDef(
        id="new_energy",
        name="硅光锂电新能源材料链",
        industry_category="锂电池",
        upstream_futures=("SI",),
        midstream_margins=("ps_si_margin",),
        downstream_futures=("PS", "LC"),
        equities=(
            EquityAnchor("002460", "赣锋锂业", "锂矿与锂盐龙头", "upstream"),
            EquityAnchor("600438", "通威股份", "工业硅—多晶硅料龙头", "midstream"),
            EquityAnchor("601012", "隆基绿能", "单晶硅片与光伏组件", "downstream"),
            EquityAnchor("300750", "宁德时代", "动力与储能电池龙头", "downstream"),
            EquityAnchor("002240", "盛新锂能", "锂矿原料与锂盐", "upstream"),
            EquityAnchor("002756", "永兴材料", "云母提锂与碳酸锂", "midstream"),
            EquityAnchor("001269", "欧晶科技", "光伏硅片用石英坩埚", "downstream"),
            EquityAnchor("300390", "天华新能", "电池级锂盐生产", "midstream"),
            EquityAnchor("002594", "比亚迪", "磷酸铁锂电池与新能源汽车终端龙头", "downstream"),
        ),
        transmission_note="工业硅受西南丰枯水电价驱动传导至多晶硅；碳酸锂期现库存消化与A股锂矿/电池排产预期常出现先行或滞后劈叉。",
    ),
    "precious": SupplyChainDef(
        id="precious",
        name="贵金属与铂族宏观矿企链",
        industry_category="贵金属",
        upstream_futures=("AU", "PT", "PD"),
        midstream_margins=("au_ag_ratio",),
        downstream_futures=("AG",),
        equities=(
            EquityAnchor("600547", "山东黄金", "高弹性黄金矿产龙头", "upstream"),
            EquityAnchor("600489", "中金黄金", "央企金铜矿山主力", "upstream"),
            EquityAnchor("000975", "山金国际", "低成本金银矿企", "downstream"),
            EquityAnchor("600459", "贵研铂业", "铂族催化与贵金属回收龙头", "downstream"),
            EquityAnchor("002155", "湖南黄金", "黄金锑矿与冶炼", "upstream"),
            EquityAnchor("600531", "豫光金铅", "铅冶炼伴生白银提炼", "midstream"),
            EquityAnchor("002716", "湖南白银", "白银冶炼与深加工", "midstream"),
            EquityAnchor("600612", "老凤祥", "金饰加工与零售需求", "downstream"),
        ),
        transmission_note="沪金锚定美债实际利率与央行购金，金银比与铂钯价差衡量避险情绪及光伏电子/汽车尾气催化工业需求弹性。",
    ),
    "energy_chem": SupplyChainDef(
        id="energy_chem",
        name="原油芳烃与煤化工烯烃聚酯链",
        industry_category="能源化工",
        upstream_futures=("SC", "PG", "MA", "PX", "BZ"),
        midstream_margins=("mto_spread", "px_ta_margin"),
        downstream_futures=(
            "LU",
            "FU",
            "TA",
            "PF",
            "PR",
            "EG",
            "L",
            "PP",
            "EB",
            "BU",
            "UR",
            "RU",
            "NR",
            "BR",
            "SP",
        ),
        equities=(
            EquityAnchor("601857", "中国石油", "上游油气开采龙头", "upstream"),
            EquityAnchor("600989", "宝丰能源", "煤制烯烃成本标杆", "midstream"),
            EquityAnchor("002493", "荣盛石化", "炼化—PX—PTA芳烃大厂", "midstream"),
            EquityAnchor("601058", "赛轮轮胎", "天然胶/合成胶下游轮胎龙头", "downstream"),
            EquityAnchor("600938", "中国海油", "海上油气勘探与开采", "upstream"),
            EquityAnchor("600968", "海油发展", "海上油气生产设施运营", "upstream"),
            EquityAnchor("000059", "华锦股份", "炼油与烯烃加工一体化", "midstream"),
            EquityAnchor("600160", "巨化股份", "氟化工原料与制冷剂加工", "downstream"),
            EquityAnchor("601966", "玲珑轮胎", "乘用车与商用车轮胎制造", "downstream"),
        ),
        transmission_note="原油与煤炭构成国内化工双成本锚；PX—PTA—短纤/瓶片芳烃聚酯链与甲醇MTO烯烃链共同刻画中游装置利润传导。",
    ),
    "building_chem": SupplyChainDef(
        id="building_chem",
        name="氯碱纯碱与地产竣工林木建材链",
        industry_category="建材氯碱",
        upstream_futures=("SA", "SH", "LG"),
        midstream_margins=("fg_sa_margin",),
        downstream_futures=("FG", "V", "FB", "BB"),
        equities=(
            EquityAnchor("000683", "远兴能源", "天然碱低成本龙头", "upstream"),
            EquityAnchor("601216", "君正集团", "氯碱PVC电石一体化", "midstream"),
            EquityAnchor("601636", "旗滨集团", "浮法与光伏玻璃龙头", "downstream"),
            EquityAnchor("002043", "兔宝宝", "装饰板材与定制家居龙头", "downstream"),
        ),
        transmission_note="纯碱直供浮法/光伏玻璃，烧碱与PVC形成氯碱平衡，原木与两板直接映射房建模板与室内家装竣工景气。",
    ),
    "oilseed_feed": SupplyChainDef(
        id="oilseed_feed",
        name="油籽压榨、软商品与生猪养殖链",
        industry_category="农牧饲渔",
        upstream_futures=("A", "B", "RS", "C", "PK", "CF", "SR"),
        midstream_margins=(
            "soy_crush_margin",
            "oil_meal_ratio",
            "y_p_spread",
            "m_rm_spread",
            "hog_feed_ratio",
        ),
        downstream_futures=("M", "RM", "Y", "P", "OI", "CS", "RR", "CY", "LH", "JD", "AP", "CJ"),
        equities=(
            EquityAnchor("000998", "隆平高科", "玉米水稻种业龙头", "upstream"),
            EquityAnchor("300999", "金龙鱼", "油籽压榨与包装油龙头", "midstream"),
            EquityAnchor("002311", "海大集团", "水产禽畜饲料龙头", "downstream"),
            EquityAnchor("002714", "牧原股份", "生猪自繁自养成本标杆", "downstream"),
        ),
        transmission_note="进口大豆（豆二）经油厂压榨产出豆粕与豆油，与玉米共同构成生猪/蛋鸡饲料成本（猪料比），直接映射养殖企业远期毛利。",
    ),
    "shipping": SupplyChainDef(
        id="shipping",
        name="集运欧线与跨境航运物流链",
        industry_category="航运港口",
        upstream_futures=("LU", "FU"),
        midstream_margins=(),
        downstream_futures=("EC",),
        equities=(
            EquityAnchor("601919", "中远海控", "集装箱班轮欧线龙头", "midstream"),
            EquityAnchor("601872", "招商轮船", "油散集综合航运", "upstream"),
            EquityAnchor("600018", "上港集团", "上海母港集装箱枢纽", "downstream"),
            EquityAnchor("601598", "中国外运", "跨境货运代理下游", "downstream"),
            EquityAnchor("600026", "中远海能", "油轮运力与燃料成本观察", "upstream"),
            EquityAnchor("603565", "中谷物流", "内贸集运与支线运力观察", "midstream"),
            EquityAnchor("603128", "华贸物流", "跨境货代与国际海运履约", "downstream"),
            EquityAnchor("601018", "宁波港", "宁波舟山港码头吞吐", "downstream"),
        ),
        transmission_note="EC以三期SCFIS欧线结算指数现金交割。低硫燃料油与燃料油是船燃成本参考，支线、货代和港口提供不同环节的交叉证据。",
    ),
    "financial_macro": SupplyChainDef(
        id="financial_macro",
        name="中金所股指与国债宏观金融定价链",
        industry_category="多元金融",
        upstream_futures=("TS", "TF", "T", "TL"),
        midstream_margins=("tl_ts_spread",),
        downstream_futures=("IH", "IF", "IC", "IM"),
        equities=(
            EquityAnchor("600030", "中信证券", "头部综合券商与衍生品做市龙头", "midstream"),
            EquityAnchor("300059", "东方财富", "两融与市场成交弹性先锋", "downstream"),
            EquityAnchor("600036", "招商银行", "上证50/沪深300高股息核心权重", "upstream"),
            EquityAnchor("601318", "中国平安", "长久期国债配置与权益双轮险企", "downstream"),
        ),
        transmission_note="国债期货刻画短中超长端无风险利率曲线，四大股指期货（IH/IF/IC/IM）映射大盘红利与中小成长风格强弱及量化对冲贴水。",
    ),
    "polyester_aromatics": SupplyChainDef(
        id="polyester_aromatics",
        name="芳烃聚酯与化纤纺织链",
        industry_category="能源化工",
        upstream_futures=("SC", "PX", "BZ", "TA", "EG"),
        midstream_margins=("ta_pf_spread", "px_ta_margin"),
        downstream_futures=("PF", "PR", "CY"),
        equities=(
            EquityAnchor("600346", "恒力石化", "炼油、芳烃与PTA供应", "upstream"),
            EquityAnchor("002493", "荣盛石化", "炼化一体化与芳烃供应", "upstream"),
            EquityAnchor("601233", "桐昆股份", "涤纶长丝与PTA一体化", "midstream"),
            EquityAnchor("603225", "新凤鸣", "涤纶长丝与短纤", "midstream"),
            EquityAnchor("000703", "恒逸石化", "PTA与聚酯纤维产销", "midstream"),
            EquityAnchor("603055", "台华新材", "功能性化纤面料与织造", "downstream"),
            EquityAnchor("002254", "泰和新材", "氨纶与芳纶纤维应用", "downstream"),
        ),
        transmission_note="原油、PX经PTA传导至聚酯短纤及瓶片，乙二醇提供另一条成本腿。纯苯和棉纱分别作为芳烃与织造的关联参照。",
    ),
    "glass_building_materials": SupplyChainDef(
        id="glass_building_materials",
        name="纯碱玻璃与地产竣工建材链",
        industry_category="建材氯碱",
        upstream_futures=("SA", "SH", "JM"),
        midstream_margins=("sa_fg_spread", "fg_sa_margin"),
        downstream_futures=("FG", "V", "FB", "BB"),
        equities=(
            EquityAnchor("000683", "远兴能源", "天然碱供应与成本", "upstream"),
            EquityAnchor("600409", "三友化工", "纯碱供应与氯碱联产", "upstream"),
            EquityAnchor("601636", "旗滨集团", "浮法玻璃与光伏玻璃生产", "midstream"),
            EquityAnchor("000012", "南玻A", "浮法与建筑节能玻璃", "midstream"),
            EquityAnchor("600586", "金晶科技", "浮法玻璃与纯碱一体化", "midstream"),
            EquityAnchor("000786", "北新建材", "石膏板及配套建材", "downstream"),
            EquityAnchor("002271", "东方雨虹", "建筑防水材料供需", "downstream"),
            EquityAnchor("002372", "伟星新材", "建筑管道与室内安装", "downstream"),
        ),
        transmission_note="纯碱是浮法玻璃主要原料之一，烧碱与PVC并看氯碱平衡。焦煤是煤系成本参照，两板用于交叉观察地产竣工需求。",
    ),
    "pulp_paper": SupplyChainDef(
        id="pulp_paper",
        name="林浆纸与特种纸包装链",
        industry_category="轻工制造",
        upstream_futures=("LG", "SP"),
        midstream_margins=(),
        downstream_futures=(),
        equities=(
            EquityAnchor("002078", "太阳纸业", "林浆纸一体化与自制浆", "upstream"),
            EquityAnchor("600966", "博汇纸业", "制浆与白卡纸加工", "midstream"),
            EquityAnchor("603733", "仙鹤股份", "特种纸开发与生产", "midstream"),
            EquityAnchor("605007", "五洲特纸", "食品包装纸与工业特种纸", "midstream"),
            EquityAnchor("002511", "中顺洁柔", "生活用纸与终端消费", "downstream"),
            EquityAnchor("002831", "裕同科技", "纸质包装设计与加工", "downstream"),
        ),
        transmission_note="原木是木材上游的参照，期货纸浆锚定漂针浆。纸企的浆种配方和终端提价兑现决定原料涨跌的传导强度。",
    ),
    "agri_livestock_sideline": SupplyChainDef(
        id="agri_livestock_sideline",
        name="生猪禽蛋与果品农副链",
        industry_category="农牧饲渔",
        upstream_futures=("C", "M", "RM"),
        midstream_margins=("corn_hog_ratio", "hog_feed_ratio"),
        downstream_futures=("LH", "JD", "AP", "CJ", "PK"),
        equities=(
            EquityAnchor("002714", "牧原股份", "生猪自繁自养与出栏", "midstream"),
            EquityAnchor("300498", "温氏股份", "生猪与黄羽鸡养殖", "midstream"),
            EquityAnchor("603477", "巨星农牧", "生猪出栏与饲料加工", "midstream"),
            EquityAnchor("001201", "东瑞股份", "生猪养殖与供港销售", "midstream"),
            EquityAnchor("002311", "海大集团", "禽畜饲料与原料采购", "upstream"),
            EquityAnchor("000876", "新希望", "饲料供应与养殖联动", "upstream"),
            EquityAnchor("002582", "好想你", "红枣加工与消费", "downstream"),
            EquityAnchor("000895", "双汇发展", "生猪屠宰与肉品加工", "downstream"),
        ),
        transmission_note="玉米、豆粕和菜粕影响养殖饲料成本，生猪与禽蛋需结合出栏和消费判断。苹果、红枣、花生单独观察产地供给与加工需求。",
    ),
    "agri_oils": SupplyChainDef(
        id="agri_oils",
        name="油籽压榨与油脂饲用链",
        industry_category="农牧饲渔",
        upstream_futures=("A", "B", "RS"),
        midstream_margins=("soy_crush_margin", "oil_meal_ratio", "y_p_spread", "m_rm_spread"),
        downstream_futures=("M", "RM", "Y", "P", "OI"),
        equities=(
            EquityAnchor("600313", "农发种业", "豆类和油料种业", "upstream"),
            EquityAnchor("300999", "金龙鱼", "油籽压榨与包装食用油", "midstream"),
            EquityAnchor("000639", "西王食品", "油脂加工与小包装食用油", "midstream"),
            EquityAnchor("600598", "北大荒", "大豆等农作物种植", "upstream"),
            EquityAnchor("002311", "海大集团", "蛋白粕饲料消费", "downstream"),
            EquityAnchor("603336", "宏辉果蔬", "农产品加工及食用油业务观察", "downstream"),
        ),
        transmission_note="进口和国产油籽供给通过压榨传导至油脂与蛋白粕，包装食用油需求和饲料配方有不同订单周期。",
    ),
    "soft_agri": SupplyChainDef(
        id="soft_agri",
        name="粮糖棉与软商品加工链",
        industry_category="农牧饲渔",
        upstream_futures=("C", "CF", "SR"),
        midstream_margins=(),
        downstream_futures=("CS", "RR", "CY"),
        equities=(
            EquityAnchor("000998", "隆平高科", "稻谷与玉米种业", "upstream"),
            EquityAnchor("600359", "新农开发", "棉种与棉花种植加工", "upstream"),
            EquityAnchor("000833", "粤桂股份", "甘蔗制糖与糖业产销", "midstream"),
            EquityAnchor("000930", "中粮科技", "玉米淀粉及发酵深加工", "midstream"),
            EquityAnchor("000726", "鲁泰A", "棉纺织造与色织面料", "downstream"),
            EquityAnchor("600737", "中粮糖业", "食糖生产、加工与流通", "downstream"),
        ),
        transmission_note="分开观察稻谷与玉米政策、糖料榨季和棉花收获期，再用淀粉与纺织订单核验原料价格传导。",
    ),
}
SUPPLY_CHAINS["financials"] = replace(SUPPLY_CHAINS["financial_macro"], id="financials")

# Reverse map from Prism industry_nodes.category -> linked futures varieties for bidirectional navigation
INDUSTRY_TO_FUTURES: dict[str, list[dict[str, str]]] = {
    "锂电池": [
        {"symbol": "LC", "name": "碳酸锂", "role": "正极锂盐定价锚"},
        {"symbol": "NI", "name": "沪镍", "role": "三元前驱体原料"},
        {"symbol": "CU", "name": "沪铜", "role": "锂电铜箔原料"},
        {"symbol": "AL", "name": "沪铝", "role": "电池壳体与铝箔"},
    ],
    "光伏": [
        {"symbol": "PS", "name": "多晶硅", "role": "光伏硅料核心锚"},
        {"symbol": "SI", "name": "工业硅", "role": "上游晶硅原料"},
        {"symbol": "AG", "name": "沪银", "role": "光伏正面银浆原料"},
        {"symbol": "FG", "name": "玻璃", "role": "玻璃产业链参考"},
    ],
    "电动车": [
        {"symbol": "LC", "name": "碳酸锂", "role": "电芯成本锚"},
        {"symbol": "HC", "name": "热卷", "role": "车身板材原料"},
        {"symbol": "AL", "name": "沪铝", "role": "轻量化用铝"},
        {"symbol": "RU", "name": "天然橡胶", "role": "轮胎原料"},
    ],
    "半导体": [
        {"symbol": "SN", "name": "沪锡", "role": "电子封装焊料锚"},
        {"symbol": "SI", "name": "工业硅", "role": "高纯硅基原料"},
        {"symbol": "CU", "name": "沪铜", "role": "引线框架与覆铜板"},
    ],
    "黑色冶炼": [
        {"symbol": "JM", "name": "焦煤", "role": "上游炼焦原料"},
        {"symbol": "I", "name": "铁矿石", "role": "上游高炉炉料"},
        {"symbol": "RB", "name": "螺纹钢", "role": "建筑钢材成材"},
        {"symbol": "HC", "name": "热卷", "role": "制造业板材成材"},
    ],
    "有色金属": [
        {"symbol": "CU", "name": "沪铜", "role": "铜产业链核心"},
        {"symbol": "AL", "name": "沪铝", "role": "电解铝定价"},
        {"symbol": "AO", "name": "氧化铝", "role": "铝冶炼原料"},
        {"symbol": "NI", "name": "沪镍", "role": "镍及不锈钢原料"},
        {"symbol": "SN", "name": "沪锡", "role": "锡焊料定价"},
    ],
    "贵金属": [
        {"symbol": "AU", "name": "沪金", "role": "黄金定价基准"},
        {"symbol": "AG", "name": "沪银", "role": "白银及金银比"},
    ],
    "能源化工": [
        {"symbol": "SC", "name": "原油", "role": "油化总成本锚"},
        {"symbol": "MA", "name": "甲醇", "role": "煤化工与MTO原料"},
        {"symbol": "TA", "name": "PTA", "role": "聚酯化纤核心"},
        {"symbol": "PP", "name": "聚丙烯", "role": "通用塑料成材"},
        {"symbol": "RU", "name": "天然橡胶", "role": "轮胎橡胶原料"},
    ],
    "建材氯碱": [
        {"symbol": "SA", "name": "纯碱", "role": "重碱原料"},
        {"symbol": "FG", "name": "玻璃", "role": "竣工浮法玻璃"},
        {"symbol": "SH", "name": "烧碱", "role": "氯碱液碱"},
        {"symbol": "V", "name": "PVC", "role": "管材型材树脂"},
    ],
    "农牧饲渔": [
        {"symbol": "B", "name": "豆二", "role": "进口压榨大豆"},
        {"symbol": "M", "name": "豆粕", "role": "蛋白饲料核心"},
        {"symbol": "C", "name": "玉米", "role": "能量饲料核心"},
        {"symbol": "LH", "name": "生猪", "role": "养殖终端定价"},
        {"symbol": "Y", "name": "豆油", "role": "植物油脂基准"},
    ],
    "航运港口": [
        {"symbol": "EC", "name": "集运欧线", "role": "亚欧集装箱运价指数"},
        {"symbol": "SC", "name": "原油", "role": "船燃能源成本参考"},
        {"symbol": "LU", "name": "低硫燃料油", "role": "低硫船燃成本参考"},
        {"symbol": "FU", "name": "燃料油", "role": "燃料油价格参照"},
    ],
    "轻工制造": [
        {"symbol": "LG", "name": "原木", "role": "林木原料背景"},
        {"symbol": "SP", "name": "纸浆", "role": "针叶浆成本参考"},
    ],
    "AI算力与服务器": [
        {"symbol": "CU", "name": "沪铜", "role": "高速铜缆/覆铜板与散热核心金属"},
        {"symbol": "SN", "name": "沪锡", "role": "服务器主板与芯片封测焊料锚"},
        {"symbol": "AL", "name": "沪铝", "role": "服务器机箱与液冷散热片原料"},
        {"symbol": "AG", "name": "沪银", "role": "高频连接器与电子浆料金属"},
    ],
    "人形机器人与精密制造": [
        {"symbol": "CU", "name": "沪铜", "role": "电机绕组与线束铜材锚"},
        {"symbol": "AL", "name": "沪铝", "role": "轻量化机身与压铸结构件"},
        {"symbol": "HC", "name": "热卷", "role": "精密结构钢与轴承毛坯"},
    ],
    "电网设备与算力电力": [
        {"symbol": "CU", "name": "沪铜", "role": "变压器绕组与高压电缆核心成本"},
        {"symbol": "AL", "name": "沪铝", "role": "架空导线与开关壳体用铝"},
        {"symbol": "SI", "name": "工业硅", "role": "硅钢片与功率器件上游材料"},
    ],
    "消费电子与智能硬件": [
        {"symbol": "CU", "name": "沪铜", "role": "FPC软板与连接器铜箔原料"},
        {"symbol": "SN", "name": "沪锡", "role": "SMT精密贴装电子焊料"},
        {"symbol": "AG", "name": "沪银", "role": "导电银浆与触点贵金属"},
    ],
    "家电与出海智造": [
        {"symbol": "CU", "name": "沪铜", "role": "空调两器铜管与电机核心成本"},
        {"symbol": "AL", "name": "沪铝", "role": "换热翅片与压铸结构件原料"},
        {"symbol": "HC", "name": "热卷", "role": "白电箱体冷轧基板成本锚"},
        {"symbol": "PP", "name": "聚丙烯", "role": "家电注塑外壳改性塑料成本"},
        {"symbol": "EC", "name": "集运欧线", "role": "家电出口海运履约运价锚"},
    ],
    "医药生物与创新器械": [
        {"symbol": "C", "name": "玉米", "role": "抗生素/维生素生物发酵底物原料"},
        {"symbol": "MA", "name": "甲醇", "role": "大宗医药中间体有机溶剂参考"},
    ],
    "煤炭电力与高股息能源": [
        {"symbol": "JM", "name": "焦煤", "role": "煤炭板块情绪与煤价弹性锚"},
        {"symbol": "SC", "name": "原油", "role": "全球一次能源热值定价基准"},
        {"symbol": "SI", "name": "工业硅", "role": "西南枯水期电力成本敏感参照"},
    ],
    "稀土": [
        {"symbol": "CU", "name": "沪铜", "role": "永磁电机电磁线协同金属"},
        {"symbol": "AL", "name": "沪铝", "role": "轻量化电机壳体结构件"},
    ],
    "白酒": [
        {"symbol": "C", "name": "玉米", "role": "酿造原粮与包装燃料乙醇锚"},
        {"symbol": "FG", "name": "玻璃", "role": "酒瓶包材硅酸盐成本参考"},
    ],
}


def _cached_equity_quotes(tickers: tuple[EquityAnchor, ...]) -> dict[str, dict]:
    """Read-only non-blocking lookup from MarketCache so `/card` never stalls on external equity HTTP."""
    out: dict[str, dict] = {}
    try:
        from .market.factory import get_chain

        chain = get_chain()
        for eq in tickers:
            for provider in chain.providers:
                key = chain._cache_key("quote", provider.name, eq.ticker)
                val, _ = chain.cache.get_stale(key)
                if isinstance(val, dict) and isinstance(val.get("price"), (int, float)):
                    out[eq.ticker] = {
                        "price": val.get("price"),
                        "change_pct": val.get("change_pct"),
                        "source": val.get("source") or provider.name,
                    }
                    break
    except Exception:
        pass
    return out


def _sibling_pill(sym: str, current_symbol: str, histories: dict[str, list[dict] | None]) -> dict:
    name = futures.PRODUCTS.get(sym, (sym,))[0]
    bars = histories.get(sym) or []
    close = bars[-1]["close"] if bars else None
    day = bars[-1]["date"] if bars else None
    chg_1d = (
        round((bars[-1]["close"] / bars[-2]["close"] - 1.0) * 100.0, 2)
        if len(bars) >= 2 and bars[-2].get("close")
        else None
    )
    chg_5d = (
        round((bars[-1]["close"] / bars[-6]["close"] - 1.0) * 100.0, 2)
        if len(bars) >= 6 and bars[-6].get("close")
        else None
    )
    return {
        "symbol": sym,
        "name": name,
        "is_current": sym == current_symbol,
        "close": close,
        "change_1d_pct": chg_1d,
        "change_5d_pct": chg_5d,
        "data_as_of": day,
    }


def build_chain_canvas(
    symbol: str,
    card: dict,
    histories: dict[str, list[dict] | None],
    margins: list[dict],
) -> dict:
    """Build the 4-stage interactive Futures-Spot-Margin-Equity Supply-Chain Canvas for ``symbol``."""
    code = symbol.strip().upper()
    meta = futures_ontology.get(code)
    chain_id = meta.chain_id if meta and meta.chain_id in SUPPLY_CHAINS else "ferrous"
    chain = SUPPLY_CHAINS[chain_id]
    eq_quotes = _cached_equity_quotes(chain.equities)

    up_futs = [_sibling_pill(s, code, histories) for s in chain.upstream_futures[:5]]
    dn_futs = [_sibling_pill(s, code, histories) for s in chain.downstream_futures[:5]]
    up_eqs = [
        {
            "ticker": e.ticker,
            "name": e.name,
            "role": e.role,
            **(eq_quotes.get(e.ticker) or {}),
        }
        for e in chain.equities
        if e.stage in {"upstream", "midstream"}
    ][:6]
    dn_eqs = [
        {
            "ticker": e.ticker,
            "name": e.name,
            "role": e.role,
            **(eq_quotes.get(e.ticker) or {}),
        }
        for e in chain.equities
        if e.stage in {"downstream", "midstream"}
    ][:6]

    # Stage 1: Upstream Resource & Raw Material
    if up_futs:
        observed_up = [f for f in up_futs if f["close"] is not None]
        up_metric = (
            " · ".join(
                f"{f['name']} {f['close']}"
                + (f" ({f['change_1d_pct']:+.2f}%)" if f["change_1d_pct"] is not None else "")
                for f in observed_up[:2]
            )
            if observed_up
            else "点击关联上游品种核验实时日线"
        )
        up_title = " / ".join(f["name"] for f in up_futs[:3])
    else:
        up_title = "班轮运力排班与船燃成本"
        up_metric = "关注停航缩舱与绕行有效运力"

    # Stage 2: Midstream Margin Valve
    collected_margins = {
        m["id"]: m for m in margins if m.get("id") and m.get("status") == "collected" and m.get("values")
    }
    preferred_margin = None
    for mid_id in chain.midstream_margins:
        observed = collected_margins.get(mid_id) or futures_margins.compute_margin(
            futures_margins.SPECS_BY_ID[mid_id], histories
        )
        if observed.get("status") == "collected":
            preferred_margin = observed
            break

    if preferred_margin or collected_margins:
        m0 = preferred_margin or next(iter(collected_margins.values()))
        mv = m0["values"]
        pct = mv.get("pct_5y") if mv.get("pct_5y") is not None else mv.get("pct_1y")
        pct_str = f" · {mv['span_label']} {pct}% 分位" if pct is not None else ""
        mid_title = m0["name"]
        mid_metric = f"{mv['current']} {m0['unit']}{pct_str}"
        rank = pct if pct is not None else 50
        mid_badge = "盘面分位偏高" if rank >= 70 else "盘面分位偏低" if rank <= 30 else "中枢均衡"
        mid_detail = (
            f"公式 {m0['formula']}（同日 {m0['data_as_of']} 对齐复算）：{mv.get('hint', '')}。{m0['notice']}"
        )
    elif code == "EC":
        mid_title = "即期订舱报价 ↔ 交割结算锚"
        mid_metric = "三期 SCFIS 算术均价现金交割"
        mid_badge = "指数交割"
        mid_detail = (
            "集运欧线不设实物仓单；盘面价格反映市场对交割月最后三期上海航交所 SCFIS 欧线结算运价指数的预期。"
        )
    else:
        spec_names = [
            futures_margins.SPECS_BY_ID[mid].name
            for mid in chain.midstream_margins
            if mid in futures_margins.SPECS_BY_ID
        ]
        mid_title = spec_names[0] if spec_names else "中游加工传导阀门"
        mid_metric = "待同链关联品种同日行情齐备后自动复算"
        mid_badge = "待核验"
        mid_detail = "跨品种盘面价差要求各腿均为同一交易日已核验收盘价，缺腿或跨日时不作估算。"

    # Stage 3: Current Product Spot-Futures & Inventory Pool
    b_obs = card.get("basis") or {}
    i_obs = card.get("inventory") or {}
    cur_parts = []
    if b_obs.get("status") == "collected" and b_obs.get("values"):
        bv = b_obs["values"]
        cur_parts.append(f"基差 {bv['basis']:+.2f} {bv.get('quote_unit', '')}")
    if i_obs.get("status") == "collected" and i_obs.get("values"):
        iv = i_obs["values"]
        cur_parts.append(f"仓单 {iv['quantity']} {iv.get('unit', '')}（{iv['change']:+d}）")
    if not cur_parts and (card.get("benchmark") or {}).get("status") == "collected":
        bm = card["benchmark"]["values"]
        if bm.get("rows"):
            r0 = bm["rows"][0]
            cur_parts.append(f"{r0['label']} {r0['value']} {r0.get('unit', '')}")
    cur_metric = " · ".join(cur_parts) if cur_parts else "部分期现或仓单待披露"
    cur_badge = meta.role if meta else "核心标的"
    cur_detail = f"当前查看品种：{card.get('name', code)}（{code}）。" + (
        f"季节性规律：{meta.seasonal_anchor}。" if meta else ""
    )

    # Stage 4: Downstream Terminal & Mapped A-Share Leaders + Lead-Lag Check
    lead_lag = {
        "status": "awaiting_equity_cache",
        "label": f"产业图谱联动：{chain.industry_category}",
        "detail": "点击下方映射 A 股或「打开产业关系图谱」，可对照上市公司股价与大宗商品期现方向。",
    }
    own_bars = histories.get(code) or ((card.get("market") or {}).get("values") or {}).get("bars") or []
    fut_chg = (
        round((own_bars[-1]["close"] / own_bars[-2]["close"] - 1.0) * 100.0, 2)
        if len(own_bars) >= 2 and own_bars[-2].get("close")
        else None
    )
    quoted_eqs = [
        v["change_pct"] for v in eq_quotes.values() if isinstance(v.get("change_pct"), (int, float))
    ]
    if fut_chg is not None and quoted_eqs:
        eq_avg = round(sum(quoted_eqs) / len(quoted_eqs), 2)
        diff = round(fut_chg - eq_avg, 2)
        if diff >= 1.5:
            lead_lag = {
                "status": "futures_leading",
                "label": f"期强股弱（期 {fut_chg:+.2f}% vs 链内A股均值 {eq_avg:+.2f}%）",
                "detail": "商品期货盘面涨幅领先已缓存的链内A股均值，留意现货提价能否向权益盈利预期传导。",
            }
        elif diff <= -1.5:
            lead_lag = {
                "status": "equity_leading",
                "label": f"股强期弱（链内A股均值 {eq_avg:+.2f}% vs 期 {fut_chg:+.2f}%）",
                "detail": "A股板块表现强于当前期货盘面，权益端可能提前交易远期排产/政策预期，需核查现货库存是否配合。",
            }
        else:
            lead_lag = {
                "status": "aligned",
                "label": f"期股同频（期 {fut_chg:+.2f}% · 链内A股 {eq_avg:+.2f}%）",
                "detail": "期货与已缓存的链内代表A股日内方向大体一致。",
            }

    dn_title = " / ".join(e["name"] for e in dn_eqs[:2]) or chain.industry_category
    dn_metric = (
        " · ".join(
            f"{e['name']}"
            + (
                f" {e['change_pct']:+.2f}%"
                if isinstance(e.get("change_pct"), (int, float))
                else f" ({e['ticker']})"
            )
            for e in dn_eqs[:2]
        )
        or f"关联 {chain.industry_category} 图谱"
    )

    stages = [
        {
            "step": 1,
            "stage": "上游资源与原料锚",
            "title": up_title,
            "metric": up_metric,
            "badge": "成本输入",
            "detail": f"【上游传导】{chain.transmission_note}",
            "futures": up_futs,
            "equities": up_eqs,
        },
        {
            "step": 2,
            "stage": "中游盘面利润阀门",
            "title": mid_title,
            "metric": mid_metric,
            "badge": mid_badge,
            "detail": f"【中游利润锚】{mid_detail}",
            "futures": [],
            "equities": [],
        },
        {
            "step": 3,
            "stage": "本品种期现与库存池",
            "title": f"{card.get('name', code)} · {code}",
            "metric": cur_metric,
            "badge": cur_badge,
            "detail": cur_detail,
            "futures": [_sibling_pill(code, code, histories)],
            "equities": [],
        },
        {
            "step": 4,
            "stage": "下游终端与映射A股",
            "title": dn_title,
            "metric": dn_metric,
            "badge": chain.industry_category,
            "detail": f"【期股交叉背景】映射 Prism 产业图谱「{chain.industry_category}」链（背景关系供交叉核查，不构成商业供货认证）。",
            "futures": [f for f in dn_futs if f["symbol"] != code][:3],
            "equities": dn_eqs,
        },
    ]

    return {
        "chain_id": chain.id,
        "chain_name": chain.name,
        "industry_category": chain.industry_category,
        "transmission_note": chain.transmission_note,
        "lead_lag": lead_lag,
        "stages": stages,
    }
