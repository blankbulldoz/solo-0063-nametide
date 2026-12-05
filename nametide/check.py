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


def adjustment(call):
    def seal(serial):
        base = call(f"{BENCH}/images/{draft(call, 2)}")
        return call(f"{BENCH}/images", {**base, "serial": serial})["identity"]

    mid, far, alt = seal((1 << 30) - 1), seal(1 << 31), seal(1 << 30)
    first = call(BENCH)
    call(f"{BENCH}/releases", {"expected": first["generation"],
        "releases": [{"station": "shoal", "at": 150, "identity": mid},
                     {"station": "shoal", "at": 200, "identity": far}]})
    listed = call(BENCH)
    need(sorted((row["at"], row["serial"]) for row in listed["releases"]
                if row["station"] == "shoal" and row["apex"] == APEX) ==
         [(0, 0xFFFFFFFF), (130, 0), (150, (1 << 30) - 1), (200, 1 << 31)], "调前时间线不符")

    def body(at, changes, expected=listed["generation"]):
        return {"expected": expected, "at": at, "changes": changes}

    legal = [{"op": "replace", "station": "shoal", "apex": APEX, "at": 130, "identity": draft(call, 1)},
             {"op": "replace", "station": "shoal", "apex": APEX, "at": 150, "identity": alt},
             {"op": "revoke", "station": "shoal", "apex": "relay.tidal.test.", "at": 170}]
    # 撤销中间 150 秒，让 130 秒的 0 与 200 秒的半圈序列相邻。
    blocked = call(f"{BENCH}/preview", body(129, [{"op": "revoke", "station": "shoal", "apex": APEX, "at": 150}]))
    issue = blocked["issues"][0]
    need(not blocked["executable"] and issue["reason"] == "ambiguous"
         and (issue["pair"]["before"]["at"], issue["pair"]["after"]["at"]) == (130, 200),
         "撤销后未指出 130/200 秒的半圈差相邻对")
    need(any(row["at"] == 170 for row in blocked["retained"])
         and any(entry["future"] for entry in blocked["changes"]), "预览未保留其他已约定发布或未来项")
    # 换成 2^30 序列后两项都前进；预览逐项给出前驱、后继与未来。
    fixed = call(f"{BENCH}/preview", body(129, legal))
    need(fixed["executable"] and all(row["status"] == "ok" for row in fixed["changes"]),
         "合法替换后整组仍不可执行")
    need(fixed["changes"][1]["adjacency"]["relation"] == "forward", "替换未重算相邻项")
    need(any(row["at"] == 200 for row in fixed["retained"]), "预览丢失其他已约定发布")
    # 同一替换只在一站成立：firth 的 140 秒换成 relay-old 与前驱相等。
    partial = call(f"{BENCH}/preview", body(129, [
        {"op": "replace", "station": "firth", "apex": "relay.tidal.test.", "at": 140,
         "identity": next(row["identity"] for row in call(BENCH)["images"]
                          if row["apex"] == "relay.tidal.test." and row["serial"] == 80)},
        {"op": "revoke", "station": "shoal", "apex": APEX, "at": 150}]))
    need(not partial["executable"]
         and [(entry["station"], entry["status"]) for entry in partial["changes"]]
         == [("firth", "blocked"), ("shoal", "ok")], "只在一站成立的替换未分别标注")
    need(partial["issues"][0]["station"] == "firth" and partial["issues"][0]["reason"] == "equal",
         "未指明是 firth 的相邻事件导致不可执行")
    # 不可执行的整组、旧代次和跨过生效秒都不改变时间线。
    for rejected in (body(129, [{"op": "revoke", "station": "shoal", "apex": APEX, "at": 150}]),
                     body(129, legal, 1), body(130, legal, listed["generation"])):
        call(f"{BENCH}/adjust", rejected, 409)
        need(call(BENCH) == listed, "失败的调整改变了时间线")
    applied = call(f"{BENCH}/adjust", body(129, legal))
    after = call(BENCH)
    need(applied["generation"] == listed["generation"] + 1, "调整未推进代次")
    shoal_now = sorted((row["at"], row["serial"]) for row in after["releases"]
                       if row["station"] == "shoal" and row["apex"] == APEX)
    need(shoal_now == [(0, 0xFFFFFFFF), (130, 1), (150, 1 << 30), (200, 1 << 31)], "替换后序列不符")
    need(not any(row["at"] == 170 and row["station"] == "shoal" for row in after["releases"]), "撤销项仍在时间线")
    need(ask(call, at=129, station="shoal")["serial"] == 0xFFFFFFFF, "当前演练秒之前的事件被改动")
    need(ask(call, at=130, station="shoal")["serial"] == 1, "替换版本未在生效秒服务")
    need(ask(call, at=170, station="shoal", apex="relay.tidal.test.")["serial"] == 80, "撤销后未回退到前驱")
    need(ask(call, at=120, station="firth")["serial"] == 0, "其他站点已约定发布被改动")
    replayed = call(f"{BENCH}/replay", example("paced.json"))["events"]
    need(replayed[2]["response"]["hops"][0]["serial"] == 1 and replayed[4]["response"]["hops"][0]["serial"] == 1 << 30
         and replayed[4]["cache"] == "miss", "缓存回放未按调整后的未来时间线读取")
    need(all(row["at"] <= 129 for row in fixed["preserved"]), "预览把未到点事件当作已生效")
    # 已生效时点仍能查回同样的区版本：129 秒的探测指向调整前的同一映像。
    settled = next(row for row in listed["releases"]
                   if row["station"] == "shoal" and row["at"] == 0 and row["apex"] == APEX)
    need(ask(call, at=129, station="shoal")["revision"] == settled["identity"], "已生效时点的区版本漂移")
    # 竞争：预览后别人写入新代次，确认仅凭预览代次不能落地。
    raced = call(BENCH)
    call(f"{BENCH}/releases", {"expected": raced["generation"],
        "releases": [{"station": "firth", "at": 240, "identity": draft(call, 4)}]})
    call(f"{BENCH}/adjust", body(129, [{"op": "revoke", "station": "firth", "apex": APEX, "at": 120}], raced["generation"]), 409)
    return ("撤销 150 秒后 130/200 秒成半圈差被预览指明；改用 2^30 序列替换并撤销 170 秒 relay 后"
            f"整组落地，代次 {applied['generation']}，129 秒仍为 FFFFFFFF、130 秒起为 1")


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


WORKFLOWS = dict(setup=installation, images=images, publication=publication, adjustment=adjustment,
                 authority=authority, delegation=delegation, aliases=aliases, changes=changes, cache=cache,
                 handoff=handoff, verification=verify_handoff)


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
