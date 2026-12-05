"""Review and apply grouped changes to already scheduled releases.

A group may revoke one or more future release rows, replace them with another
sealed image, or mix both.  The preview states which station/apex pair makes the
group unexecutable while keeping every untouched release visible.  Confirmation
re-checks the same group under the generation the preview used, at the drill
second supplied at confirmation time, inside one write transaction.
"""
from dataclasses import dataclass

from nametide.errors import Conflict, integer, object_value, require, sequence
from nametide.parameters import second, token
from nametide.zone.names import domain
from nametide.zone.serial import relation
from .archive import get_image
from .benches import bench_row, station_names
from .timeline import timeline

OPS = ("revoke", "replace")
GENERATION_MAX = 2**31 - 1
REASON = {"equal": "序列相同", "ambiguous": "半圈差，顺序未定义", "backward": "序列后退"}


@dataclass(frozen=True)
class Change:
    op: str
    station: str
    apex: str
    at: int
    identity: str | None = None


def read_changes(raw):
    values = sequence(raw.get("changes"), 100, "调整项")
    changes = []
    for value in values:
        value = object_value(value)
        op = value.get("op")
        require(op in OPS, "调整操作须为撤销或替换")
        identity = value.get("identity")
        if op == "replace":
            require(isinstance(identity, str) and len(identity) == 64, "替换需要区版本指纹")
        changes.append(Change(op, token(value.get("station"), "站点"), domain(value.get("apex")),
                              second(value.get("at")), identity if op == "replace" else None))
    keys = [(change.station, change.apex, change.at) for change in changes]
    require(len(set(keys)) == len(keys), "同一站点、区与秒只能调整一次")
    return changes


def grouped(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row["station"], row["apex"]), []).append({
            "station": row["station"], "apex": row["apex"], "at": row["at"],
            "identity": row["identity"], "serial": row["serial"]})
    for items in groups.values():
        items.sort(key=lambda item: item["at"])
    return groups


def brief(item):
    return None if item is None else {"at": item["at"], "serial": item["serial"],
                                     "identity": item["identity"]}


def needed(raw):
    raw = object_value(raw)
    generation = integer(raw.get("expected"), GENERATION_MAX, "工作区代次")
    return generation, second(raw.get("at")), read_changes(raw)


def proposed(db, bench, groups, changes, at):
    stations = set(station_names(db, bench))
    for change in changes:
        require(change.station in stations, f"未知站点：{change.station}")
        if change.at <= at:
            raise Conflict(f"{change.station} 的 {change.apex} 在 {change.at} 秒已生效，"
                           "当前演练秒及之前的事件须保持原样")
        items = groups.get((change.station, change.apex), [])
        target = next((item for item in items if item["at"] == change.at), None)
        if target is None:
            raise Conflict(f"{change.station} 的 {change.apex} 在 {change.at} 秒没有已排期发布")
        if change.op == "revoke":
            items.remove(target)
        else:
            image = get_image(db, bench, change.identity)
            require(image.apex == change.apex, "替换版本须属于同一权威区")
            target.update(identity=image.identity, serial=image.serial)


def inspect(groups, keys):
    issues = []
    for key in sorted(keys):
        items = groups.get(key, [])
        for previous, following in zip(items, items[1:]):
            direction = relation(previous["serial"], following["serial"])
            if direction == "forward":
                continue
            issues.append({
                "station": key[0], "apex": key[1], "reason": direction,
                "pair": {"before": brief(previous), "after": brief(following)},
                "message": f"{key[0]} 的 {key[1]}：{previous['at']}s 序列 {previous['serial']} 与 "
                           f"{following['at']}s 序列 {following['serial']} {REASON[direction]}，整组不可执行",
            })
    return issues


def impacts(changes, groups, at):
    result = []
    for change in changes:
        items = groups.get((change.station, change.apex), [])
        previous = next((item for item in reversed(items) if item["at"] < change.at), None)
        following = next((item for item in items if item["at"] > change.at), None)
        target = next((item for item in items if item["at"] == change.at), None)
        future = [brief(item) | {"station": item["station"]}
                  for item in items if item["at"] > at and item["at"] != change.at]
        entry = {"op": change.op, "station": change.station, "apex": change.apex,
                 "at": change.at, "predecessor": brief(previous), "successor": brief(following),
                 "future": future}
        if target is not None:
            entry["identity"] = target["identity"]
            entry["serial"] = target["serial"]
        entry["adjacency"] = None if previous is None or following is None else {
            "relation": relation(previous["serial"], following["serial"]),
            "before": brief(previous), "after": brief(following)}
        result.append(entry)
    return result


def compact(rows):
    return [{"station": row["station"], "apex": row["apex"], "at": row["at"],
             "identity": row["identity"], "serial": row["serial"]} for row in rows]


def preview(db, bench, raw):
    generation, at, changes = needed(raw)
    current = bench_row(db, bench)["generation"]
    if generation != current:
        raise Conflict("工作区代次已变化，请刷新发布时间线后重新预览")
    rows = timeline(db, bench)
    before, groups = grouped(rows), grouped(rows)
    proposed(db, bench, groups, changes, at)
    keys = {(change.station, change.apex) for change in changes}
    issues = sorted(inspect(groups, keys), key=lambda issue: (issue["station"], issue["apex"], issue["pair"]["after"]["at"]))
    entries = impacts(changes, groups, at)
    for entry in entries:
        entry["status"] = "blocked" if any(
            issue["station"] == entry["station"] and issue["apex"] == entry["apex"]
            and entry["at"] in (issue["pair"]["before"]["at"], issue["pair"]["after"]["at"])
            for issue in issues) else "ok"
    return {"generation": generation, "at": at, "executable": not issues,
            "changes": entries, "issues": issues, "retained": compact(
                [row for row in rows if (row["station"], row["apex"], row["at"]) not in
                 {(change.station, change.apex, change.at) for change in changes}]),
            "preserved": compact([row for row in rows if row["at"] <= at]),
            "stations": [{"station": key[0], "apex": key[1],
                          "before": [brief(item) for item in before.get(key, [])],
                          "after": [brief(item) for item in groups.get(key, [])]} for key in sorted(keys)]}


def apply(db, bench, raw):
    generation, at, changes = needed(raw)
    current = bench_row(db, bench)["generation"]
    if generation != current:
        raise Conflict("预览使用的代次已变化，请重新预览整组")
    rows = timeline(db, bench)
    groups = grouped(rows)
    proposed(db, bench, groups, changes, at)
    keys = {(change.station, change.apex) for change in changes}
    issues = inspect(groups, keys)
    if issues:
        raise Conflict(f"整组不可执行：{issues[0]['message']}")
    next_generation = generation + 1
    for change in changes:
        if change.op == "revoke":
            db.execute("DELETE FROM releases WHERE bench=? AND station=? AND apex=? AND at=?",
                       (bench, change.station, change.apex, change.at))
        else:
            db.execute("UPDATE releases SET identity=?, generation=? "
                       "WHERE bench=? AND station=? AND apex=? AND at=?",
                       (change.identity, next_generation, bench, change.station, change.apex, change.at))
    db.execute("UPDATE benches SET generation=? WHERE name=?", (next_generation, bench))
    return next_generation
