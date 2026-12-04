#!/usr/bin/env python3
"""排程预演的可复算演示与规模验证（只读，不落任何发布）。

用法：
    python3 -m tools.rehearsal_demo tideline
    python3 -m tools.rehearsal_demo variant
    python3 -m tools.rehearsal_demo unsat
    python3 -m tools.rehearsal_demo scale12
    python3 -m tools.rehearsal_demo all

所有演练都在临时 SQLite 与回环 HTTP 实例上进行，结束即销毁；
调用的是真实业务入口 POST /api/benches/{bench}/rehearsal，不写入发布时间线。
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nametide.canonical import encode
from nametide.web.paths import EXAMPLES
from nametide.web.server import create_server

REHEARSAL_EXAMPLES = EXAMPLES / "rehearsal"


def load(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def load_rehearsal(name):
    return json.loads((REHEARSAL_EXAMPLES / name).read_text(encoding="utf-8"))


class Http:
    def __init__(self, server):
        self.port = server.server_port

    def post(self, path, data):
        request = Request(f"http://127.0.0.1:{self.port}/api/{path}",
                          data=encode(data).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=60) as resp:
                return resp.status, json.load(resp)
        except HTTPError as exc:
            return exc.code, json.load(exc)

    def get(self, path):
        with urlopen(f"http://127.0.0.1:{self.port}/api/{path}", timeout=60) as resp:
            return json.load(resp)


def install_bundle(http, bundle):
    status, body = http.post("benches", bundle)
    assert status == 200, (status, body)
    return body


def print_header(title):
    print("\n" + "=" * 74)
    print(title)
    print("=" * 74)


def show_report(report):
    if not report["feasible"]:
        print("结论：无合法排程。阻塞证据：")
        for blocker in report["blockers"]:
            print("  -", json.dumps(blocker, ensure_ascii=False))
        _show_greedy(report.get("greedy"))
        print("搜索统计：", report["stats"])
        return
    obj = report["objectives"]
    print(f"结论：可排。最晚父区改指={obj['last_repoint']}s，"
          f"两代并存总时长={obj['coexistence_total']}s，刻度元组={obj['flat_ticks']}")
    print("\n最优性证明：")
    for line in report["proof"]["stages"]:
        print("  *", line)
    print("\n选定时间线（按秒）：")
    for step in report["timeline"]:
        print(f"  t={step['at']:>4}  {step['station']:<8} {step['phase_text']:<6}"
              f"（{step['apex']:<18} serial={step['serial']:<3} {step['identity'][:12]}…）")
    print("\n各站关键观察（权威新查询）：")
    for station, rows in report["station_observations"].items():
        print(f"  [{station}]")
        for row in rows:
            print(f"    t={row['at']:>4} {row['status']:<8} ttl={row['ttl']:<4} "
                  f"地址={row['addresses']} 在服={row['live']}")
    print("\n观察者复查展开（覆盖每个复查的全部允许站点顺序）：")
    for trace in report["observer_trace"]:
        print("  ", json.dumps(trace, ensure_ascii=False))
    print("搜索统计：", report["stats"])
    _show_greedy(report.get("greedy"))


def _show_greedy(greedy):
    if not greedy:
        return
    print("\n逐站最早改指的贪心方案：")
    if greedy["feasible"]:
        print("  该输入下贪心恰好可行：", greedy["objectives"])
    else:
        print("  贪心违反同一观察者跨站取数条件！")
        print("   中断点：", greedy["breach"]["code"], "—", greedy["breach"]["detail"])
    print("  贪心选点：", json.dumps(greedy["assignments"], ensure_ascii=False))


def resolve_payload(http, bench, raw, versions):
    """把示例里的版本标签解析成已封存区版本指纹。"""
    payload = {key: value for key, value in raw.items() if not key.startswith("_")}
    for step in payload["steps"]:
        for phase in ("prepare", "repoint", "retire"):
            labels = step.pop(phase + "_versions")
            step[phase + "_images"] = [versions[label] for label in labels]
    return payload


# --------------------------------------------------------------------------- #
# 场景一：潮线
# --------------------------------------------------------------------------- #

def run_tideline(http):
    print_header("场景一：潮线 www.tidal.test. relay → vault（沿用封存版本，只读预演）")
    info = install_bundle(http, load("tideline.json"))
    raw = load_rehearsal("tideline-rehearsal.json")
    payload = resolve_payload(http, info["name"], raw, info["versions"])
    status, report = http.post(f"benches/{info['name']}/rehearsal", payload)
    assert status == 200, (status, report)
    show_report(report)
    assert report["feasible"]
    assert report["read_only"] is True
    return report


# --------------------------------------------------------------------------- #
# 场景二：可导入小变体（贪心陷阱）
# --------------------------------------------------------------------------- #

def run_variant(http):
    print_header("场景二：可导入小变体——逐站最早改指违反跨站观察者条件")
    bundle = load_rehearsal("tide-variant.json")
    info = install_bundle(http, bundle)
    raw = load_rehearsal("variant-rehearsal.json")
    payload = resolve_payload(http, info["name"], raw, info["versions"])
    status, report = http.post(f"benches/{info['name']}/rehearsal", payload)
    assert status == 200, (status, report)
    show_report(report)
    assert report["greedy"]["feasible"] is False, "小变体必须能演示贪心失败"
    assert report["feasible"] is True, "但穷尽搜索应找到可行方案"
    return report


# --------------------------------------------------------------------------- #
# 场景三：不可排（缓存尾巴冲突）
# --------------------------------------------------------------------------- #

def run_unsat(http):
    print_header("场景三：不可排——缓存尾巴与退场刻度冲突的证据")
    bundle = load_rehearsal("tide-unsat.json")
    info = install_bundle(http, bundle)
    raw = load_rehearsal("unsat-rehearsal.json")
    payload = resolve_payload(http, info["name"], raw, info["versions"])
    status, report = http.post(f"benches/{info['name']}/rehearsal", payload)
    assert status == 200, (status, report)
    assert report["feasible"] is False, "该输入必须判定为不可排"
    print("结论：无合法排程。阻塞证据：")
    for blocker in report["blockers"]:
        for key, value in blocker.items():
            print(f"  {key:<34}: {json.dumps(value, ensure_ascii=False)}")
        print("  " + "-" * 60)
    print("贪心方案同样中断：", report["greedy"]["breach"]["code"],
          "—", report["greedy"]["breach"]["detail"])
    print("搜索统计：", report["stats"])
    return report


# --------------------------------------------------------------------------- #
# 场景四：12 站、每项最多 8 个可选时刻
# --------------------------------------------------------------------------- #

def _zone(apex, parent_serial, cname, relay_edge, vault_edge):
    parent = {"apex": apex, "serial": parent_serial, "soa_ttl": 180, "negative_minimum": 60,
              "records": [
                  {"owner": apex, "kind": "NS", "ttl": 240, "values": [f"ns.{apex}"]},
                  {"owner": f"ns.{apex}", "kind": "A", "ttl": 240, "values": ["192.0.2.53"]},
                  {"owner": f"www.{apex}", "kind": "CNAME", "ttl": 120, "values": [cname]}]}
    relay = {"apex": f"relay.{apex}", "serial": 1 if relay_edge else 2,
             "soa_ttl": 180, "negative_minimum": 50,
             "records": [
                 {"owner": f"relay.{apex}", "kind": "NS", "ttl": 60,
                  "values": [f"ns.relay.{apex}"]},
                 {"owner": f"ns.relay.{apex}", "kind": "A", "ttl": 60,
                  "values": ["198.51.100.53"]}]}
    if relay_edge:
        relay["records"].append({"owner": f"edge.relay.{apex}", "kind": "A", "ttl": 40,
                                 "values": ["198.51.100.10"]})
    vault = {"apex": f"vault.{apex}", "serial": 2 if vault_edge else 1,
             "soa_ttl": 180, "negative_minimum": 50,
             "records": [
                 {"owner": f"vault.{apex}", "kind": "NS", "ttl": 60,
                  "values": [f"ns.vault.{apex}"]},
                 {"owner": f"ns.vault.{apex}", "kind": "A", "ttl": 60,
                  "values": ["203.0.113.53"]}]}
    if vault_edge:
        vault["records"].append({"owner": f"edge.vault.{apex}", "kind": "A", "ttl": 40,
                                 "values": ["203.0.113.20"]})
    return parent, relay, vault


def build_scale_bundle(n):
    stations = [f"st{index:02d}" for index in range(n)]
    parent_old, relay_old, vault_old = _zone("scale.test.", 1,
                                             "edge.relay.scale.test.", True, False)
    parent_new, relay_new, vault_new = _zone("scale.test.", 2,
                                             "edge.vault.scale.test.", False, True)
    zones = [
        {"version": "parent-old", "image": parent_old},
        {"version": "parent-new", "image": parent_new},
        {"version": "relay-old", "image": relay_old},
        {"version": "relay-new", "image": relay_new},
        {"version": "vault-old", "image": vault_old},
        {"version": "vault-new", "image": vault_new},
    ]
    releases = [{"station": station, "at": 0, "version": label}
                for station in stations
                for label in ("parent-old", "relay-old", "vault-old")]
    return {"name": "scale12", "title": "12 站规模验证", "stations": stations,
            "zones": zones, "releases": releases}


def run_scale12(http):
    print_header("场景三：12 站、每项最多 8 个可选时刻的规模验证")
    bundle = build_scale_bundle(12)
    info = install_bundle(http, bundle)
    versions, stations = info["versions"], bundle["stations"]
    base = 100
    steps = []
    for index, station in enumerate(stations):
        shift = index * 2
        steps.append({
            "station": station,
            "prepare": [base + shift + k * 3 for k in range(8)],
            "prepare_images": [versions["vault-new"]],
            "repoint": [base + 30 + shift + k * 3 for k in range(8)],
            "repoint_images": [versions["parent-new"]],
            "retire": [base + 70 + shift + k * 3 for k in range(8)],
            "retire_images": [versions["relay-new"]],
        })
    payload = {
        "baseline_at": 0,
        "apex": "scale.test.",
        "query": {"name": "www.scale.test.", "kind": "A"},
        "steps": steps,
        "prefix": [
            {"station": stations[0], "at": base + 1, "apex": "scale.test.",
             "query": {"name": "www.scale.test.", "kind": "A"}},
        ],
        "reviews": [
            {"at": base + 40, "stations": stations[:6]},
            {"at": base + 90, "stations": stations[6:]},
            {"at": base + 130, "stations": stations},
        ],
    }
    status, report = http.post(f"benches/{info['name']}/rehearsal", payload)
    assert status == 200, (status, report)
    if report["feasible"]:
        print(f"结论：可排。最晚改指={report['objectives']['last_repoint']}s，"
              f"并存总时长={report['objectives']['coexistence_total']}s")
        for line in report["proof"]["stages"]:
            print("  *", line)
        print("时间线条数：", len(report["timeline"]), "（12 站 × 3 项）")
    else:
        print("结论：不可排，阻塞证据：")
        for blocker in report["blockers"][:10]:
            print("  -", json.dumps(blocker, ensure_ascii=False))
    print("搜索统计：", report["stats"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene",
                        choices=["tideline", "variant", "unsat", "scale12", "all"])
    target = parser.parse_args().scene
    with tempfile.TemporaryDirectory() as temp:
        server = create_server(Path(temp) / "demo.db", 0, demo=False)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        http = Http(server)
        try:
            if target in ("tideline", "all"):
                run_tideline(http)
            if target in ("variant", "all"):
                run_variant(http)
            if target in ("unsat", "all"):
                run_unsat(http)
            if target in ("scale12", "all"):
                run_scale12(http)
        finally:
            server.shutdown()
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
