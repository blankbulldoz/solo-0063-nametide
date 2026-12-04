"""Bounded examples through a temporary instance of the public HTTP service."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import time
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .canonical import encode, fingerprint
from .web.paths import EXAMPLES
from .web.server import create_server

BENCH = "benches/tideline"
APEX = "tidal.test."
RING_BENCH = "benches/ringline"


def example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def ask(call, name="www.tidal.test.", *, at=130, station="firth", apex=APEX, kind="A", mode="authority", status=200):
    return call(f"{BENCH}/observe", {"station": station, "at": at, "apex": apex,
                "query": {"name": name, "kind": kind}, "mode": mode}, status).get("response")


def draft(call, version):
    return next(row["identity"] for row in call(BENCH)["images"]
                if row["apex"] == APEX and row["serial"] == version)


def comparison(call):
    return {"station": "shoal", "at": 132, "apex": APEX, "candidate": draft(call, 2),
            "queries": example("probes.json")}


def installation(call):
    bundle = example("tideline.json")
    bundle["name"] = "tide-copy"
    result = call("benches", bundle)
    need(call("benches/tide-copy")["generation"] == 1 and len(result["versions"]) == len(bundle["zones"]), "复制区库失败")
    broken = {**bundle, "name": "tide-broken", "releases": bundle["releases"] + [bundle["releases"][0]]}
    call("benches", broken, 409)
    call("benches/tide-broken", status=404)
    return "独立工作区安装成功，末项冲突时撤销整个导入"


def images(call):
    data = example("tideline.json")["zones"][0]["image"]
    original = call(f"{BENCH}/images", data)
    reordered = {**data, "apex": "TIDAL.TEST", "records": list(reversed(data["records"]))}
    need(call(f"{BENCH}/images", reordered) == original, "规范化版本指纹漂移")
    clash = {**data, "records": data["records"] + [{"owner": "www.tidal.test.", "kind": "A", "ttl": 30,
                                                     "values": ["192.0.2.9"]}]}
    call(f"{BENCH}/images", clash, 400)
    return "等价记录排列指向同一映像，CNAME 所有者冲突被拒绝"


def publication(call):
    before = call(BENCH)
    entry = {"station": "firth", "at": 210, "identity": draft(call, 1)}
    body = {"expected": before["generation"], "releases": [entry, {**entry, "station": "shoal", "at": 128}]}
    call(f"{BENCH}/releases", body, 409)
    need(call(BENCH) == before, "发布批次留下部分写入")
    accepted = {**body, "releases": [entry, {**entry, "station": "shoal", "at": 220}]}
    call(f"{BENCH}/releases", accepted)
    call(f"{BENCH}/releases", accepted, 409)
    need(ask(call, at=219, station="shoal")["serial"] == 0, "提前启用")
    need(ask(call, at=220, station="shoal")["serial"] == 1, "未切换站点版本")
    old = call(f"{BENCH}/images/{entry['identity']}")
    halfway = call(f"{BENCH}/images", {**old, "serial": (1 << 31) + 1})
    call(f"{BENCH}/releases", {"expected": before["generation"] + 1,
         "releases": [{**entry, "at": 230, "identity": halfway["identity"]}]}, 409)
    return "跨零发布、半圈拒绝、整批回滚和站点秒边界可复核"


def authority(call):
    need(ask(call,"new.tidal.test.")["source"] == "*.tidal.test.", "通配来源错误")
    need(ask(call,"dock.tidal.test.")["reason"] == "empty_nonterminal", "空非终端被通配盖过")
    need(ask(call,"g.dock.tidal.test.")["status"] == "nxdomain", "错误回退到祖先通配")
    need(ask(call,"branch.tidal.test.",kind="AAAA")["status"] == "nodata", "缺类型和缺名称混淆")
    need(ask(call,"outside.test.")["status"] == "outside", "越区问题被错误回答")
    return "通配合成、空非终端、缺类型、缺名称和区外结果分离"


def delegation(call):
    lookup = ask(call,"ghost.relay.tidal.test.",at=119)
    need(lookup["referral"]["cut"] == "relay.tidal.test." and len(lookup["referral"]["glue"]) == 1,
         "委派引荐须含域内地址线索")
    need(ask(call,"shadow.names.relay.tidal.test.")["referral"]["cut"] == "relay.tidal.test.", "深层切点错误盖过外层委派")
    need(ask(call,"edge.relay.tidal.test.",apex="relay.tidal.test.",at=119)["status"] == "answer", "直接查询子区失败")
    return "同名父区引荐与子区回答分界；外域 NS 没有附加地址"


def aliases(call):
    hop = ask(call,at=119,mode="chain")
    need(hop["ttl"] == 40 and hop["target"] == "edge.relay.tidal.test.", "正常别名跳转错误")
    need(ask(call,at=132,station="shoal",mode="chain")["status"] == "nxdomain", "新别名未指到未就绪子区")
    need(ask(call,"loop.tidal.test.",mode="chain")["status"] == "alias_loop", "别名环未区分")
    return "跨区别名、安装缺口和环分别可见"


def changes(call):
    data = comparison(call)
    report = call(f"{BENCH}/compare", data)
    observed = {row["change"] for row in report["rows"]}
    need(observed == {"dns", "evidence"} or observed == {"dns", "evidence", "same"}, "答案变化和证据变化未区分")
    data["apex"] = "unknown.test."
    call(f"{BENCH}/compare", data, 400)
    return "同批探针区分可见 DNS 变化与来源证据变化"


def cache(call):
    payload = example("paced.json")
    events = call(f"{BENCH}/replay", payload)["events"]
    need(events[1]["source_station"] == "firth" and events[3]["cache"] == "hit" and events[4]["cache"] == "miss",
         "缓存错过跨站取数来源或到期边界")
    need(events[6]["cache"] == "hit" and events[7]["cache"] == "miss", "NXDOMAIN 未按名称跨类型复用")
    call(f"{BENCH}/replay", {"events": list(reversed(payload["events"]))}, 400)
    return "跨站缓存源、否定缓存类型范围和到期秒均可复核"


def handoff(call):
    data = comparison(call)
    receipt = call(f"{BENCH}/handoffs", data)
    need(call(f"{BENCH}/handoffs/{receipt['digest']}") == receipt, "持久化交接件不能按摘要取回")
    need(call(f"{BENCH}/handoffs", data) == receipt, "等价封存不稳定")
    call(f"{BENCH}/handoffs", {**data, "queries": []}, 400)
    return "等价矩阵封存稳定，可按内容摘要下载"


def verify_handoff(call):
    receipt = call(f"{BENCH}/handoffs", comparison(call))
    result = demo_request(lambda other: other("verify", receipt), seed=False)
    need(result["valid"] and len(result["result"]["rows"]) == len(example("probes.json")), "异库不能独立核验")
    changed = deepcopy(receipt)
    changed["capsule"]["queries"].reverse()
    call("verify", changed, 400)
    changed["digest"] = fingerprint(changed["capsule"])
    call("verify", changed, 400)
    return "空演练库可重算，外层完整性和结果摘要分别校验"


def bootstrap(call):
    bundle = example("ringline.json")
    drill = example("bootstrap-ring.json")
    need(bundle["name"] == "ringline" and len(bundle["zones"]) == 14, "环潮衍生工作区数据缺失")
    need(call("bootstrap-sample")["delegation"] == "relay.tidal.test.", "引导剧本样例接口缺失")
    need(call("ringline-bundle")["name"] == "ringline", "环潮工作区样例接口缺失")
    if any(row["name"] == "ringline" for row in call("benches")["benches"]):
        ring = call(RING_BENCH)
        need(len(ring["images"]) == len(bundle["zones"]), "种子环潮工作区区版本不全")
    else:
        installed = call("benches", bundle)
        need(installed["name"] == "ringline" and installed["generation"] == 1, "环潮衍生工作区安装失败")
    before = call(RING_BENCH)
    started = time.perf_counter()
    report = call(f"{RING_BENCH}/bootstrap", drill)
    elapsed = time.perf_counter() - started
    need(elapsed < 10, f"一百万秒跨度演练耗时过长：{elapsed:.2f}s")
    need(report["span"] == 1_000_000 and report["evaluated_intervals"] == 6,
         "百万秒跨度应按六个事件区间求值")
    expected = [(0, 120, "reachable", None), (120, 140, "blocked", "endpoint_mismatch"),
                (140, 400, "reachable", None), (400, 900000, "blocked", "bootstrap_cycle"),
                (900000, 1000000, "reachable", None)]
    got = [(s["from"], s["to"], s["cold"]["status"], s["cold"]["reason"]) for s in report["segments"]]
    need(got == expected, f"可达时段划分不符：{got}")
    need(report["reachable_ranges"]["cold"] == [[0, 120], [140, 400], [900000, 1000000]],
         "冷启动引荐可达区间错误")
    need(report["reachable_ranges"]["old"] == [[0, 1000000]], "旧引荐持有路径应全程可达")
    need(all(s["old"]["reachable"] for s in report["segments"]), "旧引荐证据线必须在全部时段可走")
    cycle_segment = report["segments"][3]["cold"]
    need(any(step["kind"] == "cycle" and "ring.tidal.test." in step["path"]
             for step in cycle_segment["steps"]), "环上互等的环证据缺失")
    fixed = report["segments"][4]["cold"]
    kinds = [step["kind"] for step in fixed["steps"]]
    need("cycle" in kinds and "address_query" in kinds
         and any(step["kind"] == "endpoint_match" and step["name"] == "ns-indep.ring.tidal.test."
                 and step["ok"] for step in fixed["steps"]),
         "独立路径打通环的证据链缺失")
    need(fixed["matched"]["name"] == "ns-r1.ring.tidal.test." and fixed["matched"]["ip"] == "198.51.100.71",
         "独立路径后应沿已建立权威路径取到环内 NS 地址并匹配子区端点")
    alias = call(f"{RING_BENCH}/bootstrap-drill", drill)
    need([(s["from"], s["to"]) for s in alias["segments"]] == [(0, 120), (120, 140), (140, 400),
                                                               (400, 900000), (900000, 1000000)],
         "bootstrap-drill 动作别名不可用")
    # 边界直接复验：窄窗口与全量分段在边界秒上一致。
    probes = {119: ("reachable", None), 120: ("blocked", "endpoint_mismatch"),
              139: ("blocked", "endpoint_mismatch"), 140: ("reachable", None),
              399: ("reachable", None), 400: ("blocked", "bootstrap_cycle"),
              899999: ("blocked", "bootstrap_cycle"), 900000: ("reachable", None)}
    for at, (status, reason) in probes.items():
        narrow = {**drill, "start": at, "end": at + 1}
        segment = call(f"{RING_BENCH}/bootstrap", narrow)["segments"][0]
        need(segment["cold"]["status"] == status and segment["cold"]["reason"] == reason,
             f"边界 {at} 秒复验应为 {status}/{reason}，实际 {segment['cold']['status']}/{segment['cold']['reason']}")
        need(segment["old"]["reachable"], f"边界 {at} 秒旧引荐路径应仍可走")
    # 旧 NS 与地址按各自 TTL 到期：边界进入分段并改变证据状态。
    ttl_drill = deepcopy(drill)
    ttl_drill.update({"start": 0, "end": 300})
    ttl_drill["old_referral"] = {
        "fetched_at": 0, "cut": "relay.tidal.test.", "ns_ttl": 100,
        "ns": ["ns-a.relay.tidal.test."],
        "addresses": [{"name": "ns-a.relay.tidal.test.", "ip": "198.51.100.53", "ttl": 60}]}
    ttl_report = call(f"{RING_BENCH}/bootstrap", ttl_drill)
    need(60 in ttl_report["boundaries"] and 100 in ttl_report["boundaries"], "旧 TTL 到期边界未入分段")
    by_from = {s["from"]: s for s in ttl_report["segments"]}
    expired_addr = [st for st in by_from[60]["old"]["steps"]
                    if st["kind"] == "cache_address" and st["state"] == "expired"]
    expired_ns = [st for st in by_from[100]["old"]["steps"]
                  if st["kind"] == "cache_ns" and st["state"] == "expired"]
    need(expired_addr and expired_ns and by_from[100]["old"]["mode"] == "fresh_fallback",
         "旧 NS/地址须按各自 TTL 到期并退回新引荐")
    need(by_from[120]["old"]["status"] == "blocked" and by_from[120]["old"]["reason"] == "endpoint_mismatch",
         "旧引荐到期后应与冷启动同样遭遇发布错峰")
    # 只读：演练不改变工作区代次与发布时间线。
    after = call(RING_BENCH)
    need(after["generation"] == before["generation"] and len(after["releases"]) == len(before["releases"]),
         "引导演练不得写入工作区")
    # 输入契约。
    call(f"{RING_BENCH}/bootstrap", {**drill, "station": "ghost"}, 404)
    bad_ip = deepcopy(drill)
    bad_ip["endpoints"] = [dict(drill["endpoints"][0], ns=[
        {"name": "ns-a.relay.tidal.test.", "addresses": ["999.1.1.1"]}])]
    call(f"{RING_BENCH}/bootstrap", bad_ip, 400)
    overlap = deepcopy(drill)
    overlap["endpoints"] = drill["endpoints"][:2] + [{
        "zone": "relay.tidal.test.", "station": "firth", "from": 10, "to": 20,
        "ns": [{"name": "ns-a.relay.tidal.test.", "addresses": ["198.51.100.53"]}]}]
    call(f"{RING_BENCH}/bootstrap", overlap, 400)
    bad_cut = deepcopy(drill)
    bad_cut["old_referral"] = {**drill["old_referral"], "cut": "other.test."}
    call(f"{RING_BENCH}/bootstrap", bad_cut, 400)
    return "百万秒分段、边界复验、旧引荐 TTL、环死锁与独立路径恢复均有证据，演练只读"


WORKFLOWS = dict(setup=installation, images=images, publication=publication, authority=authority,
                 delegation=delegation, aliases=aliases, changes=changes, cache=cache, handoff=handoff,
                 verification=verify_handoff, bootstrap=bootstrap)


def demo_request(action, *, seed=True):
    with TemporaryDirectory() as temp, create_server(Path(temp) / "nametide.db", 0, demo=seed) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        def call(path, data=None, status=200):
            request = Request(f"http://127.0.0.1:{server.server_port}/api/{path}",
                              data=encode(data).encode() if data is not None else None,
                              headers={"Content-Type": "application/json"})
            try:
                response = urlopen(request, timeout=4)
            except HTTPError as exc:
                response = exc
            with response:
                result = json.load(response)
                need(response.code == status, f"{path} 应返回 {status}，收到了 {response.code}：{result}")
                return result
        try:
            return action(call)
        finally:
            server.shutdown()
            thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", choices=["all", *WORKFLOWS], default="all", nargs="?")
    name = parser.parse_args().workflow
    for key, operation in WORKFLOWS.items():
        if name in ("all", key):
            print(f"{key} · {demo_request(operation)}")


if __name__ == "__main__":
    main()
