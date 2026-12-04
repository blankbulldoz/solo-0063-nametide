"""排程预演的模拟与搜索引擎。

所有判定都在内存里的「基线视图 + 计划覆盖」上进行，不触碰发布时间线。
权威链路用 ``follow`` 求值，递归观察者复用 ``ObserverCache`` 的键与到期语义，
保证预演结论与真实发布后的探测/回放一致。
"""
from dataclasses import dataclass

from nametide.authority.chain import follow
from nametide.authority.lens import AuthorityLens
from nametide.zone.serial import relation

from .rehearsal import PHASES

ADDRESS_KINDS = ("A", "AAAA")


class Breach(Exception):
    """一次评估中发现的中断，带定位信息。"""

    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PendingStep:
    station: str
    phase: str
    at: int
    apex: str
    identity: str
    serial: int


class PlannedWorld:
    """一份候选排程下，各站点随秒变化的权威视图。"""

    def __init__(self, spec, assignment_by_station):
        self.spec = spec
        # 基线视图在解析期一次性加载并随 spec 复用，避免逐世界查库。
        self.baseline = spec["baseline_images"]
        self._lens_cache = {}
        self._addr_cache = {}
        self.changes = {station: [] for station in assignment_by_station}
        self.steps = []
        self._build(assignment_by_station)

    def _build(self, assignment_by_station):
        plans_by_station = {plan["station"]: plan for plan in self.spec["plans"]}
        for station, assignment in assignment_by_station.items():
            plan = plans_by_station[station]
            for phase, at in zip(PHASES, assignment.ticks()):
                image = plan["images"][phase][0]
                before = self.baseline[station].get(image.apex)
                if before is not None:
                    direction = relation(before.serial, image.serial)
                    if direction != "forward":
                        reason = {"equal": "相同", "ambiguous": "半圈差，顺序未定义",
                                  "backward": "后退"}[direction]
                        raise Breach("serial", f"{station} {image.apex} 序列{reason}，无法发布")
                self.changes[station].append((at, image.apex, image))
                self.steps.append(PendingStep(station, phase, at, image.apex,
                                              image.identity, image.serial))
        for station in self.changes:
            self.changes[station].sort(key=lambda item: item[0])

    def lens(self, station, at):
        key = (station, at)
        if key not in self._lens_cache:
            images = dict(self.baseline[station])
            for changed_at, apex, image in self.changes[station]:
                if changed_at <= at:
                    images[apex] = image
            self._lens_cache[key] = AuthorityLens(images)
        return self._lens_cache[key]

    def live_addresses(self, station, at):
        key = (station, at)
        if key not in self._addr_cache:
            lens = self.lens(station, at)
            addresses = set()
            for image in lens.images.values():
                for rrset in image.records:
                    if rrset.kind in ADDRESS_KINDS:
                        addresses.update(rrset.values)
            self._addr_cache[key] = addresses
        return self._addr_cache[key]


def answer_addresses(reply):
    """取一条链路回答中实际给出的地址（终点 A/AAAA）。"""
    addresses = []
    for hop in reply.get("hops", ()):
        record = hop.get("record")
        if record and record.get("kind") in ADDRESS_KINDS:
            addresses.extend(record["values"])
    return addresses


def fresh_chain(world, station, at, apex, question):
    reply = follow(world.lens(station, at), apex, question)
    if reply["status"] != "answer":
        raise Breach("authority", f"{station}@{at} 权威回答状态为 {reply['status']}，未取得服务地址")
    addresses = answer_addresses(reply)
    live = world.live_addresses(station, at)
    if not addresses or not any(address in live for address in addresses):
        raise Breach("address", f"{station}@{at} 回答地址 {addresses} 在该站已无服务")
    return reply, addresses


# --------------------------------------------------------------------------- #
# 递归观察者：与 ObserverCache 同键、同到期边界（半开区间），但在状态集合上推演。
# 状态用不可变映射（dict 亦可，集合去重时用冻结视图）。
# --------------------------------------------------------------------------- #

def _cache_put(entries, apex, question, at, station, reply):
    if not reply["ttl"]:
        return entries
    name_error = reply["status"] == "nxdomain" and len(reply["hops"]) == 1
    key = (apex, question.name, None if name_error else question.kind)
    next_entries = dict(entries)
    if name_error:
        for prior in tuple(next_entries):
            if prior[:2] == key[:2]:
                del next_entries[prior]
    next_entries[key] = (reply["status"], at, at + reply["ttl"], station, reply)
    return next_entries


def _cache_lookup(entries, apex, question, at):
    for key in ((apex, question.name, None), (apex, question.name, question.kind)):
        entry = entries.get(key)
        if entry and at < entry[2]:
            return key, entry
    return None, None


def _freeze(entries):
    return tuple(sorted((key, entry[1], entry[2], entry[3]) for key, entry in entries.items()))


def _cached_is_safe(world, observing_station, at, entry):
    _, _, _, source_station, reply = entry
    addresses = answer_addresses(reply)
    live = world.live_addresses(observing_station, at)
    if not addresses or not any(address in live for address in addresses):
        raise Breach("stale_cache",
                     f"{observing_station}@{at} 缓存仍命中来自 {source_station} 的已退场地址 {addresses}")


def simulate_observer(world, prefix, reviews, apex, question, decided=None):
    """在所有允许的站点顺序上推演单个观察者；任一顺序中断即判失败。

    ``decided`` 给定时只推演涉及已决策站点的事件；未决策站点保持基线，其取数
    结果不代表最终排程，因此跳过，待其决策后再判定。``decided is None`` 表示
    全部站点已决策（叶子），覆盖完整前缀与所有复查允许顺序。
    """
    states = [{}]
    trace = []

    def remember_states(event_at, event_station):
        nonlocal states
        grown = {}
        for entries in states:
            _, entry = _cache_lookup(entries, apex, question, event_at)
            if entry is not None:
                _cached_is_safe(world, event_station, event_at, entry)
                grown[_freeze(entries)] = entries
                continue
            reply, _ = fresh_chain(world, event_station, event_at, apex, question)
            new_entries = _cache_put(entries, apex, question, event_at, event_station, reply)
            grown[_freeze(new_entries)] = new_entries
        states = list(grown.values())

    for station, at, event_apex, event_question in prefix:
        if decided is not None and station not in decided:
            continue
        require_same_question(event_apex, event_question, apex, question)
        remember_states(at, station)
        trace.append({"at": at, "station": station, "kind": "prefix", "states": len(states)})

    for at, allowed in reviews:
        active = allowed if decided is None else tuple(s for s in allowed if s in decided)
        if not active:
            continue
        before = len(states)
        for station in active:
            remember_states(at, station)
        trace.append({"at": at, "stations": list(active), "kind": "review",
                      "states_before": before, "states_after": len(states)})
    return states, trace


def require_same_question(event_apex, event_question, apex, question):
    if event_apex != apex or event_question != question:
        raise Breach("question", "回放前缀的查询须与排程查询一致")


def diagnose_observer_blockers(spec, candidates_by_station):
    """局部权威安全但全局不可排时，定位缓存尾巴与刻度的冲突。

    对每条前缀缓存尾巴，找出在其存活期内、且其旧地址会在观察站点退场后被命中的
    复查刻度；并列出导致该冲突无法避开的退场可选刻度上界。返回可操作的证据列表。
    """
    blockers = []
    # 用「每站都选最早退场」构造对缓存最不利的世界，专门暴露 stale_cache。
    earliest = {station: options[0] for station, options in candidates_by_station.items()}
    try:
        world = PlannedWorld(spec, earliest)
    except Breach as exc:
        return [{"scope": "serial", "reason": exc.detail}]

    entries = {}
    for station, at, event_apex, event_question in spec["prefix"]:
        if event_apex != spec["apex"] or event_question != spec["question"]:
            continue
        _, hit = _cache_lookup(entries, spec["apex"], spec["question"], at)
        if hit is not None:
            continue
        reply, addresses = fresh_chain(world, station, at, spec["apex"], spec["question"])
        entries = _cache_put(entries, spec["apex"], spec["question"], at, station, reply)
        expires = at + reply["ttl"]
        # 该尾巴在各复查刻度是否会命中已退场地址。
        for review_at, allowed in spec["reviews"]:
            if not (at <= review_at < expires):
                continue
            _, entry = _cache_lookup(entries, spec["apex"], spec["question"], review_at)
            if entry is None:
                continue
            tail_addrs = answer_addresses(entry[4])
            for observing in allowed:
                live = world.live_addresses(observing, review_at)
                if not any(addr in live for addr in tail_addrs):
                    retire_ticks = sorted({
                        a.retire for opts in candidates_by_station.values() for a in opts})
                    blockers.append({
                        "scope": "cache_tail",
                        "prefix_station": station,
                        "fetched_at": at,
                        "expires_at": expires,
                        "cached_addresses": tail_addrs,
                        "review_at": review_at,
                        "observing_station": observing,
                        "conflict": (f"{station}@{at} 取到的旧地址缓存到 {expires} 秒才到期，"
                                     f"但 {observing} 在 {review_at} 秒复查时仍命中它，"
                                     f"而该地址在 {observing} 已退场"),
                        "retire_options_earlier_than_review":
                            [t for t in retire_ticks if t <= review_at],
                        "hint": "需把该站退场推迟到缓存到期之后，或把复查移到到期秒及以后，"
                                "或缩短前缀记录 TTL / 提前改指使该尾巴在复查前刷新为新地址",
                    })
    if not blockers:
        blockers.append({"scope": "observer",
                         "reason": "各站局部权威安全均满足，但任一允许站点顺序的缓存回放存在中断；"
                                   "请放宽复查刻度或缩短回放前缀缓存尾巴"})
    # 去重（同一条尾巴可能在多个观察站重复暴露）。
    unique = []
    seen = set()
    for item in blockers:
        key = item.get("conflict", item.get("reason"))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def check_seconds(world, stations=None):
    """权威新查询必须在每个相关秒、每个（已决策）站点都能取得在服地址。

    部分节点只校验已决策站点；未决策站点保持基线、其方案尚未确定，留待决策后
    再判定。叶子（``stations is None``）覆盖全部站点。
    """
    target_stations = list(world.changes) if stations is None else list(stations)
    moments = sorted({world.spec["baseline_at"],
                      *(step.at for step in world.steps),
                      *(at for at, _ in world.spec["reviews"])})
    for at in moments:
        for station in target_stations:
            fresh_chain(world, station, at, world.spec["apex"], world.spec["question"])
    return moments
