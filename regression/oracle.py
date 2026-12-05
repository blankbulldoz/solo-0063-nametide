"""独立权威答复预言机（reference oracle）。

本模块刻意不导入 ``nametide.zone.index`` 或 ``nametide.authority`` 下的任何
实现，名称树的构建与答复规则从下列公开规则重新手写，作为被测探测的独立参照：

- RFC 1034 §4.3.2 名称匹配：先看委派切点，再找最长存在的封闭祖先；
- RFC 1034 §4.3.2 / RFC 4592 §2.2：通配只在「查询名本身不存在、且其最近封闭
  祖先之下存在通配节点 ``*.祖先``」时合成，且只合成一层标签；
- RFC 4592 §2.2.1：通配节点存在但缺少所问类型时是 NODATA，不是 NXDOMAIN；
- RFC 4592 §3.1：空非终端本身就是存在的节点，会阻挡祖先通配；
- RFC 2308 §2.1/§2.2：名称存在但类型缺失为 NODATA；名称不存在且无可合成
  记录为 NXDOMAIN；
- 项目域规则：父区中从区顶点起遇到的第一个（最浅的）NS 切点遮蔽同映像内
  更深的同名数据；引荐只附带指向切点之内受托名的 A/AAAA 地址线索。

预言机的输入是规范化后的名称（小写绝对名）与 ``ZoneImage``，输出字段刻意
对齐被测探测的响应形状，便于逐字段比对。
"""

from dataclasses import dataclass


def _labels(name):
    # 规范化后的绝对名形如 "a.b.example."；去掉末尾根标签后按标签边界切分。
    return name[:-1].split(".") if name != "." else []


def _join(labels):
    return ".".join(labels) + "."


def _is_ancestor_or_equal(node, apex):
    return node == apex or node.endswith("." + apex)


def _ancestors(name, apex):
    """从查询名自身向上走到区顶点，按由深到浅返回。"""
    labels = _labels(name)
    apex_labels = _labels(apex)
    depth = len(labels) - len(apex_labels)
    for step in range(0, depth + 1):
        yield _join(labels[step:])


@dataclass(frozen=True)
class ReferenceTree:
    """预言机自己的名称树，结构与生产索引无任何共享。"""

    apex: str
    rrsets: dict          # owner -> {kind: RRSet}
    existing: frozenset   # 所有「有节点」的名称，含空非终端和通配节点
    cuts: frozenset       # 非顶点且拥有 NS 记录的所有者

    @classmethod
    def build(cls, image):
        rrsets = {}
        existing = {image.apex}
        for rrset in image.records:
            rrsets.setdefault(rrset.owner, {})[rrset.kind] = rrset
            # 每条记录的所有者及其全部祖先都成为存在的名称；
            # 通配所有者的星号标签只作为字面上的节点名，不在这里展开。
            existing.update(_ancestors(rrset.owner, image.apex))
        cuts = frozenset(
            owner for owner, kinds in rrsets.items()
            if owner != image.apex and "NS" in kinds
        )
        return cls(image.apex, rrsets, frozenset(existing), cuts)

    def first_cut(self, name):
        """从区顶点向查询名方向遇到的第一个切点（最浅者遮蔽更深者）。"""
        shallow_to_deep = list(reversed(list(_ancestors(name, self.apex))))
        for node in shallow_to_deep:
            if node in self.cuts:
                return node
        return None

    def closest_encloser(self, name):
        """查询名自身或其祖先中最近的存在节点（RFC 1034 §4.3.2 步骤 3）。"""
        for node in _ancestors(name, self.apex):
            if node in self.existing:
                return node
        raise AssertionError("区顶点恒存在，封闭祖先不可能找不到")


def _referral(tree, cut):
    ns = tree.rrsets[cut]["NS"]
    glue = []
    for target in ns.values:
        # 地址线索只收指向切点自身之内的受托端点；域外 NS 不给 glue。
        if _is_ancestor_or_equal(target, cut):
            for kind in ("A", "AAAA"):
                rrset = tree.rrsets.get(target, {}).get(kind)
                if rrset is not None:
                    glue.append(rrset.json())
    return {"cut": cut, "ns": ns.json(), "glue": glue}


def reference_answer(image, name, kind):
    """按独立名称树规则计算一次权威查询的预期响应（形状对齐被测探测）。"""
    tree = ReferenceTree.build(image)
    base = {
        "zone": image.apex,
        "revision": image.identity,
        "serial": image.serial,
        "question": {"name": name, "kind": kind},
    }

    # 规则 0：不属于本区的问题不由本权威回答。
    if not _is_ancestor_or_equal(name, tree.apex):
        return {**base, "status": "outside", "reason": "outside_zone"}

    # 规则 1（RFC 1034 §4.3.2 步骤 1/2）：先过切点，最浅切点遮蔽更深数据。
    cut = tree.first_cut(name)
    if cut is not None:
        return {**base, "status": "referral", "reason": "zone_cut",
                "referral": _referral(tree, cut)}

    # 规则 2：找最近封闭祖先，判断查询名是确切名还是需要通配合成。
    closest = tree.closest_encloser(name)
    if closest == name:
        source = name                      # 确切名存在（含空非终端）
    else:
        source = "*." + closest            # 候选通配源，可能根本不存在
    source_exists = source in tree.existing
    details = {**base, "closest": closest,
               "source": source if source_exists else None}

    kinds = tree.rrsets.get(source, {})
    record = kinds.get(kind) or kinds.get("CNAME")
    if record is not None:
        is_alias = record.kind == "CNAME" and kind != "CNAME"
        return {**details,
                "status": "alias" if is_alias else "answer",
                "reason": "exact" if source == name else "wildcard",
                # 合成记录的所有者改写为查询名，其余字段沿用通配 RRset。
                "record": {**record.json(), "owner": name}}

    # 规则 3（RFC 2308 / RFC 4592 §2.2.1）：否定答复的种类。
    if source_exists:
        # 名称存在：确切空非终端缺类型，或通配节点缺所问类型，都是 NODATA。
        reason = "empty_nonterminal" if source not in tree.rrsets else "missing_type"
        return {**details, "status": "nodata", "reason": reason,
                "negative_ttl": min(image.soa_ttl, image.negative_minimum)}

    # 名称不存在，且最近封闭祖先之下没有可合成的通配源：NXDOMAIN。
    return {**details, "status": "nxdomain", "reason": "no_synthesis_source",
            "negative_ttl": min(image.soa_ttl, image.negative_minimum)}
