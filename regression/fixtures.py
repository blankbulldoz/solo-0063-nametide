"""人工编写、可审阅的权威回归夹具。

所有预期都在本文件里以「名称树事实 + 规则注释」的形式写明，回归运行时再由
``oracle.py`` 的独立规则引擎逐条重算；本文件不包含任何从被测探测采集来的
输出。区数据使用保留域 ``nametree.test.`` 与 RFC 5737/3849 文档地址。

夹具分两类，对应任务要求的两类区变体：

1. 等价变体（EQUIVALENCE）：同一最终区映像，只改记录顺序、名称大小写和
   查询写法，所有答复必须逐字段等价；
2. 语义变体（SEMANTIC）：看似只在深层名称加一条记录、移动一条 NS 或改
   一处类型，部分问法却在 wildcard / NODATA / NXDOMAIN / referral 之间翻转。
"""

APEX = "nametree.test."
SOA_TTL = 180
NEG_MIN = 90


def _mix(name):
    return "".join(ch.upper() if i % 2 == 0 else ch for i, ch in enumerate(name))

# 基础区。记录顺序是刻意手写的（未按所有者排序），供等价变体直接打乱。
# 每条记录旁注说明它在名称树里制造的节点事实。
BASE_RECORDS = [
    # 区顶点 NS（read_image 强制要求），ns 同时是带地址的普通节点。
    ("nametree.test.", "NS", 240, ["ns.nametree.test."]),
    ("ns.nametree.test.", "A", 240, ["192.0.2.53"]),
    # 区顶点通配：只定义 A，用于制造「通配节点缺类型」的 NODATA。
    ("*.nametree.test.", "A", 60, ["192.0.2.10"]),
    # 只含 TXT 的现存终端：问 A 时是 missing_type，而非缺名称。
    ("branch.nametree.test.", "TXT", 30, ["ownership marker"]),
    # 深层记录制造两个空非终端：dock. 与 deep.branch.（均无自身 RRset）。
    ("mark.dock.nametree.test.", "TXT", 30, ["literal descendant"]),
    ("leaf.deep.branch.nametree.test.", "A", 40, ["192.0.2.71"]),
    # 别名所有者：问 A 走 alias，问 CNAME 仍是确切 answer。
    ("alias.nametree.test.", "CNAME", 120, ["host.relay.nametree.test."]),
    # 普通确切名与只含 TXT 的另一终端。
    ("exact.nametree.test.", "A", 55, ["192.0.2.80"]),
    ("maybe.nametree.test.", "TXT", 25, ["maybe text"]),
    # 第一个委派切点 relay.：含一个域内 NS（有 glue）和一个域外 NS（无 glue）。
    ("relay.nametree.test.", "NS", 150,
     ["ns-a.relay.nametree.test.", "ns.partner.test."]),
    ("ns-a.relay.nametree.test.", "A", 120, ["198.51.100.53"]),
    # 更深的第二切点 names.relay.：在父区视图里被更浅的 relay. 切点遮蔽。
    ("names.relay.nametree.test.", "NS", 60, ["shadow.relay.nametree.test."]),
    # 切点之下的普通数据：权威探测必须以引荐遮蔽，绝不能直接回答。
    ("host.relay.nametree.test.", "A", 60, ["192.0.2.166"]),
    # 第二个独立委派 vault.，glue 名位于切点之内。
    ("vault.nametree.test.", "NS", 70, ["dns.vault.nametree.test."]),
    ("dns.vault.nametree.test.", "A", 50, ["203.0.113.53"]),
    ("cash.vault.nametree.test.", "TXT", 40, ["below cut"]),
]


def image_dict(records, *, apex=APEX, serial=1):
    return {"apex": apex, "serial": serial, "soa_ttl": SOA_TTL,
            "negative_minimum": NEG_MIN,
            "records": [{"owner": owner, "kind": kind, "ttl": ttl, "values": values}
                        for owner, kind, ttl, values in records]}


BASE_IMAGE = image_dict(BASE_RECORDS)

# ---------------------------------------------------------------------------
# 基础查询矩阵：标签标注每条用例负责的规则与能抓出的缺陷类别。
#   WILD  通配合成/来源判定   ENT   空非终端阻挡祖先通配
#   NEG   缺类型 vs 缺名称    CUT   最浅切点遮蔽更深委派/数据
#   EXACT 确切名回答          ALIAS CNAME 语义   GLUE 引荐地址线索   OUT 区外
#   BUG-W 能抓「错用上层通配」 BUG-C 能抓「错选更深委派」 BUG-N 能抓「缺类型当缺名称」
# 预期响应不在这里写死，由 oracle 按独立规则重算；note 是给人复核的规则依据。
# ---------------------------------------------------------------------------
BASE_QUERIES = [
    ("Q01", "random.nametree.test.", "A", {"WILD", "SYN"},
     "无名随机名：最近封闭祖先是区顶点，*.nametree.test. 合成 A，所有者改写为查询名"),
    ("Q02", "dock.nametree.test.", "A", {"ENT", "NEG", "BUG-W", "BUG-N"},
     "dock. 是 mark.dock 制造的空非终端：名称存在但无 RRset，NODATA/empty_nonterminal，顶点通配被挡"),
    ("Q03", "child.dock.nametree.test.", "A", {"ENT", "BUG-W"},
     "dock. 存在且其下无 *.dock. 通配源：NXDOMAIN，绝不能回退到顶点 *.nametree.test."),
    ("Q04", "a.b.dock.nametree.test.", "A", {"ENT", "BUG-W"},
     "更深的名字仍被空非终端 dock. 挡住，无通配源：NXDOMAIN"),
    ("Q05", "branch.nametree.test.", "A", {"NEG", "BUG-N"},
     "branch. 有 TXT 而无 A：名称存在、类型缺失，NODATA/missing_type"),
    ("Q06", "branch.nametree.test.", "TXT", {"EXACT"},
     "现存终端问自身类型：确切 answer"),
    ("Q07", "maybe.nametree.test.", "A", {"NEG", "BUG-N"},
     "maybe. 只有 TXT：问 A 仍是 NODATA/missing_type，不是 NXDOMAIN"),
    ("Q08", "x.branch.nametree.test.", "A", {"NEG", "BUG-N"},
     "branch. 存在但没有 *.branch. 通配：NXDOMAIN；通配不得跨过现存节点"),
    ("Q09", "random.nametree.test.", "TXT", {"WILD", "NEG", "BUG-N"},
     "通配节点 *.nametree.test. 只有 A：名称可合成但缺 TXT 类型，NODATA/missing_type"),
    ("Q10", "exact.nametree.test.", "A", {"EXACT"},
     "确切 A 记录优先于通配：answer/exact"),
    ("Q11", "alias.nametree.test.", "A", {"ALIAS"},
     "确切 CNAME、问其他类型：alias，原因 exact，不带通配改写"),
    ("Q12", "alias.nametree.test.", "CNAME", {"ALIAS"},
     "直接问 CNAME 类型：answer/exact 返回 CNAME 自身"),
    ("Q13", "host.relay.nametree.test.", "A", {"CUT", "BUG-C", "GLUE"},
     "relay. 是切点：即使父区映像里有同名 A，也必须给引荐而不是回答"),
    ("Q14", "deep.names.relay.nametree.test.", "A", {"CUT", "BUG-C"},
     "路径上有 relay. 与 names.relay. 两个切点：最浅的 relay. 遮蔽更深切点"),
    ("Q14b", "z.names.relay.nametree.test.", "AAAA", {"CUT", "BUG-C"},
     "第二条双切点路径（不同标签与类型）：仍须引荐到最浅的 relay."),
    ("Q15", "relay.nametree.test.", "NS", {"CUT", "BUG-C"},
     "直接问切点本身仍是引荐，切点 NS 不属于可回答数据"),
    ("Q16", "cash.vault.nametree.test.", "TXT", {"CUT", "BUG-C"},
     "vault. 切点之下的数据被引荐遮蔽"),
    ("Q17", "host.relay.nametree.test.", "AAAA", {"CUT", "GLUE"},
     "引荐只附域内 ns-a.relay. 的 A；域外 ns.partner.test. 不给任何 glue"),
    ("Q18", "nametree.test.", "NS", {"EXACT"},
     "区顶点问顶点 NS：确切 answer"),
    ("Q19", "deep.branch.nametree.test.", "A", {"ENT", "BUG-W", "BUG-N"},
     "deep.branch. 是 leaf.deep.branch 制造的空非终端：NODATA/empty_nonterminal"),
    ("Q20", "z.deep.branch.nametree.test.", "A", {"ENT", "BUG-W"},
     "空非终端之下且无通配源：NXDOMAIN"),
    ("Q21", "leaf.deep.branch.nametree.test.", "A", {"EXACT"},
     "深层确切记录正常回答"),
    ("Q22", "host.cash.nametree.test.", "A", {"WILD"},
     "cash. 不是节点：最近封闭祖先回到顶点，通配可跨多层标签合成（与 Q03 对照）"),
    ("Q23", "other.example.", "A", {"OUT"},
     "区外名称：outside/outside_zone，不混入本区否定答复"),
    ("Q24", "quiet.nametree.test.", "AAAA", {"WILD", "NEG", "BUG-N"},
     "通配只有 A：问 AAAA 是 NODATA/missing_type（RFC 4592 §2.2.1）"),
]

# ---------------------------------------------------------------------------
# 等价变体：规范化之后必须与 BASE_IMAGE 指向同一区映像（同一指纹）。
# ---------------------------------------------------------------------------
def _uppercase_names(records):
    # 只改名称字段（所有者、NS/CNAME 目标）；TXT 是不透明字符串，规范化不
    # 改变其大小写，改动它会得到另一个映像，不属于等价变体。
    out = []
    for owner, kind, ttl, values in records:
        if kind in ("NS", "CNAME"):
            values = [v.upper() for v in values]
        out.append((owner.upper(), kind, ttl, values))
    return out


def _mix_names(records):
    out = []
    for owner, kind, ttl, values in records:
        if kind in ("NS", "CNAME"):
            values = [_mix(v) for v in values]
        out.append((_mix(owner), kind, ttl, values))
    return out


EQUIV_VARIANTS = [
    ("E1-records-reversed", "记录整体逆序",
     lambda records: list(reversed(records)), lambda apex: apex),
    ("E2-uppercase-owners", "区顶点、所有者与域名 rdata 改大写（TXT 原文保留）",
     _uppercase_names, lambda apex: apex.upper()),
    ("E3-mixed-case", "名称字段大小写混合书写（TXT 原文保留）",
     _mix_names, _mix),
]

# 查询写法变体：同一逻辑问题的不同输入拼写，答复必须等价。
QUESTION_SPELLINGS = [
    ("lower-absolute", "random.nametree.test.", "A"),
    ("upper-absolute", "RANDOM.NAMETREE.TEST.", "A"),
    ("mixed-no-dot", "RanDom.NameTree.Test", "a"),
    ("ent-upper", "DOCK.NAMETREE.TEST.", "A"),
    ("ent-no-dot", "dock.nametree.test", "A"),
    ("cut-mixed", "Deep.Names.Relay.NameTree.test.", "A"),
    ("outside-upper", "OTHER.EXAMPLE.", "A"),
]

# ---------------------------------------------------------------------------
# 语义变体：每个变体只做一处可读的小改动，flips 手写声明预期的状态翻转及
# 规则依据；controls 声明必须保持不变的问法。完整响应仍由 oracle 重算。
# ---------------------------------------------------------------------------
SEMANTIC_VARIANTS = [
    {
        "id": "S1-add-deep-record",
        "title": "只在深层名称加一条 TXT 记录",
        "change": "新增 only.dock.well.nametree.test. TXT，凭空制造 well. 空非终端",
        "add": [("only.dock.well.nametree.test.", "TXT", 35, ["deep add"])],
        "remove": [],
        "flips": {
            # well. 此前不是节点，问 A 由顶点通配合成；现在是空非终端 → NODATA。
            "well.nametree.test./A": ("answer", "nodata",
                "新记录路径使 well. 成为空非终端，挡掉顶点通配"),
            # well. 的子名此前也由通配回答；现在 well. 之下无通配源 → NXDOMAIN。
            "child.well.nametree.test./A": ("answer", "nxdomain",
                "新空非终端之下没有 *.well. 通配源，通配回答翻成 NXDOMAIN"),
            # 新记录自身：基线上该名由顶点通配（只有 A）覆盖，问 TXT 得到
            # missing_type NODATA；加记录后成为确切 TXT answer。
            "only.dock.well.nametree.test./TXT": ("nodata", "answer",
                "新增记录自身的确切 TXT 回答（基线为通配节点缺 TXT 的 NODATA）"),
        },
        "controls": [
            ("random.nametree.test.", "A", "未触及的通配合成保持不变"),
            ("dock.nametree.test.", "A", "dock. 仍为空非终端，NODATA 不变"),
            ("child.dock.nametree.test.", "A", "既有 NXDOMAIN 判定不变"),
        ],
    },
    {
        "id": "S2-move-ns-deeper",
        "title": "移动一条 NS：改写 relay. 的受托目标并新增更深切点 edge.relay.",
        "change": "relay. 的 NS 目标改写（切点保留，引荐内容变化），同时新增 "
                  "edge.relay. 的 NS，使一条路径上出现两个切点",
        "add": [("relay.nametree.test.", "NS", 150, ["ns-b.relay.nametree.test."]),
                ("ns-b.relay.nametree.test.", "A", 120, ["198.51.100.54"]),
                ("edge.relay.nametree.test.", "NS", 60, ["ns.edge.relay.nametree.test."]),
                ("ns.edge.relay.nametree.test.", "A", 60, ["198.51.100.77"])],
        "remove": [("relay.nametree.test.", "NS")],
        "flips": {
            # 引荐状态不变，但 NS 目标与 glue 随 NS 移动整体改写。
            "host.relay.nametree.test./A": ("referral", "referral",
                "仍引荐到 relay.，但 NS 目标与 glue 变成新记录"),
            "relay.nametree.test./NS": ("referral", "referral",
                "切点自身的引荐内容随 NS 记录改写，cut 名称不变"),
        },
        "controls": [
            ("random.nametree.test.", "A", "无关子树的通配合成不变"),
            ("cash.vault.nametree.test.", "TXT", "vault. 切点保持引荐"),
        ],
        # 变体映像上的额外探针（完整响应对预言机）：改动后 relay. 与
        # edge.relay. 是同一路径上的两个切点，专门防止「取最深切点」的
        # 实现蒙混过关——最浅切点必须始终是 relay.。
        "extra_checks": [
            ("deep.edge.relay.nametree.test.", "A",
             "双切点路径：最浅的 relay. 必须遮蔽更深的 edge.relay."),
            ("z.edge.relay.nametree.test.", "AAAA",
             "第二条双切点路径，引荐切点与 glue 须与预言机逐字段一致"),
        ],
    },
    {
        "id": "S3-change-one-type",
        "title": "把 branch. 的记录类型从 TXT 改成 A",
        "change": "删除 branch. TXT，新增 branch. A（名称存在性不变）",
        "add": [("branch.nametree.test.", "A", 45, ["192.0.2.77"])],
        "remove": [("branch.nametree.test.", "TXT")],
        "flips": {
            "branch.nametree.test./A": ("nodata", "answer",
                "原来缺 A 类型，改类型后成为确切 A 回答"),
            "branch.nametree.test./TXT": ("answer", "nodata",
                "原 TXT 回答消失，现存名称缺 TXT 类型 → NODATA，不是 NXDOMAIN"),
        },
        "controls": [
            ("x.branch.nametree.test.", "A", "branch. 存在性未变，其子名仍 NXDOMAIN"),
            ("random.nametree.test.", "A", "通配回答不变"),
        ],
    },
    {
        "id": "S4-change-wildcard-type",
        "title": "把顶点通配的类型从 A 改成 AAAA",
        "change": "删除 *.nametree.test. A，新增 *.nametree.test. AAAA",
        "add": [("*.nametree.test.", "AAAA", 60, ["2001:db8::10"])],
        "remove": [("*.nametree.test.", "A")],
        "flips": {
            "random.nametree.test./A": ("answer", "nodata",
                "通配节点仍存在但已无 A 类型：通配回答翻成 NODATA/missing_type"),
            "random.nametree.test./AAAA": ("nodata", "answer",
                "新通配类型 AAAA 可合成"),
        },
        "controls": [
            ("child.dock.nametree.test.", "A", "空非终端 dock. 依旧阻挡，保持 NXDOMAIN"),
            ("exact.nametree.test.", "A", "确切名不受通配改类型影响"),
        ],
    },
]
