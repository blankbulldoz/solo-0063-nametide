"""可重复运行的双站发布并发验证（真实 HTTP + 临时库）。

验证通过临时目录里的本机 HTTP 实例驱动全部公开入口（/api/benches、/images、
/releases、/replay、/observe），不在业务代码中留任何改动；同步点仅以测试进程内
对 ``nametide.lab.replay`` 与 ``nametide.store.database`` 的函数包装实现。

场景
----
1. 两个以同一工作区代次开始的双站发布 R1/R2 并发提交，SQLite 的 ``BEGIN IMMEDIATE``
   写锁决定唯一胜者：一个 200、一个 409，整批只落一次盘。
2. 一个观察者在发布期间走现有回放入口（POST /replay），在同一次请求（同一个只读
   事务、同一份缓存）内读取两站；两站各跑两组确实绕开缓存的查询——独立查询名组
   （结构上不共享缓存键）与 TTL=0 组（缓存层不写入），两组都必须 cache=miss 且
   source_station 与请求站点一致。
3. 同步点保证：第一站读完、第二站尚未读时发生一次真实提交。WAL 只读事务持有提交
   前快照，因此这次回放的每个回答都能用一个完整的已提交时间线（竞态前基线状态）
   解释；事后用新请求在同一刻度复算逐字比对。
4. 旧代次写请求只能有一个成功；后续新请求在发布刻度之后看到胜者的两站版本。
5. 再以正确的新代次提交“第一站合法、第二站序列后退冲突”的批次，验证整批回滚，
   第一站不留下任何痕迹。

用法
----
    python3 -m nametide.concurrency            # 完整验证（默认 3 轮）
    python3 -m nametide.concurrency --rounds 5
    python3 -m nametide.concurrency --keep-db  # 保留临时库路径以便事后核对

失败时退出码非零，并把代次、版本、HTTP 载荷、同步点时间线等证据打印出来，
同时写入证据目录（默认 .nametide/concurrency-evidence-*）。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import random
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from nametide.canonical import encode
from nametide.web.server import create_server
import nametide.lab.replay as replay_mod
import nametide.store.database as database_mod

BENCH = "racebench"
APEX = "concur.test."
STATIONS = ("firth", "shoal")
T_READ = 90            # 回放/读取刻度（早于发布刻度）
T_RELEASE = 100        # 竞态发布刻度
T_R3 = 200             # 部分冲突批次的刻度
# 两组确实绕开缓存的查询（每组每站一条）：
#   组 A：独立查询名，结构上杜绝按 (apex,name,kind) 的跨站缓存共享；
#   组 B：TTL=0，ObserverCache.remember 对 ttl=0 的回答根本不写缓存（见 resolver.py）。
# 两站查询名互不相同，因此八个事件在同一次回放里全部 miss。
PROBE_GROUPS = {
    "named": {"ttl": 30,
              "firth": "probe-fa.concur.test.",
              "shoal": "probe-sa.concur.test."},
    "zero-ttl": {"ttl": 0,
                 "firth": "probe-fz.concur.test.",
                 "shoal": "probe-sz.concur.test."},
}
PROBES = {station: tuple(g[station] for g in PROBE_GROUPS.values())
          for station in STATIONS}
# 各候选映像对探针给出的可区分 IPv4 尾码（保留文档网段 198.51.100.0/24）。
CODES = {"base": 10, "r1-firth": 11, "r1-shoal": 21, "r2-firth": 31,
         "r2-shoal": 41, "r3-firth": 51, "r3-shoal-back": 61}
# 序列：基线 10；R1/R2 的两站均为合法前进（11/12）；R3 第一站前进到 13、第二站后退到 9。
SERIALS = {"base": 10, "r1-firth": 11, "r1-shoal": 12, "r2-firth": 11,
           "r2-shoal": 12, "r3-firth": 13, "r3-shoal-back": 9}
CANDIDATES = ("r1", "r2")


def build_image(label):
    names = PROBES["firth"] + PROBES["shoal"]
    return {
        "apex": APEX,
        "serial": SERIALS[label],
        "soa_ttl": 180,
        "negative_minimum": 60,
        "records": [
            {"owner": APEX, "kind": "NS", "ttl": 240, "values": ["ns.concur.test."]},
            {"owner": "ns.concur.test.", "kind": "A", "ttl": 240, "values": ["192.0.2.53"]},
            *({"owner": name, "kind": "A",
               "ttl": next(g["ttl"] for g in PROBE_GROUPS.values() if name in g.values()),
               "values": [f"198.51.100.{CODES[label]}"]} for name in names),
        ],
    }


class VerificationFailure(AssertionError):
    """断言失败并携带证据包。"""


@dataclass
class Trace:
    """测试进程内同步点与提交证据（不修改任何业务文件）。"""

    armed: bool = False
    read_conn_token: int | None = None
    next_conn_token: int = 0
    first_view: threading.Event = field(default_factory=threading.Event)
    first_view_done: threading.Event = field(default_factory=threading.Event)
    releases_gate: threading.Event = field(default_factory=threading.Event)
    commit_seen: threading.Event = field(default_factory=threading.Event)
    views: list = field(default_factory=list)
    commits: list = field(default_factory=list)
    txn_opens: list = field(default_factory=list)
    rollbacks: list = field(default_factory=list)

    def reset(self):
        self.armed = False
        self.read_conn_token = None
        self.next_conn_token = 0
        self.first_view = threading.Event()
        self.first_view_done = threading.Event()
        self.releases_gate = threading.Event()
        self.commit_seen = threading.Event()
        self.views.clear()
        self.commits.clear()
        self.txn_opens.clear()
        self.rollbacks.clear()

    def arm(self):
        self.reset()
        self.armed = True


@contextlib.contextmanager
def instrumented(trace):
    """安装仅在测试进程生效的同步包装，退出时完整还原。"""

    orig_at_station = replay_mod.at_station
    orig_connection = database_mod.Database.connection

    def traced_at_station(db, bench, station, at):
        # 武装期间连接令牌在事务开启时登记（单调递增，不随连接关闭回收）。
        if trace.armed:
            conn_token = trace.read_conn_token
            before = {"phase": "before", "station": station, "at": at,
                      "conn": conn_token, "wall_ns": time.monotonic_ns()}
            trace.views.append(before)
            parked = not trace.first_view.is_set()
            if parked:
                # 第一站视图入口：标记到达，随后完成本站完整读取。
                trace.first_view.set()
            lens = orig_at_station(db, bench, station, at)
            trace.views.append({**before, "phase": "after", "wall_ns": time.monotonic_ns()})
            if parked:
                # 第一站已完整读完：打开写闸门，再阻塞到胜者提交，第二站此时尚未开读。
                trace.first_view_done.set()
                trace.releases_gate.set()
                trace.commit_seen.wait(timeout=15)
            return lens
        return orig_at_station(db, bench, station, at)

    @contextlib.contextmanager
    def traced_connection(self, *, write=False):
        # 与 nametide.store.database.Database.connection 保持同一提交/回滚协议，
        # 但在原上下文关闭连接之前记录提交证据；写事务在竞态窗口内须等第一站读完。
        if write and trace.armed:
            trace.releases_gate.wait(timeout=15)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        trace.next_conn_token += 1
        conn_token = trace.next_conn_token
        if trace.armed:
            trace.txn_opens.append({"write": write, "conn": conn_token,
                                    "wall_ns": time.monotonic_ns()})
        if trace.armed and not write and trace.read_conn_token is None:
            trace.read_conn_token = conn_token
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            if write and trace.armed:
                trace.rollbacks.append({"conn": conn_token, "wall_ns": time.monotonic_ns()})
            raise
        else:
            if write and trace.armed:
                row = db.execute(
                    "SELECT generation FROM benches WHERE name=?", (BENCH,)).fetchone()
                trace.commits.append({"wall_ns": time.monotonic_ns(),
                                      "generation": None if row is None else row["generation"],
                                      "conn": conn_token})
                trace.commit_seen.set()
        finally:
            db.close()

    replay_mod.at_station = traced_at_station
    database_mod.Database.connection = traced_connection
    try:
        yield
    finally:
        replay_mod.at_station = orig_at_station
        database_mod.Database.connection = orig_connection


class HttpClient:
    def __init__(self, port):
        self.port = port

    def call(self, path, data=None, *, status=200):
        request = Request(
            f"http://127.0.0.1:{self.port}/api/{path}",
            data=encode(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            response = urlopen(request, timeout=15)
        except HTTPError as exc:
            response = exc
        with response:
            body = json.load(response)
            return response.code, body


def probe_value(event):
    return event["response"]["hops"][0]["record"]["values"][0]


def probe_serial(event):
    return event["response"]["hops"][0]["serial"]


def probe_revision(event):
    return event["response"]["hops"][0]["revision"]


def replay_payload():
    return {"events": [
        {"station": station, "at": T_READ, "apex": APEX,
         "query": {"name": name, "kind": "A"}}
        for station in STATIONS for name in PROBES[station]
    ]}


def observe_payload(station, at):
    # 两站独立查询名，逐站核对权威结果而不经过回放缓存。
    return {"station": station, "at": at, "apex": APEX,
            "query": {"name": PROBES[station][0], "kind": "A"},
            "mode": "authority"}


def summarize_replay(events):
    return [{
        "station": e["station"], "name": e["query"]["name"], "at": e["at"],
        "cache": e["cache"], "source_station": e["source_station"],
        "serial": probe_serial(e), "value": probe_value(e),
        "revision": probe_revision(e),
        "answer_ttl": e["response"]["ttl"],
    } for e in events]


def group_of(name):
    for group, spec in PROBE_GROUPS.items():
        if name in spec.values():
            return group
    raise KeyError(name)


class Round:
    def __init__(self, index, http, db_path):
        self.index = index
        self.http = http
        self.db_path = db_path
        self.trace = Trace()
        self.evidence = {"round": index}
        self.identities = {}
        self.generation_initial = None
        self.race = {}
        self.winner = None
        self.loser = None

    def check(self, condition, message, **details):
        if not condition:
            payload = {"message": message, "details": details, "evidence": self.evidence}
            raise VerificationFailure(json.dumps(payload, ensure_ascii=False, indent=2,
                                                 sort_keys=True))

    def install_workspace(self):
        labels = tuple(CODES)
        body = {
            "name": BENCH,
            "title": f"并发发布验证第 {self.index} 轮",
            "stations": list(STATIONS),
            "zones": [{"version": label, "image": build_image(label)} for label in labels],
            "releases": [{"station": s, "at": 0, "version": "base"} for s in STATIONS],
        }
        code, result = self.http.call("benches", body)
        self.check(code == 200, "工作区安装应成功", http_code=code, body=body)
        self.generation_initial = result["generation"]
        self.identities = result["versions"]
        self.evidence["initial_generation"] = self.generation_initial
        self.evidence["identities"] = self.identities
        self.evidence["images"] = {
            label: {"serial": SERIALS[label], "probe_value": f"198.51.100.{CODES[label]}"}
            for label in labels
        }
        self.check(self.generation_initial == 1, "基线安装后代次应为 1",
                   generation=self.generation_initial)
        # 两站四个探针的基线权威结果（独立 observe，不走回放缓存）。
        baseline = {}
        for station in STATIONS:
            code, observed = self.http.call(f"benches/{BENCH}/observe",
                                            observe_payload(station, T_READ))
            self.check(code == 200, "基线 observe 应成功", station=station, http_code=code)
            answer = observed["response"]
            baseline[station] = {"serial": answer["serial"],
                                 "value": answer["record"]["values"][0],
                                 "revision": answer["revision"]}
        self.evidence["baseline_observe"] = baseline
        self.check({v["serial"] for v in baseline.values()} == {SERIALS["base"]},
                   "两站基线都应指向基线序列", baseline=baseline)

    def baseline_replay(self):
        # 竞态前的完整已提交时间线在 T_READ 的投影：用于事后逐字解释竞态内回放。
        code, result = self.http.call(f"benches/{BENCH}/replay", replay_payload())
        self.check(code == 200, "竞态前回放应成功", http_code=code)
        self.evidence["pre_race_replay"] = summarize_replay(result["events"])
        self.check(all(e["cache"] == "miss" for e in result["events"]),
                   "全新回放缓存下所有探针都应 miss", events=self.evidence["pre_race_replay"])
        return result

    def run_race(self, pre_race):
        batches = {
            label: [
                {"station": "firth", "at": T_RELEASE,
                 "identity": self.identities[f"{label}-firth"]},
                {"station": "shoal", "at": T_RELEASE,
                 "identity": self.identities[f"{label}-shoal"]},
            ] for label in CANDIDATES
        }
        self.evidence["race_requests"] = {
            label: {"expected": self.generation_initial, "releases": batches[label]}
            for label in CANDIDATES}

        def post_release(label):
            self.race[label] = self.http.call(
                f"benches/{BENCH}/releases",
                {"expected": self.generation_initial, "releases": batches[label]})

        def post_replay():
            self.race["replay"] = self.http.call(
                f"benches/{BENCH}/replay", replay_payload())

        self.trace.arm()
        replay_thread = Thread(target=post_replay, name="in-race-replay")
        replay_thread.start()
        # 等第一站视图完成；此时写闸门未开，两个写请求即使先发也无法开启写事务。
        self.check(self.trace.first_view_done.wait(timeout=15), "第一站视图未到达同步点")
        # 随机派发顺序，避免把“先启动的线程拿锁”误当成验证前提；胜者只能由写锁裁决。
        order = list(CANDIDATES)
        random.Random(self.index).shuffle(order)
        self.evidence["writer_dispatch_order"] = order
        writers = [Thread(target=post_release, args=(label,), name=f"release-{label}")
                   for label in order]
        for writer in writers:
            writer.start()
            # 让先派发者先进入闸门等待，缩小同时唤醒的调度偏差，但不预设谁拿锁。
            time.sleep(0.005)
        for writer in writers:
            writer.join(timeout=30)
            self.check(not writer.is_alive(), "发布线程超时未结束")
        replay_thread.join(timeout=30)
        self.check(not replay_thread.is_alive(), "回放线程超时未结束")
        # 立即解除武装：竞态窗口外的请求不再进入同步/取证路径。
        self.trace.armed = False
        self.evidence["trace"] = {
            "read_conn_token": self.trace.read_conn_token,
            "views": self.trace.views, "commits": self.trace.commits,
            "txn_opens": self.trace.txn_opens, "rollbacks": self.trace.rollbacks,
        }

        # ---- 断言 1：恰好一次成功、一次旧代次冲突 ----
        outcomes = {label: self.race[label][0] for label in CANDIDATES}
        self.evidence["race_http_status"] = outcomes
        winners = [label for label in CANDIDATES if outcomes[label] == 200]
        losers = [label for label in CANDIDATES if outcomes[label] == 409]
        self.check(winners and len(winners) == 1 and losers and len(losers) == 1,
                   "两个同代次双站发布必须恰有一个 200、一个 409", outcomes=outcomes)
        self.winner, self.loser = winners[0], losers[0]
        winner_body, loser_body = self.race[self.winner][1], self.race[self.loser][1]
        self.evidence["winner"] = self.winner
        self.evidence["loser"] = self.loser
        self.evidence["winner_response"] = winner_body
        self.evidence["loser_response"] = loser_body
        self.check(winner_body.get("generation") == self.generation_initial + 1,
                   "胜者应把工作区代次推进一格", winner=winner_body)
        self.check("代次" in loser_body.get("error", ""),
                   "败者应收到工作区代次冲突", loser=loser_body)

        # ---- 断言 2：同步点之间恰好一次真实提交 ----
        self.check(len(self.trace.commits) == 1,
                   "竞态窗口内应恰好发生一次写提交", commits=self.trace.commits)
        commit = self.trace.commits[0]
        self.check(commit["generation"] == self.generation_initial + 1,
                   "提交证据中的代次应与胜者响应一致", commit=commit)
        before_views = [v for v in self.trace.views if v["phase"] == "before"]
        after_views = [v for v in self.trace.views if v["phase"] == "after"]
        self.check([v["station"] for v in before_views] == list(STATIONS),
                   "同一次回放应按 firth、shoal 顺序各读一站", views=before_views)
        read_conn_tokens = {v["conn"] for v in self.trace.views}
        self.check(len(read_conn_tokens) == 1
                   and self.trace.read_conn_token in read_conn_tokens,
                   "两站读取必须位于同一只读事务（同一连接，开启于竞态之前）",
                   conn_tokens=list(read_conn_tokens),
                   read_conn_token=self.trace.read_conn_token)
        read_opens = [o for o in self.trace.txn_opens if not o["write"]]
        write_opens = [o for o in self.trace.txn_opens if o["write"]]
        self.check(len(read_opens) == 1, "竞态窗口内应只开启一个只读事务",
                   txn_opens=self.trace.txn_opens)
        self.check(len(write_opens) == 2, "两个发布应各开启一个写事务",
                   txn_opens=self.trace.txn_opens)
        # 两个写事务都必须在第一站读完之后才开启。
        first_after = next(v for v in after_views if v["station"] == STATIONS[0])
        self.check(all(o["wall_ns"] > first_after["wall_ns"] for o in write_opens),
                   "写事务只能在第一站读完之后开启", first_after=first_after,
                   write_opens=write_opens)
        second_before = next(v for v in before_views if v["station"] == STATIONS[1])
        self.check(first_after["wall_ns"] < commit["wall_ns"] < second_before["wall_ns"],
                   "提交必须发生在第一站读完之后、第二站开读之前",
                   first_station_done_ns=first_after["wall_ns"],
                   commit_ns=commit["wall_ns"],
                   second_station_start_ns=second_before["wall_ns"])
        self.check(len(self.trace.rollbacks) == 1,
                   "败者写事务必须回滚且胜者不回滚", rollbacks=self.trace.rollbacks)
        self.check(self.trace.rollbacks[0]["conn"] != commit["conn"],
                   "回滚连接与提交连接必须不同", rollbacks=self.trace.rollbacks,
                   commit_conn=commit["conn"])

        # ---- 断言 3：两组绕缓存查询全程 miss、同源站、且等于竞态前已提交时间线 ----
        replay_code, in_race = self.race["replay"]
        self.check(replay_code == 200, "竞态内回放应成功", http_code=replay_code)
        in_race_summary = summarize_replay(in_race["events"])
        self.evidence["in_race_replay"] = in_race_summary
        self.check(len(in_race["events"]) == 4, "回放应包含四个探针事件（两站 × 两组）",
                   events=in_race_summary)
        observed_groups = {(e["station"], group_of(e["query"]["name"]))
                           for e in in_race["events"]}
        expected_groups = {(s, g) for s in STATIONS for g in PROBE_GROUPS}
        self.check(observed_groups == expected_groups,
                   "每站都必须覆盖独立命名与 TTL=0 两组绕缓存查询", observed=observed_groups)
        for event in in_race["events"]:
            self.check(event["cache"] == "miss",
                       "两组查询都必须绕开缓存（cache=miss）", event=event)
            self.check(event["source_station"] == event["station"],
                       "miss 时来源站点必须等于请求站点", event=event)
        zero_ttl = [e for e in in_race["events"]
                    if group_of(e["query"]["name"]) == "zero-ttl"]
        self.check(zero_ttl and all(e["response"]["ttl"] == 0 for e in zero_ttl),
                   "TTL=0 组回答的 TTL 必须为 0（缓存层不会写入该回答）", zero_ttl=zero_ttl)
        pre_summary = summarize_replay(pre_race["events"])
        self.check(in_race_summary == pre_summary,
                   "竞态内回放必须与竞态前完整已提交时间线的投影逐字一致",
                   in_race=in_race_summary, pre_race=pre_summary)
        expected_serials = {station: SERIALS["base"] for station in STATIONS}
        seen_serials = {station: {probe_serial(e) for e in in_race["events"]
                                  if e["station"] == station} for station in STATIONS}
        self.check(all(seen_serials[s] == {expected_serials[s]} for s in STATIONS),
                   "两站在竞态内都只能读到提交前的基线版本", seen=seen_serials)

    def verify_aftermath(self):
        # 时间线只包含胜者的两站版本，败者映像不出现在任何站点。
        code, bench = self.http.call(f"benches/{BENCH}")
        self.check(code == 200, "读取工作区应成功", http_code=code)
        self.evidence["post_race_workspace"] = {
            "generation": bench["generation"],
            "releases": [{"station": r["station"], "at": r["at"], "serial": r["serial"],
                          "identity": r["identity"], "generation": r["generation"]}
                         for r in bench["releases"]],
        }
        self.check(bench["generation"] == self.generation_initial + 1,
                   "最终代次只推进一格", generation=bench["generation"])
        tick_rows = [r for r in bench["releases"] if r["at"] == T_RELEASE]
        self.check(len(tick_rows) == 2, "发布刻度上应有且仅有两站各一行", rows=tick_rows)
        winner_identities = {self.identities[f"{self.winner}-{s}"] for s in STATIONS}
        self.check({r["identity"] for r in tick_rows} == winner_identities,
                   "刻度 T_RELEASE 上只能留下胜者的两站映像", rows=tick_rows)
        loser_identities = {self.identities[f"{self.loser}-{s}"] for s in STATIONS}
        self.check(not any(r["identity"] in loser_identities for r in bench["releases"]),
                   "败者映像不得在时间线留下任何痕迹", rows=bench["releases"])
        for row in tick_rows:
            self.check(row["generation"] == self.generation_initial + 1,
                       "两行发布必须登记在胜者代次", row=row)

        # 后续新请求：T_READ 仍是基线；T_RELEASE 起两站都看到胜者版本。
        fresh_code, fresh = self.http.call(f"benches/{BENCH}/replay", replay_payload())
        self.check(fresh_code == 200, "赛后新回放应成功", http_code=fresh_code)
        self.evidence["fresh_replay_at_T_READ"] = summarize_replay(fresh["events"])
        self.check({probe_serial(e) for e in fresh["events"]} == {SERIALS["base"]},
                   "新请求在 T_READ 仍应读到基线（发布刻度未到）",
                   fresh=self.evidence["fresh_replay_at_T_READ"])
        post_values = {}
        for station in STATIONS:
            code, observed = self.http.call(f"benches/{BENCH}/observe",
                                            observe_payload(station, T_RELEASE))
            self.check(code == 200, "赛后 observe 应成功", station=station, http_code=code)
            answer = observed["response"]
            label = f"{self.winner}-{station}"
            post_values[station] = {"serial": answer["serial"],
                                    "value": answer["record"]["values"][0]}
            self.check(answer["serial"] == SERIALS[label],
                       "新请求在发布刻度后应看到胜者版本", station=station, answer=answer)
            self.check(answer["record"]["values"][0] == f"198.51.100.{CODES[label]}",
                       "胜者探针值应可区分", station=station, answer=answer)
        self.evidence["observe_at_T_RELEASE"] = post_values

        # 用败者的旧代次再发一次：仍然 409，代次不变。
        stale_body = {"expected": self.generation_initial,
                      "releases": [
                          {"station": "firth", "at": T_RELEASE + 1,
                           "identity": self.identities[f"{self.loser}-firth"]},
                          {"station": "shoal", "at": T_RELEASE + 1,
                           "identity": self.identities[f"{self.loser}-shoal"]}]}
        code, body = self.http.call(f"benches/{BENCH}/releases", stale_body)
        self.evidence["stale_generation_retry"] = {"request": stale_body,
                                                   "http_status": code, "response": body}
        self.check(code == 409 and "代次" in body.get("error", ""),
                   "旧代次重试必须继续被拒", http_status=code, body=body)

    def verify_partial_conflict(self):
        # 正确的新代次：第一站合法前进（13）、第二站序列后退（9）-> 整批回滚。
        current_generation = self.generation_initial + 1
        r3 = [
            {"station": "firth", "at": T_R3,
             "identity": self.identities["r3-firth"]},
            {"station": "shoal", "at": T_R3,
             "identity": self.identities["r3-shoal-back"]},
        ]
        code, body = self.http.call(f"benches/{BENCH}/releases",
                                    {"expected": current_generation, "releases": r3})
        self.evidence["partial_conflict"] = {
            "request": {"expected": current_generation, "releases": r3},
            "http_status": code, "response": body}
        self.check(code == 409, "部分冲突批次必须被拒绝", http_status=code, body=body)
        self.check("序列" in body.get("error", "") and "后退" in body.get("error", ""),
                   "拒绝原因必须是第二站序列后退", body=body)

        code, bench = self.http.call(f"benches/{BENCH}")
        self.check(code == 200, "冲突后读取工作区应成功", http_code=code)
        self.evidence["after_partial_conflict"] = {
            "generation": bench["generation"],
            "releases": [{"station": r["station"], "at": r["at"], "serial": r["serial"],
                          "identity": r["identity"]} for r in bench["releases"]],
        }
        self.check(bench["generation"] == current_generation,
                   "冲突回滚不得推进代次", generation=bench["generation"])
        self.check(not any(r["at"] == T_R3 for r in bench["releases"]),
                   "冲突批次的任何一站都不得落盘（含第一站）", rows=bench["releases"])
        first_station = [r for r in bench["releases"] if r["station"] == "firth"]
        self.check([r["at"] for r in first_station] == [0, T_RELEASE],
                   "第一站时间线必须保持冲突前状态", firth=first_station)

        # 第一站在 T_R3 的新请求仍看到胜者版本，r3-firth 映像不可达。
        code, observed = self.http.call(
            f"benches/{BENCH}/observe",
            {"station": "firth", "at": T_R3, "apex": APEX,
             "query": {"name": PROBES["firth"][0], "kind": "A"}, "mode": "authority"})
        self.check(code == 200, "冲突后第一站 observe 应成功", http_code=code)
        answer = observed["response"]
        winner_label = f"{self.winner}-firth"
        self.evidence["firth_observe_at_T_R3"] = {"serial": answer["serial"],
                                                  "value": answer["record"]["values"][0]}
        self.check(answer["serial"] == SERIALS[winner_label],
                   "第一站不得出现冲突批次的新版本", answer=answer)
        self.check(answer["record"]["values"][0] == f"198.51.100.{CODES[winner_label]}",
                   "第一站探针值必须保持胜者版本", answer=answer)

    def sqlite_evidence(self):
        """绕过 HTTP 直接读库，给出持久层代次与时间线旁证。"""
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            generation = db.execute(
                "SELECT generation FROM benches WHERE name=?", (BENCH,)).fetchone()[0]
            releases = [dict(r) for r in db.execute(
                "SELECT station,apex,at,identity,generation FROM releases "
                "WHERE bench=? ORDER BY at,station", (BENCH,))]
        self.evidence["sqlite"] = {"generation": generation, "releases": releases}
        return generation, releases


def run_round(index, keep_db, evidence_dir):
    # 显式管理临时目录生命周期，确保失败取证时目录与库仍在。
    temp = TemporaryDirectory(prefix=f"nametide-race-r{index}-")
    db_path = Path(temp.name) / "race.sqlite3"
    server = create_server(db_path, 0, demo=False)
    thread = Thread(target=server.serve_forever,
                    kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    http = HttpClient(server.server_port)
    round_ = Round(index, http, db_path)
    try:
        with instrumented(round_.trace):
            round_.install_workspace()
            pre_race = round_.baseline_replay()
            round_.run_race(pre_race)
            round_.verify_aftermath()
            round_.verify_partial_conflict()
            generation, releases = round_.sqlite_evidence()
        print(f"  第 {index} 轮：胜者={round_.winner} 败者={round_.loser} "
              f"代次 1->{generation} 时间线 {len(releases)} 行（含 2 行基线/站）")
        if keep_db:
            kept = evidence_dir / f"round-{index}.sqlite3"
            evidence_dir.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(db_path) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            shutil.copy2(db_path, kept)
            round_.evidence["kept_db"] = str(kept)
        return round_.evidence
    except BaseException:
        # 失败时先把 WAL 合并并复制临时库，保留现场（此时临时目录尚未清理）。
        try:
            evidence_dir.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(db_path) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            target = evidence_dir / f"round-{index}-{uuid.uuid4().hex[:8]}.sqlite3"
            shutil.copy2(db_path, target)
            round_.evidence["copied_db"] = str(target)
        except Exception as exc:  # pragma: no cover - 仅用于失败取证
            round_.evidence["db_copy_error"] = repr(exc)
        write_evidence(evidence_dir, index, round_.evidence)
        raise
    finally:
        server.shutdown()
        thread.join(timeout=2)
        temp.cleanup()


def write_evidence(evidence_dir, index, evidence):
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / f"round-{index}.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="名汐双站发布并发验证（真实 HTTP + 临时库）")
    parser.add_argument("--rounds", type=int, default=3,
                        help="完整场景重复轮数（默认 3，验证可重复性）")
    parser.add_argument("--keep-db", action="store_true",
                        help="把每轮临时库复制到证据目录保留（默认随临时目录清理）")
    parser.add_argument("--evidence-dir", type=Path, default=None,
                        help="证据目录，默认 .nametide/concurrency-evidence-<时间戳>")
    parser.add_argument("--evidence-on-success", action="store_true",
                        help="成功轮次也写出证据 JSON")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("--rounds 必须 >= 1")

    evidence_dir = args.evidence_dir or (
        Path(".nametide") / f"concurrency-evidence-{time.strftime('%Y%m%d-%H%M%S')}")
    print(f"名汐发布并发验证：{args.rounds} 轮，证据目录 {evidence_dir}")
    winners = set()
    started = time.monotonic()
    try:
        for index in range(1, args.rounds + 1):
            evidence = run_round(index, args.keep_db, evidence_dir)
            winners.add(evidence["winner"])
            if args.evidence_on_success:
                write_evidence(evidence_dir, index, evidence)
    except VerificationFailure as exc:
        print("\n验证失败，证据如下：", file=sys.stderr)
        print(str(exc), file=sys.stderr)
        print(f"\n失败证据目录：{evidence_dir.resolve()}", file=sys.stderr)
        print("复跑命令：python3 -m nametide.concurrency "
              f"--rounds 1 --evidence-dir {evidence_dir}", file=sys.stderr)
        return 1
    elapsed = time.monotonic() - started
    print(f"\n全部 {args.rounds} 轮通过，用时 {elapsed:.2f}s；观察到的胜者：{sorted(winners)}")
    print("要点：")
    print("  1. 同代次双站发布恰有一个 200、一个 409，时间线只留胜者两站映像。")
    print("  2. 竞态内回放两站四探针全部 cache=miss、来源站点一致，且与竞态前已提交时间线逐字相同。")
    print("  3. 同步点证据：唯一一次写提交位于第一站读完与第二站开读之间（WAL 快照解释回放）。")
    print("  4. 新请求在发布刻度后看到胜者两站版本；旧代次重试持续 409。")
    print("  5. 正确新代次的部分冲突批次整批回滚，第一站无痕迹、代次不变。")
    if args.evidence_on_success:
        print(f"成功证据已写入：{evidence_dir.resolve()}")
    elif not args.keep_db:
        # 未要求留证且目录为空（失败路径总会写入内容），清理默认空目录。
        with contextlib.suppress(OSError):
            evidence_dir.rmdir()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
