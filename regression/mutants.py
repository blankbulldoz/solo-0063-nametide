"""三类典型错误实现（变异体），用于证明回归套件确实能抓出对应缺陷。

每个变异体都与被测 ``lookup(image, index, question)`` 同签名，可被运行器
透明替换。三者分别只破坏一条名称树规则，互不牵连：

- ``lookup_wrong_wildcard``：错用上层通配——找最近封闭祖先时跳过空非终端；
- ``lookup_wrong_delegation``：错选更深委派——取路径上最深而非最浅切点；
- ``lookup_missing_type_as_name``：把缺类型当缺名称——否定答复一律 NXDOMAIN。

预期：每个变异体都必须被带有对应 BUG-* 标签的用例抓出，而正确实现全绿。
"""

from nametide.authority.referral import referral
from nametide.zone.names import ancestors, inside


def _common(image, question):
    return {"zone": image.apex, "revision": image.identity, "serial": image.serial,
            "question": question.json()}


def lookup_wrong_wildcard(image, index, question):
    """缺陷 W：最近封闭祖先只在「真有 RRset 的节点」里找，跳过空非终端。

    于是 dock.（仅由 mark.dock. 产生、自身无记录）不再阻挡顶点通配，
    Q02/Q03/Q04/Q19/Q20 等会错误地拿到 *.nametree.test. 的合成回答。
    """
    name, kind = question.name, question.kind
    result = _common(image, question)
    if not inside(name, image.apex):
        return {**result, "status": "outside", "reason": "outside_zone"}
    cut = index.delegation(name)
    if cut:
        return {**result, "status": "referral", "reason": "zone_cut",
                "referral": referral(index, cut)}

    # 错误点：只在 records 表里找祖先，空非终端（仅存在于 index.existing）被忽略。
    closest = next(parent for parent in ancestors(name, image.apex)
                   if parent in index.records)
    source = name if closest == name else "*." + closest
    details = {**result, "closest": closest,
               "source": source if source in index.existing else None}
    rrsets = index.records.get(source, {})
    record = rrsets.get(kind) or rrsets.get("CNAME")
    if record:
        status = "alias" if record.kind == "CNAME" and kind != "CNAME" else "answer"
        return {**details, "status": status,
                "reason": "exact" if source == name else "wildcard",
                "record": {**record.json(), "owner": name}}
    status = "nodata" if source in index.existing else "nxdomain"
    if status == "nxdomain":
        reason = "no_synthesis_source"
    elif source not in index.records:
        reason = "empty_nonterminal"
    else:
        reason = "missing_type"
    return {**details, "status": status, "reason": reason,
            "negative_ttl": min(image.soa_ttl, image.negative_minimum)}


def lookup_wrong_delegation(image, index, question):
    """缺陷 C：选择路径上最深的切点，而不是从顶点遇到的第一个切点。

    于是同时经过 relay. 与 names.relay. 的问法会错误引荐到 names.relay.，
    切点本身和其下被遮蔽数据的边界全部错位。
    """
    name, kind = question.name, question.kind
    result = _common(image, question)
    if not inside(name, image.apex):
        return {**result, "status": "outside", "reason": "outside_zone"}

    # 错误点：沿查询名自身向下（深→浅）取第一个命中的切点，即最深切点。
    cut = next((parent for parent in ancestors(name, image.apex)
                if parent in index.cuts), None)
    if cut:
        return {**result, "status": "referral", "reason": "zone_cut",
                "referral": referral(index, cut)}

    closest = index.encloser(name)
    source = name if closest == name else "*." + closest
    details = {**result, "closest": closest,
               "source": source if source in index.existing else None}
    rrsets = index.records.get(source, {})
    record = rrsets.get(kind) or rrsets.get("CNAME")
    if record:
        status = "alias" if record.kind == "CNAME" and kind != "CNAME" else "answer"
        return {**details, "status": status,
                "reason": "exact" if source == name else "wildcard",
                "record": {**record.json(), "owner": name}}
    status = "nodata" if source in index.existing else "nxdomain"
    reason = ("no_synthesis_source" if status == "nxdomain"
              else "empty_nonterminal" if source not in index.records
              else "missing_type")
    return {**details, "status": status, "reason": reason,
            "negative_ttl": min(image.soa_ttl, image.negative_minimum)}


def lookup_missing_type_as_name(image, index, question):
    """缺陷 N：名称存在却没有所问类型时，也按名称不存在处理（NXDOMAIN）。

    于是 empty_nonterminal 与 missing_type 两类 NODATA 全部被误报成
    NXDOMAIN，否定答复种类无法区分。
    """
    name, kind = question.name, question.kind
    result = _common(image, question)
    if not inside(name, image.apex):
        return {**result, "status": "outside", "reason": "outside_zone"}
    cut = index.delegation(name)
    if cut:
        return {**result, "status": "referral", "reason": "zone_cut",
                "referral": referral(index, cut)}
    closest = index.encloser(name)
    source = name if closest == name else "*." + closest
    details = {**result, "closest": closest,
               "source": source if source in index.existing else None}
    rrsets = index.records.get(source, {})
    record = rrsets.get(kind) or rrsets.get("CNAME")
    if record:
        status = "alias" if record.kind == "CNAME" and kind != "CNAME" else "answer"
        return {**details, "status": status,
                "reason": "exact" if source == name else "wildcard",
                "record": {**record.json(), "owner": name}}

    # 错误点：无论来源名称是否存在，否定答复一律 NXDOMAIN（吞掉 NODATA）。
    return {**details, "status": "nxdomain",
            "reason": "no_synthesis_source",
            "negative_ttl": min(image.soa_ttl, image.negative_minimum)}


MUTANTS = [
    ("BUG-W", "错用上层通配（忽略空非终端）", "BUG-W", lookup_wrong_wildcard),
    ("BUG-C", "错选更深委派（取最深切点）", "BUG-C", lookup_wrong_delegation),
    ("BUG-N", "把缺类型当缺名称（NODATA 误报 NXDOMAIN）", "BUG-N",
     lookup_missing_type_as_name),
]
