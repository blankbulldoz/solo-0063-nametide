"""版本识别：仅凭普通权威答复在候选映像中定位现场区版本。"""
from functools import lru_cache
from itertools import combinations

from nametide.authority.lens import AuthorityLens
from nametide.authority.query import read_question
from nametide.canonical import encode
from nametide.errors import integer, object_value, require, sequence
from nametide.store.archive import get_image
from nametide.zone.names import domain, inside
from nametide.zone.records import record_type

MAX_CANDIDATES = 16
MAX_QUERIES = 24
MAX_BUDGET = 8
FIXED_EXACT_LIMIT = 12


def query_key(question):
    return f"{question.name} {question.kind}"


def visible(reply):
    """普通权威答复可见的部分：状态、记录值、引荐目标和地址。"""
    view = {"status": reply["status"]}
    record = reply.get("record")
    if record is not None:
        view["record"] = {"kind": record["kind"], "values": sorted(record["values"])}
    referral = reply.get("referral")
    if referral is not None:
        view["referral"] = {"cut": referral["cut"], "ns": sorted(referral["ns"]["values"]),
                            "glue": sorted(({"kind": glue["kind"], "values": sorted(glue["values"])}
                                            for glue in referral["glue"]), key=encode)}
    return view


def text_list(value, label):
    require(isinstance(value, list) and len(value) <= 32
            and all(isinstance(item, str) for item in value), f"{label}须为字符串列表")
    return sorted(value)


def read_signature(raw):
    raw = object_value(raw)
    status = raw.get("status")
    require(isinstance(status, str) and bool(status), "观察答复需要状态")
    view = {"status": status}
    if "record" in raw:
        record = object_value(raw["record"])
        view["record"] = {"kind": record_type(record.get("kind")),
                          "values": text_list(record.get("values"), "观察记录值")}
    if "referral" in raw:
        referral = object_value(raw["referral"])
        cut = referral.get("cut")
        require(isinstance(cut, str) and bool(cut), "观察引荐需要区名")
        glue = []
        for item in referral.get("glue", []):
            item = object_value(item)
            glue.append({"kind": record_type(item.get("kind")),
                         "values": text_list(item.get("values"), "观察地址")})
        view["referral"] = {"cut": cut, "ns": text_list(referral.get("ns"), "观察引荐目标"),
                            "glue": sorted(glue, key=encode)}
    return view


def read_observation(raw, known):
    raw = object_value(raw)
    key = query_key(read_question(raw.get("query")))
    require(key in known, f"观察的查询不在允许列表：{key}")
    return key, read_signature(raw.get("answer"))


def build_strategies(qkeys, signatures):
    def splits(members, qkey):
        groups = {}
        for member in members:
            groups.setdefault(signatures[member][qkey], []).append(member)
        return groups

    def leaf(members):
        return 0, len(members), {"candidates": sorted(members)}

    @lru_cache(maxsize=None)
    def optimal(members):
        """最坏回答路径的查询次数优先，其次最坏剩余候选数。"""
        if len(members) == 1:
            return 0, 1, {"candidates": sorted(members)}
        best = None
        for qkey in qkeys:
            groups = splits(members, qkey)
            if len(groups) < 2:
                continue
            branches, depth, remaining = [], 0, 1
            for aid in sorted(groups):
                sub_depth, sub_remaining, node = optimal(frozenset(groups[aid]))
                depth, remaining = max(depth, sub_depth + 1), max(remaining, sub_remaining)
                branches.append({"answer": aid, "node": node})
            if best is None or (depth, remaining) < (best[0], best[1]):
                best = depth, remaining, {"query": qkey, "branches": branches}
        return best if best is not None else leaf(members)

    @lru_cache(maxsize=None)
    def limited(members, budget):
        """预算内最坏剩余候选数优先，其次查询次数。"""
        if len(members) == 1:
            return 0, 1, {"candidates": sorted(members)}
        if budget == 0:
            return leaf(members)
        best = None
        for qkey in qkeys:
            groups = splits(members, qkey)
            if len(groups) < 2:
                continue
            branches, depth, remaining = [], 0, 1
            for aid in sorted(groups):
                sub_depth, sub_remaining, node = limited(frozenset(groups[aid]), budget - 1)
                depth, remaining = max(depth, sub_depth + 1), max(remaining, sub_remaining)
                branches.append({"answer": aid, "node": node})
            if best is None or (remaining, depth) < (best[1], best[0]):
                best = depth, remaining, {"query": qkey, "branches": branches}
        return best if best is not None else leaf(members)

    return optimal, limited


def confused_groups(tree):
    if "candidates" in tree:
        return [sorted(tree["candidates"])] if len(tree["candidates"]) > 1 else []
    groups = []
    for branch in tree["branches"]:
        groups.extend(confused_groups(branch["node"]))
    return groups


def fixed_analysis(identities, qkeys, signatures, budget):
    """不看答复、一次固定发出的查询集对照；允许查询过多时不精确计算。"""
    if len(qkeys) > FIXED_EXACT_LIMIT:
        return None
    target = min(budget, len(qkeys))
    best, min_queries = None, None
    for size in range(1, len(qkeys) + 1):
        for subset in combinations(qkeys, size):
            table = {}
            for identity in identities:
                table.setdefault(tuple(signatures[identity][qkey] for qkey in subset), []).append(identity)
            groups = sorted((sorted(group) for group in table.values()), key=lambda group: (-len(group), group))
            worst = len(groups[0])
            if min_queries is None and worst == 1:
                min_queries = size
            if size == target and (best is None or (worst, subset) < (best[0], best[1])):
                best = worst, subset, groups
    return {"min_queries": min_queries,
            "best": {"queries": list(best[1]), "max_remaining": best[0],
                     "groups": [group for group in best[2] if len(group) > 1]}}


def advance(identities, signatures, answers, budget, observed, limited):
    by_digest = {encode(signature): aid for aid, signature in answers.items()}
    remaining = list(identities)
    contradiction = None
    for index, (key, answer) in enumerate(observed):
        aid = by_digest.get(encode(answer))
        before = remaining
        remaining = [identity for identity in remaining
                     if aid is not None and signatures[identity][key] == aid]
        if not remaining:
            contradiction = {"index": index, "query": key, "before": before}
            break
    follow_up = None
    if contradiction is None and len(remaining) > 1 and len(observed) < budget:
        _, _, tree = limited(frozenset(remaining), budget - len(observed))
        follow_up = tree.get("query")
    done = contradiction is not None or len(remaining) <= 1 or follow_up is None
    return {"used": len(observed), "remaining": remaining, "next": follow_up, "done": done,
            "contradiction": contradiction,
            "observed": [{"query": key, "answer": answer} for key, answer in observed]}


def identify(db, bench, raw):
    raw = object_value(raw)
    apex = domain(raw.get("apex"))
    identities = []
    for value in sequence(raw.get("candidates"), MAX_CANDIDATES, "候选映像"):
        require(isinstance(value, str) and len(value) == 64, "候选映像需要版本指纹")
        require(value not in identities, "候选映像重复")
        identities.append(value)
    require(len(identities) >= 2, "候选映像至少选择两个")
    images = {}
    for identity in identities:
        image = get_image(db, bench, identity)
        require(image.apex == apex, f"候选映像须属于起始区 {apex}")
        images[identity] = image
    questions, seen = [], set()
    for value in sequence(raw.get("queries"), MAX_QUERIES, "允许查询"):
        question = read_question(value)
        require(inside(question.name, apex), f"允许查询须在起始区内：{question.name}")
        key = query_key(question)
        if key not in seen:
            seen.add(key)
            questions.append(question)
    budget = integer(raw.get("budget"), MAX_BUDGET, "查询上限")
    require(budget >= 1, "查询上限至少为 1")
    answers, signatures, registry = {}, {}, {}
    for identity in identities:
        lens = AuthorityLens({apex: images[identity]})
        row = {}
        for question in questions:
            signature = visible(lens.ask(apex, question))
            digest = encode(signature)
            if digest not in registry:
                registry[digest] = f"r{len(registry) + 1}"
                answers[registry[digest]] = signature
            row[query_key(question)] = registry[digest]
        signatures[identity] = row
    qkeys = [query_key(question) for question in questions]
    optimal, limited = build_strategies(qkeys, signatures)
    members = frozenset(identities)
    o_depth, o_remaining, o_tree = optimal(members)
    p_depth, p_remaining, p_tree = limited(members, budget)
    observations = raw.get("observations", [])
    require(isinstance(observations, list) and len(observations) <= budget,
            "已观察结果数量须在查询上限内")
    observed = [read_observation(item, seen) for item in observations]
    return {
        "apex": apex, "budget": budget,
        "candidates": [{"identity": identity, "serial": images[identity].serial}
                       for identity in identities],
        "queries": [question.json() for question in questions],
        "answers": answers, "signatures": signatures,
        "optimal": {"depth": o_depth, "max_remaining": o_remaining, "tree": o_tree},
        "plan": {"depth": p_depth, "max_remaining": p_remaining, "within_budget": p_remaining == 1,
                 "tree": p_tree, "groups": confused_groups(p_tree)},
        "fixed": fixed_analysis(identities, qkeys, signatures, budget),
        "progress": advance(identities, signatures, answers, budget, observed, limited),
    }
