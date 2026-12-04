"""只读收敛分析：枚举合法预热历史，按变化点求值验证窗口内的可能答案组合。"""
from bisect import bisect_left

from nametide.authority.chain import follow
from nametide.authority.query import read_question
from nametide.canonical import encode
from nametide.errors import Missing, object_value, require, sequence
from nametide.parameters import second, token
from nametide.resolver import ObserverCache
from nametide.store.benches import station_names
from nametide.store.view import at_station
from nametide.zone.names import domain
from .compare import dns_projection

MAX_SLOTS = 24
MAX_PROBES = 32
MAX_STATES = 4096
MAX_EXPANSIONS = 100000
MAX_EVALUATIONS = 8192


def state_key(entries):
    rows = [[list(key), entry.status, entry.fetched_at, entry.expires_at, entry.station, entry.answer]
            for key, entry in sorted(entries.items(), key=lambda item: encode(list(item[0])))]
    return encode(rows)


def normalize(entries, at):
    # 时刻 at 及以后已失效的条目不再影响任何结果，丢弃以便状态去重。
    return {key: entry for key, entry in entries.items() if entry.expires_at > at}


def apply_event(entries, view, apex, question, station, at):
    cache = ObserverCache()
    cache.entries = dict(entries)
    if cache.lookup(apex, question, at) is None:
        cache.remember(apex, question, at, station, follow(view, apex, question))
    return normalize(cache.entries, at)


def run_probes(entries, view, apex, questions, station, at):
    cache = ObserverCache()
    cache.entries = dict(entries)
    projections = []
    for question in questions:
        cached = cache.lookup(apex, question, at)
        if cached is None:
            cached = cache.remember(apex, question, at, station, follow(view, apex, question))
        projections.append(dns_projection(cached.answer))
    return projections


def parse(raw):
    raw = object_value(raw)
    station = token(raw.get("station"), "验证站点")
    apex = domain(raw.get("apex"))
    window = object_value(raw.get("window"))
    start, end = second(window.get("start")), second(window.get("end"))
    require(start <= end, "验证窗口起点不能晚于终点")
    warmup = object_value(raw.get("warmup"))
    warm_stations = [token(value, "预热站点") for value in sequence(warmup.get("stations"), 16, "预热站点")]
    require(len(set(warm_stations)) == len(warm_stations), "预热站点重复")
    warm_probes = [read_question(value) for value in sequence(warmup.get("probes"), MAX_PROBES, "预热探针")]
    probes = [read_question(value) for value in sequence(raw.get("probes"), MAX_PROBES, "验证探针")]
    slots = []
    for value in sequence(raw.get("slots"), MAX_SLOTS, "预热时隙"):
        at = second(value)
        require(not slots or at >= slots[-1], "预热时隙须按秒递增，同秒按输入次序生效")
        slots.append(at)
    return {"station": station, "apex": apex, "start": start, "end": end,
            "warm_stations": warm_stations, "warm_probes": warm_probes, "probes": probes, "slots": slots}


def converge(db, bench, raw):
    plan = parse(raw)
    station, apex = plan["station"], plan["apex"]
    start, end = plan["start"], plan["end"]
    slots, probes = plan["slots"], plan["probes"]
    known = set(station_names(db, bench))
    require(station in known, f"未知站点：{station}")
    for name in plan["warm_stations"]:
        require(name in known, f"未知站点：{name}")

    views = {}

    def view_at(name, at):
        key = (name, at)
        if key not in views:
            views[key] = at_station(db, bench, name, at)
        return views[key]

    # 前向推进：逐个时隙扩展可达缓存状态，每个状态保留一条产生它的预热事件序列作为见证。
    stats = {"expansions": 0, "skipped": 0}
    prefixes = [{state_key({}): ({}, [])}]
    for at in slots:
        successors = {}
        for entries, events in prefixes[-1].values():
            aged = normalize(entries, at)
            successors.setdefault(state_key(aged), (aged, events))
        for entries, events in list(successors.values()):
            for name in plan["warm_stations"]:
                if apex not in view_at(name, at).images:
                    stats["skipped"] += len(plan["warm_probes"])
                    continue
                for probe in plan["warm_probes"]:
                    stats["expansions"] += 1
                    require(stats["expansions"] <= MAX_EXPANSIONS, "预热历史组合过多，请减少时隙或候选")
                    updated = apply_event(entries, view_at(name, at), apex, probe, name, at)
                    event = {"station": name, "at": at, "apex": apex, "query": probe.json()}
                    successors.setdefault(state_key(updated), (updated, [*events, event]))
        require(len(successors) <= MAX_STATES, "预热历史组合过多，请减少时隙或候选")
        prefixes.append(successors)

    # 结果集合只可能在时隙生效秒、验证站点发布秒、缓存条目到期秒变化。
    critical = {at + 1 for at in slots}
    critical.update(row["at"] for row in db.execute(
        "SELECT at FROM releases WHERE bench=? AND station=?", (bench, station)))
    for states in prefixes:
        for entries, _ in states.values():
            critical.update(entry.expires_at for entry in entries.values())
    evaluations = sorted({start} | {at for at in critical if start < at <= end})
    require(len(evaluations) <= MAX_EVALUATIONS, "窗口内变化点过多，请缩小窗口或减少事件")

    segments = []
    for at in evaluations:
        view = view_at(station, at)
        found = {}
        for entries, events in prefixes[bisect_left(slots, at)].values():
            try:
                answers = run_probes(entries, view, apex, probes, station, at)
            except Missing as exc:
                marker = {"unavailable": str(exc)}
                found.setdefault(encode(marker), marker)
                continue
            witness = {"events": [*events, *[{"station": station, "at": at, "apex": apex,
                                              "query": question.json()} for question in probes]]}
            found.setdefault(encode(answers), {"answers": answers, "witness": witness})
        segments.append(found)

    intervals = []
    for index, found in enumerate(segments):
        last = evaluations[index + 1] - 1 if index + 1 < len(evaluations) else end
        identity = encode(sorted(found))
        if intervals and intervals[-1]["identity"] == identity:
            intervals[-1]["end"] = last
        else:
            intervals.append({"identity": identity, "start": evaluations[index], "end": last, "found": found})

    output = []
    for interval in intervals:
        combinations = [interval["found"][key] for key in sorted(interval["found"])]
        answered = [combo["answers"] for combo in combinations if "answers" in combo]
        per_probe = []
        for index, question in enumerate(probes):
            seen = {encode(answers[index]): answers[index] for answers in answered}
            per_probe.append({"probe": question.json(), "answers": [seen[key] for key in sorted(seen)]})
        output.append({"start": interval["start"], "end": interval["end"],
                       "converged": len(combinations) == 1 and "answers" in combinations[0],
                       "combinations": combinations, "per_probe": per_probe})

    work = {"window_seconds": end - start + 1, "slots": len(slots),
            "histories": max(len(states) for states in prefixes),
            "state_expansions": stats["expansions"], "skipped_choices": stats["skipped"],
            "critical_seconds": len(evaluations) - 1, "evaluated_seconds": len(evaluations),
            "intervals": len(output)}
    return {"station": station, "apex": apex, "window": {"start": start, "end": end},
            "slots": slots, "probes": [question.json() for question in probes],
            "intervals": output, "work": work}
