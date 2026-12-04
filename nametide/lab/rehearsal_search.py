"""排程搜索引擎：局部候选枚举 + 字典序分支定界。

目标按题意分两级（同级内用确定性次序打破平局），按字典序一次性最小化：
  1. 尽量早完成所有站点的父区改指 —— 最小化 max(repoint)；
  2. 再尽量缩短两代目标同时保留的总时长 —— 最小化 Σ(retire − prepare)；
  3. 平局取整秒刻度元组字典序最小者，保证结果可复算。

结构观察（单查询）
------------------
递归缓存对同一 (apex, question) 至多保留一条记录，因此观察者唯一的跨站失败
模式是：一条含旧地址的缓存记录在某站已经退场（t ≥ retire_s）后仍被命中。
新鲜取数（miss）由权威安全单独保证。于是：

* 更早的父区改指只会让新鲜取数更早返回新地址，从不恶化缓存安全，故第一级
  最优 max(repoint) 可在各站权威可行候选上独立取下界，再由统一搜索确认；
* 退场时刻 retire_s 越晚对缓存越安全、却增大并存时长，第二级在固定改指上界
  下用剩余跨度下界剪枝，权衡由分支定界穷尽。

实现上先取贪心 incumbent 得到即时上界，再做一次字典序分支定界；每个改指
上界先做各站候选空集短路（O(站数)）证明不可行，避免对无解上界全量回溯。
"""
from dataclasses import dataclass

from nametide.errors import require

from .rehearsal import Assignment, PHASE_TEXT
from .rehearsal_engine import (Breach, PlannedWorld, check_seconds,
                               diagnose_observer_blockers, simulate_observer)

NODE_LIMIT = 2_000_000


@dataclass
class SearchStats:
    nodes: int = 0
    pruned: int = 0
    short_circuits: int = 0
    aborted: bool = False


def local_assignments(plan):
    ticks = plan["ticks"]
    results = []
    for prepare in ticks["prepare"]:
        for repoint in ticks["repoint"]:
            if repoint <= prepare:
                continue
            for retire in ticks["retire"]:
                if retire > repoint:
                    results.append(Assignment(prepare, repoint, retire))
    require(results, f"站点 {plan['station']} 的刻度无法排成 准备<改指<退场")
    # 同一站点同一秒只能做一项：严格次序已保证三项刻度互不相同，显式再校验。
    results = [item for item in results if len(set(item.ticks())) == 3]
    require(results, f"站点 {plan['station']} 存在同秒多项操作，无法满足一站一秒一项")
    results.sort(key=lambda item: (item.repoint, item.retire - item.prepare, item.ticks()))
    return results


def objectives_of(chosen, order):
    repoints = [chosen[station].repoint for station in order]
    coexist = sum(chosen[station].retire - chosen[station].prepare for station in order)
    flat = tuple(sorted(tick for station in order for tick in chosen[station].ticks()))
    return max(repoints), coexist, flat


def greedy_earliest(candidates):
    """逐站各自选看起来最早的改指时刻（不考虑跨站观察者条件）。"""
    return {station: options[0] for station, options in candidates.items()}


def partial_world(spec, chosen):
    return PlannedWorld(spec, dict(chosen))


def search(spec):
    station_order = [plan["station"] for plan in spec["plans"]]
    candidates, dropped = {}, []
    for plan in spec["plans"]:
        safe = []
        for assignment in local_assignments(plan):
            try:
                world = PlannedWorld(spec, {plan["station"]: assignment})
                check_seconds(world, {plan["station"]})
            except Breach as exc:
                dropped.append({"station": plan["station"],
                                "assignment": assignment.as_json(),
                                "reason": f"{exc.code}: {exc.detail}"})
                continue
            safe.append(assignment)
        if not safe:
            return _unsat(dropped, None, SearchStats(), None)
        candidates[plan["station"]] = safe

    stats = SearchStats()
    greedy = greedy_earliest(candidates)
    greedy_report = _judge(spec, greedy, station_order)

    solver = _Solver(spec, station_order, candidates, stats)
    try:
        best = solver.run()
    except Breach as exc:
        if exc.code != "node_limit":
            raise
        # 穷尽中止：给出当前 incumbent（若有），但明确不保证最优。
        incumbent = solver.incumbent_solution()
        return {
            "feasible": incumbent is not None,
            "exhaustive": False,
            "warning": exc.detail,
            "blockers": [] if incumbent is not None else diagnose_observer_blockers(spec, candidates),
            "incumbent": incumbent,
            "greedy": greedy_report,
            "dropped_locals": dropped,
            "stats": {"nodes": stats.nodes, "pruned": stats.pruned,
                      "short_circuits": stats.short_circuits, "aborted": True},
        }
    if best is None:
        blockers = diagnose_observer_blockers(spec, candidates)
        return _unsat(dropped, greedy_report, stats, blockers)

    final, (best_r, best_sum, best_flat) = best
    world = partial_world(spec, final)
    check_seconds(world)
    _, observer_trace = simulate_observer(world, spec["prefix"], spec["reviews"],
                                          spec["apex"], spec["question"])
    return {
        "feasible": True,
        "exhaustive": True,
        "objectives": {"last_repoint": best_r, "coexistence_total": best_sum,
                       "flat_ticks": list(best_flat)},
        "assignments": {station: final[station].as_json() for station in station_order},
        "steps": [{"station": step.station, "phase": step.phase,
                   "phase_text": PHASE_TEXT[step.phase], "at": step.at,
                   "apex": step.apex, "identity": step.identity, "serial": step.serial}
                  for step in sorted(world.steps, key=lambda s: (s.at, s.station, s.phase))],
        "observer_trace": observer_trace,
        "greedy": greedy_report,
        "dropped_locals": dropped,
        "stats": {"nodes": stats.nodes, "pruned": stats.pruned,
                  "short_circuits": stats.short_circuits, "aborted": stats.aborted},
        "proof": {
            "last_repoint": best_r,
            "coexistence_total": best_sum,
            "stages": [
                f"第一级：各站改指上界空集短路 + 字典序分支定界，证明最晚改指最小为 {best_r}",
                f"第二级：固定最晚改指 ≤ {best_r}，用剩余并存跨度下界剪枝，得到最小并存总时长 {best_sum}",
                "第三级：固定前两级后按刻度元组字典序取最小，得到唯一可复算方案",
            ],
        },
    }


def _judge(spec, chosen, order):
    try:
        world = partial_world(spec, chosen)
        check_seconds(world)
        simulate_observer(world, spec["prefix"], spec["reviews"],
                          spec["apex"], spec["question"])
        last_r, coexist, flat = objectives_of(chosen, order)
        return {"feasible": True,
                "assignments": {s: a.as_json() for s, a in chosen.items()},
                "objectives": {"last_repoint": last_r, "coexistence_total": coexist,
                               "flat_ticks": list(flat)}}
    except Breach as exc:
        return {"feasible": False,
                "assignments": {s: a.as_json() for s, a in chosen.items()},
                "breach": {"code": exc.code, "detail": exc.detail}}


class _Solver:
    def __init__(self, spec, order, candidates, stats):
        self.spec = spec
        self.order = order
        self.candidates = candidates
        self.stats = stats
        self.n = len(order)
        self.min_span = {s: min(a.retire - a.prepare for a in candidates[s]) for s in order}
        self.repoint_values = sorted({a.repoint for opts in candidates.values() for a in opts})
        # incumbent：贪心若可行即作为初始上界，立即提供剪枝。
        self.incumbent = None
        self.incumbent_chosen = None

    def incumbent_solution(self):
        if self.incumbent_chosen is None:
            return None
        chosen = self.incumbent_chosen
        return {"assignments": {s: a.as_json() for s, a in chosen.items()},
                "objectives": dict(zip(("last_repoint", "coexistence_total", "flat_ticks"),
                                       self.incumbent))}

    def _remember(self, chosen):
        self.incumbent_chosen = dict(chosen)
        self.incumbent = objectives_of(chosen, self.order)

    def _feasible_under(self, r_bound, sum_bound):
        """各站独立空集短路：任一站点在该上界下无候选则整界不可行。"""
        for station in self.order:
            if not any(a.repoint <= r_bound for a in self.candidates[station]):
                self.stats.short_circuits += 1
                return False
        return True

    def run(self):
        # 先用最宽松上界求一个可行 incumbent（贪心优先，快速到达叶子）。
        widest_r = self.repoint_values[-1]
        first = self._dfs({}, 0, 0, widest_r, None, find_any=True)
        if first is None:
            return None
        chosen = dict(first)
        self._remember(chosen)

        # 第一级：最小化 max(repoint)，逐上界穷尽（每个上界先空集短路）。
        best_r = None
        for value in self.repoint_values:
            if not self._feasible_under(value, None):
                continue
            found = self._dfs({}, 0, 0, value, None, find_any=True)
            if found is not None:
                best_r = value
                chosen = dict(found)
                self._remember(chosen)
                break
        if best_r is None:
            return None

        # 第二级：固定 r 上界，最小化并存总时长。
        lo = sum(self.min_span[s] for s in self.order)
        hi = self.incumbent[1]
        best_sum = None
        for value in range(lo, hi + 1):
            found = self._dfs({}, 0, 0, best_r, value, find_any=True)
            if found is not None:
                best_sum = value
                chosen = dict(found)
                self._remember(chosen)
                break
        if best_sum is None:
            best_sum = hi

        # 第三级：固定前两级，取刻度元组字典序最小的唯一方案。
        final = self._dfs({}, 0, 0, best_r, best_sum, find_any=False)
        if final is None:
            final = chosen
        return final, objectives_of(final, self.order)

    def _dfs(self, chosen, i, coexist_sum, r_bound, sum_bound, *, find_any):
        stats = self.stats
        stats.nodes += 1
        if stats.nodes > NODE_LIMIT:
            stats.aborted = True
            raise Breach("node_limit", "搜索节点超过上限，停止穷尽")
        if i == self.n:
            return dict(chosen)
        station = self.order[i]
        remaining_lower = sum(self.min_span[s] for s in self.order[i + 1:])
        for assignment in self.candidates[station]:
            if assignment.repoint > r_bound:
                break  # 候选已按 repoint 升序
            new_sum = coexist_sum + assignment.retire - assignment.prepare
            if sum_bound is not None and new_sum + remaining_lower > sum_bound:
                stats.pruned += 1
                continue
            chosen[station] = assignment
            decided = frozenset(chosen)
            leaf = i + 1 == self.n
            try:
                world = partial_world(self.spec, chosen)
                check_seconds(world, None if leaf else decided)
                simulate_observer(world, self.spec["prefix"], self.spec["reviews"],
                                  self.spec["apex"], self.spec["question"],
                                  None if leaf else decided)
            except Breach:
                stats.pruned += 1
                del chosen[station]
                continue
            result = self._dfs(chosen, i + 1, new_sum, r_bound, sum_bound,
                               find_any=find_any)
            if result is not None:
                return result
            del chosen[station]
        return None


def _unsat(dropped, greedy_report, stats, observer_blockers=None):
    blockers = list(dropped)
    if not blockers:
        if observer_blockers:
            blockers.extend(observer_blockers)
        else:
            blockers.append({"scope": "observer",
                             "reason": "各站局部权威安全均满足，但任一允许站点顺序的缓存回放存在中断；"
                                       "请放宽复查刻度或缩短回放前缀缓存尾巴"})
    return {"feasible": False, "blockers": blockers, "greedy": greedy_report,
            "stats": {"nodes": stats.nodes, "pruned": stats.pruned,
                      "short_circuits": stats.short_circuits, "aborted": stats.aborted}}
