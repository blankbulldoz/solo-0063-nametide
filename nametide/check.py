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


def rehearsal(call):
    listing = call(BENCH)
    ident = {}
    for row in listing["images"]:
        if row["apex"] == "vault.tidal.test." and row["serial"] == 10:
            ident["vault"] = row["identity"]
        if row["apex"] == "tidal.test." and row["serial"] == 0:
            ident["parent"] = row["identity"]
        if row["apex"] == "relay.tidal.test." and row["serial"] == 81:
            ident["relay"] = row["identity"]
    need(len(ident) == 3, "预演需要 vault-new、parent-new、relay-new 三个封存版本")
    before = len(listing["releases"])
    step = {
        "station": "firth",
        "prepare": [100, 105, 110], "prepare_images": [ident["vault"]],
        "repoint": [115, 120, 130], "repoint_images": [ident["parent"]],
        "retire": [150, 160, 170], "retire_images": [ident["relay"]],
    }
    payload = {
        "baseline_at": 0, "apex": APEX,
        "query": {"name": "www.tidal.test.", "kind": "A"},
        "steps": [step, {**step, "station": "shoal"}],
        "prefix": [{"station": "firth", "at": 105, "apex": APEX,
                    "query": {"name": "www.tidal.test.", "kind": "A"}}],
        "reviews": [{"at": 125, "stations": ["firth", "shoal"]},
                    {"at": 145, "stations": ["shoal", "firth"]}],
    }
    report = call(f"{BENCH}/rehearsal", payload)
    need(report["feasible"] and report["read_only"] is True, "排程预演未给出只读可行方案")
    need(len(call(BENCH)["releases"]) == before, "预演写入了发布时间线，违反只读")
    need(all(len({report["assignments"][s]["prepare"],
                  report["assignments"][s]["repoint"],
                  report["assignments"][s]["retire"]}) == 3
             for s in ("firth", "shoal")), "同一站点出现同秒多项操作")
    # 同秒到期沿用名汐规则：错误载荷（同站同秒两项）应被拒绝。
    clash = deepcopy(payload)
    clash["steps"][0]["retire"] = [115]
    call(f"{BENCH}/rehearsal", clash, 400)
    # 缓存尾巴撞退场的不可排输入：必须返回 cache_tail 证据而非强行排出。
    # 潮线链 TTL=40，前缀 105 秒取旧 → 145 秒到期；130 秒复查仍在尾巴内，
    # 而两站可选退场 122/126 都早于复查，任何排程都会命中已退场地址。
    unsat = deepcopy(payload)
    unsat["prefix"] = [{"station": "firth", "at": 105, "apex": APEX,
                        "query": {"name": "www.tidal.test.", "kind": "A"}}]
    unsat["reviews"] = [{"at": 130, "stations": ["firth", "shoal"]}]
    for entry in unsat["steps"]:
        entry["prepare"] = [100, 108]
        entry["repoint"] = [112, 116]
        entry["retire"] = [122, 126]
    bad = call(f"{BENCH}/rehearsal", unsat)
    need(bad["feasible"] is False and
         any(item.get("scope") == "cache_tail" for item in bad["blockers"]),
         "缓存尾巴不可排场景未给出可检查证据")
    return "只读预演给出最优排程与每站观察，同秒冲突被拒，不可排时给出缓存尾巴证据"


WORKFLOWS = dict(setup=installation, images=images, publication=publication, authority=authority,
                 delegation=delegation, aliases=aliases, changes=changes, cache=cache, handoff=handoff,
                 verification=verify_handoff, rehearsal=rehearsal)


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
