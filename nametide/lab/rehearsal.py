"""发布前排程预演（只读）。

在不写入发布时间线的前提下，用工作区已封存的区版本，为一次「旧目标退场、新目标
上线、父区改指」的多站点切换寻找合法排程。预演复用权威查询与递归缓存的同一套
语义（``authority.chain.follow`` 与 ``resolver.ObserverCache``），因此合法性判定
与真实发布后的探测、回放一致。
"""
from dataclasses import dataclass

from nametide.authority.chain import follow
from nametide.authority.query import read_question
from nametide.errors import integer, object_value, require, sequence
from nametide.parameters import second, token
from nametide.store.archive import get_image
from nametide.store.benches import station_names
from nametide.store.view import at_station
from nametide.zone.names import domain
from .inspect import location

PHASES = ("prepare", "repoint", "retire")
PHASE_TEXT = {"prepare": "新目标准备", "repoint": "父区改指", "retire": "旧目标退场"}


@dataclass(frozen=True)
class Assignment:
    """一个站点三项操作选定的整秒刻度。"""
    prepare: int
    repoint: int
    retire: int

    def ticks(self):
        return (self.prepare, self.repoint, self.retire)

    def as_json(self):
        return {"prepare": self.prepare, "repoint": self.repoint, "retire": self.retire}


def _read_ticks(raw, phase, limit):
    values = sequence(raw.get(phase), limit, f"{PHASE_TEXT[phase]}可选刻度")
    ticks = []
    for value in values:
        ticks.append(second(value))
    require(len(set(ticks)) == len(ticks), f"{PHASE_TEXT[phase]}刻度重复")
    return tuple(sorted(ticks))


def _read_event(raw, stations):
    station, at = location(raw)
    require(station in stations, f"未知站点：{station}")
    apex = domain(raw.get("apex"))
    question = read_question(raw.get("query"))
    return station, at, apex, question


def _read_events(raw, key, limit, stations, label):
    entries = sequence(raw.get(key), limit, label)
    events, previous = [], -1
    for entry in entries:
        event = _read_event(object_value(entry), stations)
        require(event[1] >= previous, f"{label}须按秒递增，同秒按输入次序执行")
        previous = event[1]
        events.append(event)
    return events


def read_rehearsal(db, bench, raw):
    raw = object_value(raw)
    stations = list(station_names(db, bench))
    baseline_at = second(raw.get("baseline_at", 0))
    apex = domain(raw.get("apex"))
    question = read_question(raw.get("query"))

    steps_raw = sequence(raw.get("steps"), 64, "站点操作项")
    plans, seen = [], set()
    for entry in steps_raw:
        entry = object_value(entry)
        station = token(entry.get("station"), "站点")
        require(station in stations, f"未知站点：{station}")
        require(station not in seen, f"站点操作重复：{station}")
        seen.add(station)
        per_limit = integer(entry.get("limit", 8), 64, "每项可选时刻上限")
        ticks = {phase: _read_ticks(entry, phase, per_limit) for phase in PHASES}
        # 同一站点同一秒只能做一项：三相刻度集合不得相交。
        overlap = (set(ticks["prepare"]) & set(ticks["repoint"])) | \
                  (set(ticks["prepare"]) & set(ticks["retire"])) | \
                  (set(ticks["repoint"]) & set(ticks["retire"]))
        require(not overlap, f"站点 {station} 存在同一秒承担多项操作：{sorted(overlap)}")
        steps = {}
        for phase in PHASES:
            images = sequence(entry.get(phase + "_images"), 16,
                              f"{station}的{PHASE_TEXT[phase]}版本")
            resolved = []
            for ref in images:
                require(isinstance(ref, str) and len(ref) == 64, "操作版本须为封存区版本指纹")
                image = get_image(db, bench, ref)
                resolved.append(image)
            require(len({image.apex for image in resolved}) == 1,
                    f"{station}的{PHASE_TEXT[phase]}版本须属于同一个区")
            steps[phase] = tuple(resolved)
        plans.append({"station": station, "ticks": ticks, "images": steps})

    prefix = _read_events(raw, "prefix", 200, stations, "回放前缀")
    reviews_raw = sequence(raw.get("reviews"), 200, "复查时刻")
    reviews = []
    for entry in reviews_raw:
        entry = object_value(entry)
        at = second(entry.get("at"))
        allowed = sequence(entry.get("stations"), 16, "复查站点")
        names = [token(value, "站点") for value in allowed]
        require(set(names) <= set(stations), "复查包含未知站点")
        require(len(set(names)) == len(names), "复查站点重复")
        reviews.append((at, tuple(names)))
    require([at for at, _ in reviews] == sorted(at for at, _ in reviews), "复查时刻须递增")
    return {"bench": bench, "stations": stations, "baseline_at": baseline_at, "apex": apex,
            "question": question, "plans": plans, "prefix": prefix,
            "reviews": tuple(reviews), "db": db,
            "baseline_images": {station: dict(at_station(db, bench, station, baseline_at).images)
                                for station in stations}}


def rehearse(db, bench, raw):
    from .rehearsal_engine import (PlannedWorld, answer_addresses, check_seconds,
                                   simulate_observer)
    spec = read_rehearsal(db, bench, raw)
    from .rehearsal_search import search

    result = search(spec)
    if not result["feasible"]:
        return {"feasible": False, "blockers": result["blockers"],
                "greedy": result["greedy"], "stats": result["stats"],
                "exhaustive": result.get("exhaustive", True),
                "warning": result.get("warning"),
                "incumbent": result.get("incumbent"),
                "read_only": True}

    chosen = {station: Assignment(**ticks)
              for station, ticks in result["assignments"].items()}
    world = PlannedWorld(spec, chosen)
    check_seconds(world)
    states, trace = simulate_observer(world, spec["prefix"], spec["reviews"],
                                      spec["apex"], spec["question"])

    observations = {}
    for plan in spec["plans"]:
        station = plan["station"]
        assignment = chosen[station]
        key_seconds = [spec["baseline_at"], assignment.prepare, assignment.repoint,
                       assignment.retire]
        key_seconds += [at for at, allowed in spec["reviews"] if station in allowed]
        rows = []
        for at in sorted(set(key_seconds)):
            reply = follow(world.lens(station, at), spec["apex"], spec["question"])
            addresses = answer_addresses(reply)
            rows.append({"at": at, "status": reply["status"],
                         "target": reply.get("target"),
                         "ttl": reply.get("ttl"),
                         "addresses": addresses,
                         "live": sorted(set(addresses) & world.live_addresses(station, at))})
        observations[station] = rows

    return {
        "feasible": True,
        "exhaustive": result.get("exhaustive", True),
        "bench": bench,
        "query": spec["question"].json(),
        "apex": spec["apex"],
        "objectives": result["objectives"],
        "proof": result["proof"],
        "assignments": result["assignments"],
        "timeline": result["steps"],
        "station_observations": observations,
        "observer_trace": trace,
        "observer_final_states": _render_states(states),
        "greedy": result["greedy"],
        "dropped_locals": result["dropped_locals"],
        "stats": result["stats"],
        "read_only": True,
    }


def _render_states(states):
    from .rehearsal_engine import answer_addresses
    rendered = []
    for entries in states:
        rendered.append([{"key": list(key), "fetched_at": entry[1], "expires_at": entry[2],
                          "source_station": entry[3], "status": entry[0],
                          "addresses": answer_addresses(entry[4])}
                         for key, entry in sorted(entries.items())])
    return rendered
