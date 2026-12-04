"""Bounded examples through a temporary instance of the public HTTP service."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .canonical import encode, fingerprint
from .lab.compare import dns_projection
from .web.paths import EXAMPLES
from .web.server import create_server

BENCH = "benches/tideline"
APEX = "tidal.test."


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


def combo_statuses(report, index):
    return {tuple(answer["status"] for answer in combo["answers"])
            for combo in report["intervals"][index]["combinations"]}


def reverify(call, bench, report):
    count = len(report["probes"])
    for interval in report["intervals"]:
        for combo in interval["combinations"]:
            events = call(f"benches/{bench}/replay", combo["witness"])["events"]
            got = [dns_projection(event["response"]) for event in events[-count:]]
            need(got == combo["answers"], "见证回放与组合答案不符")


def convergence(call):
    apex = "vault.tidal.test."
    edge = [{"name": "edge.vault.tidal.test.", "kind": "A"}, {"name": "edge.vault.tidal.test.", "kind": "AAAA"}]
    plan = {"station": "shoal", "apex": apex, "window": {"start": 150, "end": 260}, "slots": [120],
            "warmup": {"stations": ["shoal"], "probes": edge}, "probes": edge}
    report = call(f"{BENCH}/converge", plan)
    bounds = [(row["start"], row["end"], row["converged"]) for row in report["intervals"]]
    need(bounds == [(150, 154, True), (155, 169, False), (170, 260, True)], "潮线收敛区间边界错误")
    need(combo_statuses(report, 1) == {("answer", "nodata"), ("nxdomain", "nxdomain")},
         "NXDOMAIN 应按名称同时挡住 A 与 AAAA")
    per_probe = [{answer["status"] for answer in probe["answers"]} for probe in report["intervals"][1]["per_probe"]]
    need(per_probe == [{"answer", "nxdomain"}, {"nodata", "nxdomain"}], "各自可能的答案未分别列出")
    reverify(call, "tideline", report)
    call("benches", example("converge.json"))
    logs = [{"name": "logs.vault.tidal.test.", "kind": "A"}, {"name": "logs.vault.tidal.test.", "kind": "AAAA"}]
    filled = {"station": "shoal", "apex": apex, "window": {"start": 155, "end": 260}, "slots": [120],
              "warmup": {"stations": ["shoal"], "probes": logs}, "probes": logs}
    report = call("benches/converge/converge", filled)
    bounds = [(row["start"], row["end"], row["converged"]) for row in report["intervals"]]
    need(bounds == [(155, 169, False), (170, 260, True)], "补齐记录样例区间错误")
    need(combo_statuses(report, 0) == {("answer", "answer"), ("nodata", "answer"), ("answer", "nodata")},
         "NODATA 只应作用于同类型，单时隙拼不出双重否定")
    wider = call("benches/converge/converge", {**filled, "slots": [120, 121]})
    need([(row["start"], row["end"]) for row in wider["intervals"]] == [(155, 169), (170, 170), (171, 260)],
         "双时隙区间边界错误")
    need(("nodata", "nodata") in combo_statuses(wider, 0), "两个时隙应能留下双重否定")
    reverify(call, "converge", report)
    reverify(call, "converge", wider)
    report = call(f"{BENCH}/converge", {**plan, "window": {"start": 0, "end": 100000}})
    work = report["work"]
    need(work["window_seconds"] == 100001 and work["evaluated_seconds"] == 5, "稀疏事件下不应逐秒求值")
    need([(row["start"], row["end"], row["converged"]) for row in report["intervals"]]
         == [(0, 154, True), (155, 169, False), (170, 100000, True)], "十万秒窗口区间不精确")
    reverify(call, "tideline", report)
    call(f"{BENCH}/converge", {**plan, "slots": [130, 120]}, 400)
    call(f"{BENCH}/converge", {**plan, "station": "unknown"}, 400)
    call(f"{BENCH}/converge", {**plan, "window": {"start": 200, "end": 100}}, 400)
    return "可能答案按历史联合枚举，见证可回放复验，十万秒窗口按变化点求值"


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


WORKFLOWS = dict(setup=installation, images=images, publication=publication, authority=authority,
                 delegation=delegation, aliases=aliases, changes=changes, cache=cache, handoff=handoff,
                 verification=verify_handoff, converge=convergence)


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
