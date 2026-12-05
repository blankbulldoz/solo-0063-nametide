"""按后缀核对：只替换父区映像，找出普通权威答复的实际差异及其代表范围。"""
from nametide.authority.lens import AuthorityLens
from nametide.authority.query import Question
from nametide.canonical import fingerprint
from nametide.errors import require
from nametide.store.archive import get_image
from nametide.store.view import at_station
from nametide.zone.index import ZoneIndex
from nametide.zone.names import domain, inside
from nametide.zone.records import record_type
from .inspect import location

MAX_NAMES = 4096
MAX_MASKED = 200
MAX_DEPTH = 8
# 固定标签：出现在每个所有者之下（从未登记的名称），以及更深若干层，用来找出
# 新增的空非终端截断通配时受影响的名称。
DERIVED_LABELS = ("probe", "alpha", "zeta", "9")
DEEP_LABELS = ("probe", "alpha")

# 观察者看得到的权威答案。合成来源等证据字段不计入差异。
DNS_KEYS = ("status", "record", "negative_ttl", "referral")
# source、reason 与 closest 不是可见记录，但指明通配/空非终端及其代表范围，用于分组。
SHAPE_KEYS = DNS_KEYS + ("source", "reason", "closest")


def dns_view(hop):
    return {key: hop[key] for key in DNS_KEYS if key in hop}


def hop_shape(hop):
    view = {key: hop[key] for key in SHAPE_KEYS if key in hop}
    if "record" in view:
        view = {**view, "record": {key: value for key, value in view["record"].items() if key != "owner"}}
    if "referral" in view:
        referral = view["referral"]
        view = {**view, "referral": {
            "cut": referral["cut"],
            "ns": {key: value for key, value in referral["ns"].items() if key != "owner"},
            "glue": [{key: value for key, value in record.items() if key != "owner"}
                     for record in referral["glue"]]}}
    return view


def answer_class(before, after):
    if before["status"] == "referral" and after["status"] != "referral":
        return "delegation_removed"
    if after["status"] == "referral" and before["status"] != "referral":
        return "delegation_added"
    if before["status"] == "referral" and after["status"] == "referral":
        return "delegation_changed"
    if "empty_nonterminal" in (before.get("reason"), after.get("reason")):
        return "empty_nonterminal"
    if any((hop.get("source") or "").startswith("*.") for hop in (before, after)):
        return "wildcard"
    return "records"


def wildcard_span(hop):
    if (hop.get("source") or "").startswith("*."):
        return f"最接近祖先为 {hop['closest']} 的所有未登记名称"
    return None


def explain(kind, before, after, name=None):
    span = wildcard_span(before) or wildcard_span(after)
    if kind == "delegation_removed":
        cut = before["referral"]["cut"]
        deeper = name is not None and name != cut and name.endswith("." + cut)
        scope = (f"撤掉 {cut} 委派后由普通权威答复显现的名称" if deeper
                 else f"{cut} 本身不再返回引荐")
        return {
            "represents": scope,
            "exceptions": ("更深委派仍在名称之后的，仍只返回引荐；候选新增的显式记录按所有者另列；"
                           "该切点之外的名称不受影响"),
        }
    if kind == "delegation_added":
        cut = after["referral"]["cut"]
        deeper = name is not None and name != cut and name.endswith("." + cut)
        scope = (f"被候选新增的 {cut} 委派遮住的名称" if deeper
                 else f"{cut} 本身开始返回引荐")
        return {
            "represents": scope,
            "exceptions": "更深且两侧都有委派的名称只看外层引荐；切点之外的名称不受影响",
        }
    if kind == "delegation_changed":
        cut = after.get("referral", {}).get("cut") or before.get("referral", {}).get("cut")
        deeper = name is not None and name != cut and name.endswith("." + cut)
        scope = f"经由 {cut} 引荐的更深名称" if deeper else f"{cut} 处的引荐内容（NS 与地址线索）"
        return {
            "represents": scope,
            "exceptions": "切点之下更深的具名者仍被该切点遮住，不在差异集合里",
        }
    if kind == "empty_nonterminal":
        ent = after.get("closest") or before.get("closest")
        if before.get("reason") == "wildcard" and after.get("reason") != "wildcard":
            scope = f"新增空非终端 {ent} 截断 {before.get('source')}，其下原本由它合成的从未登记名称"
        else:
            scope = f"{ent} 的空非终端状态及其下{span or '从未登记的名称'}"
        return {
            "represents": scope,
            "exceptions": (f"{ent} 下显式登记的所有者按记录另列；{ent} 若本身是登记所有者则不是空非终端；"
                           "位于委派切点之后的名称不受影响"),
        }
    if kind == "wildcard":
        source = before.get("source") or after.get("source")
        truncated = (before.get("source") or "").startswith("*.") and not (after.get("source") or "").startswith("*.")
        if truncated and after.get("closest"):
            scope = f"候选新增 {after['closest']} 后，{source} 不再合成的未登记名称"
        elif not before.get("source") and after.get("source"):
            scope = f"候选新增 {source} 后开始由通配合成的未登记名称"
        else:
            scope = f"{span or '通配合成'}（来源 {source}）"
        return {
            "represents": scope,
            "exceptions": ("显式登记的所有者、空非终端和位于委派切点之后的名称不使用该通配来源，"
                           "分别按自身规则另列"),
        }
    owner = after.get("record", {}).get("owner") or before.get("record", {}).get("owner")
    if owner:
        return {
            "represents": f"所有者 {owner} 的可见记录（含 TTL 与值）",
            "exceptions": "该所有者下的其他未登记名称不共享这条记录；委派切点之后的同名记录不在此处显现",
        }
    ent = after.get("closest") or before.get("closest")
    negative = f"{after['status']} 否定答复（最接近祖先 {ent}）"
    return {
        "represents": f"{negative}及其下未登记名称",
        "exceptions": "显式登记的所有者按自身记录另列；新增空非终端或通配来源会另成一组；"
                      "委派切点之后的名称不受影响",
    }


def anchor_names(index):
    # 所有可见所有者、空非终端以及委派切点；通配所有者从星号处拆开，只取它代表的名称。
    anchors = set(index.cuts)
    for owner in index.records:
        anchors.add(owner[2:] if owner.startswith("*.") else owner)
    anchors.update(name for name in index.existing if not name.startswith("*."))
    return anchors


def build_names(base_index, candidate_index, parent, suffix):
    # 每个锚点下都派生固定标签并向下延伸，这样两侧都没登记过的名称也能被问到。
    anchors = anchor_names(base_index) | anchor_names(candidate_index)
    names = {parent, suffix}
    for anchor in anchors:
        if not inside(anchor, parent) or anchor.startswith("*."):
            continue
        names.add(anchor)
        for label in DERIVED_LABELS:
            names.update(descend(f"{label}.{anchor}", parent))
    for label in DERIVED_LABELS:
        names.update(descend(f"{label}.{suffix}", parent))
    return sorted(name for name in names if inside(name, parent)
                  and (name == suffix or name.endswith("." + suffix)))


def descend(name, parent):
    """名称本身与更深的若干固定派生名称，用来触达新增空非终端截断的上层通配。"""
    names, current = [name], name
    for _ in range(MAX_DEPTH):
        names.append(f"{DEEP_LABELS[0]}.{current}")
        current = names[-1]
    for label in DEEP_LABELS[1:]:
        names.append(f"{label}.{current}")
    return [full for full in names if inside(full, parent)]


def hidden(index, name):
    """名称位于本条映像的委派切点之后，父区只能在切点处引荐它。"""
    cut = index.delegation(name)
    return cut if cut is not None and name != cut else None


def masked_changes(base_index, candidate_index, limit=MAX_MASKED):
    changed, count = [], 0
    for owner in sorted(set(base_index.records) | set(candidate_index.records)):
        cut = hidden(base_index, owner)
        if cut is None or cut != hidden(candidate_index, owner):
            continue
        before = sorted((rrset.json() for rrset in base_index.records.get(owner, {}).values()),
                        key=lambda rrset: rrset["kind"])
        after = sorted((rrset.json() for rrset in candidate_index.records.get(owner, {}).values()),
                       key=lambda rrset: rrset["kind"])
        if before != after:
            count += 1
            if len(changed) < limit:
                changed.append({"name": owner, "cut": cut, "before": before, "after": after})
    return {"count": count, "names": changed,
            "note": "这些名称位于两侧都存在的委派切点之后，父区替换不改变权威答复；撤掉委派后才会显现。"}


def plan(data):
    parent = data["candidate"].apex
    base = ZoneIndex.build(data["images"][parent])
    revised = ZoneIndex.build(data["candidate"])
    candidates = build_names(base, revised, parent, data["suffix"])
    # 两侧都在同一委派之后的名字，父区替换只能看到切点引荐，内容另作遮罩说明；
    # 只在其中一侧被遮住的名字仍要查询，撤掉委派才会显现差异。
    names = [name for name in candidates
             if not (hidden(base, name) is not None and hidden(base, name) == hidden(revised, name))]
    truncated = max(0, len(names) - MAX_NAMES)
    return base, revised, names[:MAX_NAMES], len(candidates) - len(names), truncated


def rows_for(lens, names, kind, parent):
    return [lens.ask(parent, Question(name, kind)) for name in names]


def differences(names, base_rows, candidate_rows):
    groups = {}
    for name, base, revised in zip(names, base_rows, candidate_rows):
        # 证据字段不参与差异，但通配来源和空非终端种类决定这一组代表哪些名称。
        if dns_view(base) == dns_view(revised):
            continue
        kind = answer_class(base, revised)
        key = (kind, fingerprint(hop_shape(base)), fingerprint(hop_shape(revised)))
        group = groups.get(key)
        if group is None:
            groups[key] = {"name": name, "count": 1, "kind": kind,
                           "before": dns_view(base), "after": dns_view(revised),
                           **explain(kind, base, revised, name)}
        else:
            group["count"] += 1
            if name < group["name"]:
                group["name"], group["before"], group["after"] = name, dns_view(base), dns_view(revised)
                detail = explain(kind, base, revised, name)
                group["represents"], group["exceptions"] = detail["represents"], detail["exceptions"]
    return sorted(groups.values(), key=lambda group: (group["kind"], group["name"]))


def changed_counts(names, base_rows, candidate_rows):
    changed = sum(1 for name, before, after in zip(names, base_rows, candidate_rows)
                  if dns_view(before) != dns_view(after))
    evidence = sum(1 for name, before, after in zip(names, base_rows, candidate_rows)
                   if dns_view(before) == dns_view(after) and before != after)
    return changed, evidence


def coverage_note(data, tested, groups, masked, truncated, evidence, delegations):
    scope = (f"在 {data['candidate'].apex} 父区内按后缀 {data['suffix']} 检查 {data['kind']} 类型，"
             f"共查询 {tested} 个名称；覆盖两侧映像的全部所有者、空非终端与委派切点，"
             f"并在每个名称下追加派生标签 {DERIVED_LABELS[0]}（最多 {MAX_DEPTH} 层）"
             f"及 {'、'.join(DEEP_LABELS[1:])}，代表两侧都没登记过的名称。")
    if delegations:
        scope += " 覆盖到的委派切点：" + "、".join(delegations) + "；其下内容由引荐作答。"
    if masked["count"]:
        scope += (f" 有 {masked['count']} 个名称位于两侧都存在的委派之后，"
                  "其下内容不在覆盖内，撤掉委派后才会显现。")
    if truncated:
        scope += f" 名称超过 {MAX_NAMES} 个上限，超出部分未查询，本次结论不覆盖这些名称。"
    if groups:
        return scope + (f" 共 {groups} 组普通权威答复的可见差异；每组给出一个可直接带入权威探测的合法名称。"
                        f" 另有 {evidence} 个名称只有区版本或序列等来源证据变化，不计入差异。")
    return scope + f" 未发现普通权威答复的可见差异；另有 {evidence} 个名称只有来源证据变化。"


def sweep(data):
    parent = data["candidate"].apex
    base, revised, names, masked_count, truncated = plan(data)
    base_rows = rows_for(AuthorityLens(data["images"]), names, data["kind"], parent)
    candidate_rows = rows_for(AuthorityLens({**data["images"], parent: data["candidate"]}),
                              names, data["kind"], parent)
    groups = differences(names, base_rows, candidate_rows)
    masked = masked_changes(base, revised)
    changed, evidence = changed_counts(names, base_rows, candidate_rows)
    suffix = data["suffix"]
    cuts = sorted(cut for cut in revised.cuts if cut != revised.apex
                  and (suffix == revised.apex or suffix.endswith("." + revised.apex))
                  and (cut == suffix or cut.endswith("." + suffix)))
    return {
        "station": data["station"], "at": data["at"], "suffix": suffix, "parent": parent,
        "kind": data["kind"], "candidate": data["candidate"].identity,
        "differences": groups,
        "coverage": {
            "names": len(names), "changed": changed, "visible_same": len(names) - changed,
            "evidence_only": evidence, "masked_names": masked_count, "truncated": truncated,
            "groups": len(groups), "delegations": cuts,
            "cuts": {"base": sorted(base.cuts), "candidate": sorted(revised.cuts)},
            "masked": masked,
            "note": coverage_note(data, len(names), len(groups), masked, truncated, evidence, cuts),
        },
    }


def sweep_input(db, bench, raw):
    station, at = location(raw)
    candidate_id = raw.get("candidate")
    require(isinstance(candidate_id, str), "请选择候选区版本")
    candidate = get_image(db, bench, candidate_id)
    suffix = domain(raw.get("suffix"))
    kind = record_type(raw.get("kind", "A"))
    images = at_station(db, bench, station, at).images
    require(candidate.apex in images, "候选父区必须已在该站点服务")
    require(inside(suffix, candidate.apex), "检查后缀必须位于候选父区之内")
    return {"station": station, "at": at, "suffix": suffix, "kind": kind,
            "images": images, "candidate": candidate}
