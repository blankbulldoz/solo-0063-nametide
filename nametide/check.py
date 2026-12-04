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
    payload = example("segmented.json")
    events = call(f"{BENCH}/replay", payload)["events"]

    def find(at, name):
        return next(event for event in events if event["at"] == at and event["query"]["name"] == name)

    def segment(event, name):
        return next(item for item in event["segments"] if item["hop"]["question"]["name"] == name)

    first = find(100, "www.tidal.test.")
    need(first["cache"] == "miss"
         and [item["cache"] for item in first["segments"]] == ["miss", "miss"],
         "首个链的每一跳都应新取")
    # A second alias chain stitches its fresh first hop onto the cached endpoint.
    joined = find(100, "turn.tidal.test.")
    need(joined["cache"] == "partial"
         and segment(joined, "turn.tidal.test.")["cache"] == "miss"
         and segment(joined, "edge.relay.tidal.test.")["cache"] == "hit",
         "同一回答应拼接新取别名与已缓存终点")
    need(find(110, "turn.tidal.test.")["cache"] == "hit", "整条链仍有效时应整链命中")
    # At the alias expiry second only the missing hop is refetched; the endpoint keeps serving.
    retargeted = find(125, "turn.tidal.test.")
    need(retargeted["cache"] == "miss"
         and [hop["question"]["name"] for hop in retargeted["response"]["hops"]]
         == ["turn.tidal.test.", "edge.vault.tidal.test."], "别名到期重取后应跟随改指目标")
    need(find(131, "turn.tidal.test.")["cache"] == "hit", "改指后新链整体仍在有效期内")
    # After retarget the old endpoint is absent from the new path but remains usable directly.
    still_old = find(132, "www.tidal.test.")
    need(still_old["cache"] == "hit"
         and [hop["question"]["name"] for hop in still_old["response"]["hops"]][-1]
         == "edge.relay.tidal.test.", "未到期的旧别名链应继续走旧终点")
    old_endpoint = find(132, "edge.relay.tidal.test.")
    need(old_endpoint["cache"] == "hit" and old_endpoint["source_station"] == "firth",
         "改指后旧终点缓存仍可由直接查询使用")
    refreshed_endpoint = find(140, "edge.relay.tidal.test.")
    need(refreshed_endpoint["cache"] == "miss"
         and refreshed_endpoint["response"]["status"] == "nodata",
         "旧终点到期后直接查询应在截止秒重新取数")
    # A request from another station reuses cached hops and preserves each hop's source station.
    cross = find(141, "www.tidal.test.")
    need(cross["station"] == "shoal" and cross["cache"] == "hit"
         and {item["source_station"] for item in cross["segments"]} == {"firth"},
         "跨站请求应沿用缓存跳并保留其原始源站点")
    # The edge.relay refetch at 140 came from firth; later shoal walks keep that provenance on the hop.
    carried = find(150, "www.tidal.test.")
    need(segment(carried, "edge.relay.tidal.test.")["source_station"] == "firth",
         "缓存跳的源站点不应被请求站点覆盖")
    # NXDOMAIN is reusable for another type of the same name; NODATA stays type-scoped.
    need(find(151, "gap.vault.tidal.test.")["response"]["status"] == "nxdomain",
         "缺名称应返回 NXDOMAIN")
    need(find(154, "gap.vault.tidal.test.")["segments"][0]["cache"] == "hit",
         "NXDOMAIN 应可用于同名其他类型")
    need(find(152, "branch.tidal.test.")["response"]["status"] == "nodata",
         "现有名称缺类型应返回 NODATA")
    txt = find(153, "branch.tidal.test.")
    need(txt["segments"][0]["cache"] == "miss" and txt["response"]["status"] == "answer",
         "NODATA 不应复用到其他类型，别名本身也不应被当作不存在")
    # Negative cache lives until the expiry second (half-open), then refetches.
    need(find(197, "branch.tidal.test.")["segments"][0]["cache"] == "miss",
         "NODATA 到达截止秒应重新取数")
    need(find(191, "gap.vault.tidal.test.")["segments"][0]["cache"] == "hit", "到期前否定缓存仍应命中")
    need(find(201, "gap.vault.tidal.test.")["segments"][0]["cache"] == "miss",
         "NXDOMAIN 到期秒为半开区间，应重新取数")
    # Once the new zone is ready, the endpoint is reachable and its cached answer is reused.
    ready = find(191, "edge.vault.tidal.test.")
    need(ready["response"]["status"] == "answer" and find(192, "edge.vault.tidal.test.")["cache"] == "hit",
         "就绪终点应能直接查询并被缓存复用")
    full = find(220, "www.tidal.test.")
    need(full["cache"] == "miss" and full["response"]["target"] == "edge.vault.tidal.test.",
         "旧链全部到期后应整体重取并切换到新终点")
    need(find(231, "turn.tidal.test.")["cache"] == "partial",
         "后到的别名应复用刚缓存的新终点")
    # Every segment carries source station, fetch second, hit state and validity window.
    for event in events:
        for item in event["segments"]:
            need(set(item) >= {"cache", "fetched_at", "source_station", "expires_at", "hop"},
                 "每一跳须展示来源站点、取数秒、命中情况和有效期")

    # The legacy whole-path example still replays under per-hop freshness semantics.
    paced = example("paced.json")
    legacy = call(f"{BENCH}/replay", paced)["events"]
    need(legacy[6]["cache"] == "hit" and legacy[7]["cache"] == "miss",
         "NXDOMAIN 未按名称跨类型复用或半开到期失效")
    call(f"{BENCH}/replay", {"events": list(reversed(paced["events"]))}, 400)
    return "逐跳缓存、改指终点切换、否定缓存类型范围和到期秒均可复核"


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


WORKFLOWS = dict(setup=installation, images=images, publication=publication, authority=authority,
                 delegation=delegation, aliases=aliases, changes=changes, cache=cache, handoff=handoff,
                 verification=verify_handoff)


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
