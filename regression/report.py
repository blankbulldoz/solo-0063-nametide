"""失败复验用的可读打印工具：名称树、查询与响应对照。"""

import json

from .oracle import ReferenceTree


def render_tree(image):
    """把区映像画成带节点事实的名称树，供人工按规则逐步复验。"""
    tree = ReferenceTree.build(image)
    lines = [f"区顶点 {image.apex}（SOA TTL {image.soa_ttl}，"
             f"否定 TTL min({image.soa_ttl},{image.negative_minimum})="
             f"{min(image.soa_ttl, image.negative_minimum)}）"]

    # 按标签深度与名称排序，让同一父节点的子节点聚在一起。
    def depth(owner):
        return owner[:-1].count(".")

    nodes = sorted(tree.existing, key=lambda n: (depth(n), n))
    for node in nodes:
        if node == image.apex:
            continue
        kinds = tree.rrsets.get(node, {})
        if kinds:
            facts = ", ".join(
                f"{kind}={list(rrset.values)}" for kind, rrset in sorted(kinds.items()))
        else:
            facts = "空非终端（名称存在，无 RRset）"
        cut_mark = "  [委派切点]" if node in tree.cuts else ""
        lines.append(f"  {'  ' * (depth(node) - 1)}└─ {node}: {facts}{cut_mark}")
    return "\n".join(lines)


def render_answer(label, answer):
    compact = {key: answer[key] for key in _COMPARE_KEYS if key in answer}
    return f"  {label}: {json.dumps(compact, ensure_ascii=False, sort_keys=True)}"


# 参与比对的语义字段；zone/revision/serial/question 属于输入回显，单独保证一致。
_COMPARE_KEYS = (
    "status", "reason", "closest", "source", "record", "referral", "negative_ttl",
)


def compare_answers(expected, observed):
    """返回逐字段差异列表；空列表表示语义等价。"""
    diffs = []
    for key in _COMPARE_KEYS:
        if expected.get(key) != observed.get(key):
            diffs.append((key, expected.get(key), observed.get(key)))
    return diffs


def render_diff(diffs):
    return "\n".join(f"    字段 {key}: 预期 {exp!r}，实测 {got!r}"
                     for key, exp, got in diffs)


def render_query(name, kind):
    return f"查询 {name} {kind}"
