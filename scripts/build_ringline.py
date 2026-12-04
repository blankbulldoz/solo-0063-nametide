#!/usr/bin/env python3
"""从 examples/tideline.json 派生「环潮」工作区与委派引导演练剧本。

产物：
  examples/ringline.json        潮线的衍生工作区（环上互等 + 独立路径版本）
  examples/bootstrap-ring.json  委派引导演练请求体（POST /api/benches/ringline/bootstrap）

运行：python3 scripts/build_ringline.py
"""
import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def load_tideline():
    return json.loads((EXAMPLES / "tideline.json").read_text(encoding="utf-8"))


def zone_image(bundle, label):
    return next(z["image"] for z in bundle["zones"] if z["version"] == label)


def rrset(image, owner, kind):
    return next(r for r in image["records"] if r["owner"] == owner and r["kind"] == kind)


def set_values(record, values):
    record["values"] = list(values)


def build_ringline(bundle):
    parent_new = copy.deepcopy(zone_image(bundle, "parent-new"))
    ring_parent = copy.deepcopy(parent_new)
    set_values(rrset(ring_parent, "relay.tidal.test.", "NS"),
               ["ns-r1.ring.tidal.test.", "ns-r2.ring.tidal.test."])
    ring_parent["records"].append({"owner": "ring.tidal.test.", "kind": "NS", "ttl": 150,
                                   "values": ["ns-d1.relay.tidal.test.", "ns-d2.relay.tidal.test."]})
    ring_parent["records"].append({"owner": "ns-indep.ring.tidal.test.", "kind": "A", "ttl": 120,
                                   "values": ["198.51.100.77"]})
    ring_parent["serial"] = 5

    ring_fixed = copy.deepcopy(ring_parent)
    set_values(rrset(ring_fixed, "ring.tidal.test.", "NS"),
               ["ns-indep.ring.tidal.test.", "ns-d1.relay.tidal.test.", "ns-d2.relay.tidal.test."])
    ring_fixed["serial"] = 6

    ring_base = {
        "apex": "ring.tidal.test.", "serial": 1, "soa_ttl": 180, "negative_minimum": 70,
        "records": [
            {"owner": "ring.tidal.test.", "kind": "NS", "ttl": 150,
             "values": ["ns-r1.ring.tidal.test.", "ns-r2.ring.tidal.test."]},
            {"owner": "ns-r1.ring.tidal.test.", "kind": "A", "ttl": 120,
             "values": ["198.51.100.71"]},
            {"owner": "ns-r2.ring.tidal.test.", "kind": "A", "ttl": 120,
             "values": ["198.51.100.72"]},
            {"owner": "ns-indep.ring.tidal.test.", "kind": "A", "ttl": 120,
             "values": ["198.51.100.77"]},
            {"owner": "marker.ring.tidal.test.", "kind": "TXT", "ttl": 60,
             "values": ["ring bootstrap ring"]},
        ],
    }

    relay_ring = copy.deepcopy(zone_image(bundle, "relay-new"))
    relay_ring["serial"] = 82
    set_values(rrset(relay_ring, "relay.tidal.test.", "NS"),
               ["ns-d1.relay.tidal.test.", "ns-d2.relay.tidal.test."])
    relay_ring["records"].append({"owner": "ns-d1.relay.tidal.test.", "kind": "A", "ttl": 120,
                                  "values": ["198.51.100.61"]})
    relay_ring["records"].append({"owner": "ns-d2.relay.tidal.test.", "kind": "A", "ttl": 120,
                                  "values": ["198.51.100.62"]})

    ringline = copy.deepcopy(bundle)
    ringline["name"] = "ringline"
    ringline["title"] = "环潮 · 委派引导衍生工作区"
    ringline["zones"].extend([
        {"version": "ring-parent", "image": ring_parent},
        {"version": "ring-fixed", "image": ring_fixed},
        {"version": "ring-base", "image": ring_base},
        {"version": "relay-ring", "image": relay_ring},
    ])
    ringline["releases"].extend([
        {"station": "firth", "at": 0, "version": "ring-base"},
        {"station": "firth", "at": 400, "version": "ring-parent"},
        {"station": "firth", "at": 400, "version": "relay-ring"},
        {"station": "firth", "at": 900000, "version": "ring-fixed"},
        {"station": "shoal", "at": 0, "version": "ring-base"},
        {"station": "shoal", "at": 420, "version": "ring-parent"},
        {"station": "shoal", "at": 430, "version": "relay-ring"},
        {"station": "shoal", "at": 900500, "version": "ring-fixed"},
    ])
    return ringline


def build_drill():
    return {
        "parent": "tidal.test.",
        "delegation": "relay.tidal.test.",
        "station": "firth",
        "start": 0,
        "end": 1000000,
        "parent_address": "192.0.2.53",
        "endpoints": [
            {"zone": "relay.tidal.test.", "station": "firth", "from": 0, "to": 140,
             "ns": [{"name": "ns-a.relay.tidal.test.", "addresses": ["198.51.100.53"]}]},
            {"zone": "relay.tidal.test.", "station": "firth", "from": 140, "to": 400,
             "ns": [
                 {"name": "ns-b.relay.tidal.test.", "addresses": ["198.51.100.54"]},
                 {"name": "ns-a.relay.tidal.test.", "addresses": ["198.51.100.53"]},
             ]},
            {"zone": "relay.tidal.test.", "station": "firth", "from": 400, "to": 900000,
             "ns": [
                 {"name": "ns-a.relay.tidal.test.", "addresses": ["198.51.100.53"]},
                 {"name": "ns-r1.ring.tidal.test.", "addresses": ["198.51.100.71"]},
                 {"name": "ns-r2.ring.tidal.test.", "addresses": ["198.51.100.72"]},
             ]},
            {"zone": "relay.tidal.test.", "station": "firth", "from": 900000, "to": 1000000,
             "ns": [
                 {"name": "ns-a.relay.tidal.test.", "addresses": ["198.51.100.53"]},
                 {"name": "ns-r1.ring.tidal.test.", "addresses": ["198.51.100.71"]},
                 {"name": "ns-r2.ring.tidal.test.", "addresses": ["198.51.100.72"]},
             ]},
            {"zone": "ring.tidal.test.", "station": "firth", "from": 0, "to": 900000,
             "ns": [
                 {"name": "ns-d1.relay.tidal.test.", "addresses": ["198.51.100.61"]},
                 {"name": "ns-d2.relay.tidal.test.", "addresses": ["198.51.100.62"]},
             ]},
            {"zone": "ring.tidal.test.", "station": "firth", "from": 900000, "to": 1000000,
             "ns": [
                 {"name": "ns-indep.ring.tidal.test.", "addresses": ["198.51.100.77"]},
                 {"name": "ns-d1.relay.tidal.test.", "addresses": ["198.51.100.61"]},
                 {"name": "ns-d2.relay.tidal.test.", "addresses": ["198.51.100.62"]},
             ]},
        ],
        "old_referral": {
            "fetched_at": 0,
            "cut": "relay.tidal.test.",
            "ns_ttl": 1000000,
            "ns": ["ns-a.relay.tidal.test."],
            "addresses": [
                {"name": "ns-a.relay.tidal.test.", "ip": "198.51.100.53", "ttl": 1000000},
            ],
        },
    }


def main():
    bundle = load_tideline()
    ringline = build_ringline(bundle)
    (EXAMPLES / "ringline.json").write_text(
        json.dumps(ringline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    drill = build_drill()
    (EXAMPLES / "bootstrap-ring.json").write_text(
        json.dumps(drill, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {EXAMPLES/'ringline.json'} ({len(ringline['zones'])} zones, "
          f"{len(ringline['releases'])} releases)")
    print(f"wrote {EXAMPLES/'bootstrap-ring.json'} ({len(drill['endpoints'])} endpoint segments)")


if __name__ == "__main__":
    main()
