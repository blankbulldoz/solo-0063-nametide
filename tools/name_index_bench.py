#!/usr/bin/env python3
"""Name-index strategy measurements for the Nametide index refactor review.

The repository's own index/answer code is used wherever possible:

  S1 rebuild  -> nametide.zone.index.ZoneIndex.build(image)   (the shipped design)
  S2 shared  -> persistent path-copy NameTree with shared nodes/payloads
  S3 mutable -> one in-place MutableTree updated per change

Every strategy answers through the *real* nametide.authority.lookup.lookup()
by exposing the same small interface ZoneIndex exposes (apex / existing /
records / encloser / delegation), so differential checks compare the actual
answer pipeline rather than a re-implementation of DNS semantics.

Usage:
  python3 tools/name_index_bench.py            # full run, writes results
  python3 tools/name_index_bench.py --quick   # smaller/faster pass
  python3 tools/name_index_bench.py rss-worker <scenario>   # internal child

Only the Python standard library plus the nametide package are used.
"""
from __future__ import annotations

import json
import os
import random
import resource
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nametide.canonical import encode, fingerprint  # noqa: E402
from nametide.authority.lookup import lookup  # noqa: E402
from nametide.authority.query import Question  # noqa: E402
from nametide.authority.lens import AuthorityLens  # noqa: E402
from nametide.zone.image import ZoneImage, read_image  # noqa: E402
from nametide.zone.records import RRSet  # noqa: E402
from nametide.zone.index import ZoneIndex  # noqa: E402
from nametide.zone.names import ancestors  # noqa: E402
from nametide.store.database import Database  # noqa: E402
from nametide.store.archive import save_image  # noqa: E402
from nametide.store.view import at_station  # noqa: E402
from nametide.lab.install import install  # noqa: E402
from nametide.lab.receipt import verify as receipt_verify  # noqa: E402
from nametide.web.server import create_server  # noqa: E402
import nametide.zone.image as image_mod  # noqa: E402

BENCH = "bench-scale"
STATION = "s1"
MB = 1024 * 1024


# ---------------------------------------------------------------------------
# Admission-cap accommodation
# ---------------------------------------------------------------------------
# The shipped read_image() admits at most 2000 RRsets per image and the HTTP
# layer at most 8 MiB per request.  The requested tiers (20k / 200k RRsets)
# are therefore beyond the *admission contract*, not beyond the index code.
# The measurement harness raises only the record-count gate so the real view,
# compare and verify call paths can be exercised at target scale; the report
# treats raising these constants as a required companion change.
def patch_record_cap():
    image_mod.sequence = lambda value, limit, label: value  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Synthetic zones at the two target scales
# ---------------------------------------------------------------------------
def make_zone(n_rrsets: int, apex: str = "z0.example.", seed: int = 7,
               shards: int | None = None) -> tuple[ZoneImage, int]:
    rnd = random.Random(seed)
    recs: list[RRSet] = []

    def add(owner: str, kind: str, ttl: int, values: tuple[str, ...]):
        recs.append(RRSet(owner=owner, kind=kind, ttl=ttl, values=tuple(values)))

    # Apex NS (required) + in-zone glue.
    add(apex, "NS", 240, (f"ns1.{apex}",))
    add(f"ns1.{apex}", "A", 240, ("192.0.2.53",))
    # One delegation cut with in-cut glue and one external NS target.
    add(f"cut1.{apex}", "NS", 150, (f"ns-cut.cut1.{apex}", "ns-external.partner.test."))
    add(f"ns-cut.cut1.{apex}", "A", 120, ("198.51.100.7",))
    # An ancestor wildcard whose synthesis source lives at *.wild.<apex>.
    add(f"*.wild.{apex}", "A", 60, ("198.0.2.10",))

    fixed = len(recs)
    hosts = max(0, n_rrsets - fixed)
    if shards is None:
        shards = max(1, min(2000, max(1, hosts // 100)))
    for h in range(hosts):
        s = h % shards
        owner = f"h{h:06d}.s{s:04d}.{apex}"
        ip = f"10.{(h >> 16) & 255}.{(h >> 8) & 255}.{h & 255}"
        add(owner, "A", 300, (ip,))
    rnd.shuffle(recs)
    recs.sort(key=lambda r: (r.owner, r.kind))
    image = ZoneImage(apex=apex, serial=1, soa_ttl=3600, negative_minimum=300,
                      records=tuple(recs))
    return image, shards


def make_edits(base: ZoneImage, delta: int, seed: int) -> list[tuple[str, str, RRSet | None]]:
    """<=delta RRset changes: removals, value replacements, new owners."""
    rnd = random.Random(seed)
    hosts = [r for r in base.records if r.kind == "A" and r.owner.startswith("h")]
    ops: list[tuple[str, str, RRSet | None]] = []
    new_count = 0
    for i in range(delta):
        roll = rnd.random()
        if roll < 0.45 and hosts:
            victim = rnd.choice(hosts)
            ops.append((victim.owner, "A", None))
        elif roll < 0.75 and hosts:
            victim = rnd.choice(hosts)
            h = rnd.randrange(1 << 24)
            ops.append((victim.owner, "A", RRSet(
                victim.owner, "A", 300,
                (f"172.{(h >> 16) & 255}.{(h >> 8) & 255}.{h & 255}",))))
        else:
            s = rnd.randrange(2000)
            owner = f"new{new_count:04d}.s{s:04d}.{base.apex}"
            new_count += 1
            ops.append((owner, "A", RRSet(owner, "A", 300,
                                          (f"192.0.2.{(i % 250) + 1}",))))
    return ops


def apply_ops_to_image(base: ZoneImage, ops, serial: int) -> ZoneImage:
    table: dict[tuple[str, str], RRSet] = {(r.owner, r.kind): r for r in base.records}
    for owner, kind, rr in ops:
        if rr is None:
            table.pop((owner, kind), None)
        else:
            table[(owner, kind)] = rr
    records = tuple(sorted(table.values(), key=lambda r: (r.owner, r.kind)))
    return ZoneImage(base.apex, serial, base.soa_ttl, base.negative_minimum, records)


def roundtrip_image(image: ZoneImage) -> ZoneImage:
    """Parse a fresh independent object graph through the real read_image."""
    return read_image(json.loads(encode(image.json())))


# ---------------------------------------------------------------------------
# S2: persistent path-copy name tree with structural sharing
# ---------------------------------------------------------------------------
class TNode:
    __slots__ = ("children", "payload", "cut")

    def __init__(self):
        self.children: dict[str, "TNode"] | None = None
        self.payload: dict[str, RRSet] | None = None
        self.cut: bool = False


def path_labels(owner: str, apex: str) -> list[str]:
    head = owner[: -len(apex)] if owner.endswith(apex) else owner
    return [label for label in head.rstrip(".").split(".") if label][::-1]


class ExistingView:
    __slots__ = ("idx",)

    def __init__(self, idx: "TreeIndex"):
        self.idx = idx

    def __contains__(self, name):
        return self.idx.node(name) is not None


class RecordsView:
    __slots__ = ("idx",)

    def __init__(self, idx: "TreeIndex"):
        self.idx = idx

    def _payload(self, owner):
        node = self.idx.node(owner)
        return node.payload if node is not None and node.payload is not None else None

    def get(self, owner, default=None):
        payload = self._payload(owner)
        return payload if payload is not None else default

    def __contains__(self, owner):
        return self._payload(owner) is not None

    def __getitem__(self, owner):
        payload = self._payload(owner)
        if payload is None:
            raise KeyError(owner)
        return payload


class TreeIndex:
    """Drop-in compatible with ZoneIndex for lookup()/referral()."""

    def __init__(self, apex: str, root: TNode):
        self.apex = apex
        self.root = root
        self.existing = ExistingView(self)
        self.records = RecordsView(self)

    def node(self, owner: str) -> TNode | None:
        node = self.root
        for label in path_labels(owner, self.apex):
            if node.children is None:
                return None
            node = node.children.get(label)
            if node is None:
                return None
        return node

    def encloser(self, owner: str) -> str:
        for parent in ancestors(owner, self.apex):
            if self.node(parent) is not None:
                return parent
        return self.apex

    def delegation(self, owner: str) -> str | None:
        # Outermost cut (closest to apex) wins — identical rule to ZoneIndex.
        for parent in reversed(tuple(ancestors(owner, self.apex))):
            node = self.node(parent)
            if node is not None and node.cut:
                return parent
        return None


def build_tree(image: ZoneImage) -> TreeIndex:
    root = TNode()
    for rr in image.records:
        labels = path_labels(rr.owner, image.apex)
        node = root
        for label in labels:
            if node.children is None:
                node.children = {}
            nxt = node.children.get(label)
            if nxt is None:
                nxt = TNode()
                node.children[label] = nxt
            node = nxt
        if node.payload is None:
            node.payload = {}
        node.payload[rr.kind] = rr
        if rr.kind == "NS" and rr.owner != image.apex:
            node.cut = True
    return TreeIndex(image.apex, root)


def _set(node: TNode, labels: list[str], kind: str, rr: RRSet | None,
         stats: dict | None = None) -> TNode | None:
    """Functional path-copy update.

    Returns the new node, or None when the whole subtree is empty and must be
    pruned (this is what collapses an empty-non-terminal chain after the
    last deepest record is removed).
    """
    if not labels:
        payload = dict(node.payload) if node.payload else {}
        if rr is None:
            payload.pop(kind, None)
        else:
            payload[kind] = rr
        if not payload and node.children is None:
            return None
        new = TNode()
        new.children = node.children  # unchanged child subtrees shared
        new.payload = payload or None
        new.cut = bool(payload.get("NS"))
        if stats is not None:
            stats["nodes"] += 1
            stats["payload_copies"] += 1
        return new

    head, rest = labels[0], labels[1:]
    old_child = node.children.get(head) if node.children else None
    new_child = _set(old_child if old_child is not None else TNode(),
                     rest, kind, rr, stats)
    children = dict(node.children) if node.children else {}
    if stats is not None:
        stats["dict_copies"] += 1
    if new_child is None:
        children.pop(head, None)
    else:
        children[head] = new_child
    if not children and (node.payload is None or not node.payload):
        return None
    new = TNode()
    new.children = children
    new.payload = node.payload  # payload at this level unchanged, shared
    new.cut = node.cut
    if stats is not None:
        stats["nodes"] += 1
    return new


def apply_delta(index: TreeIndex, ops, *, mutable: bool = False):
    stats = {"nodes": 0, "payload_copies": 0, "dict_copies": 0, "ops": 0}
    root = index.root
    for owner, kind, rr in ops:
        labels = path_labels(owner, index.apex)
        root = _set(root, labels, kind, rr, stats)
        stats["ops"] += 1
    if root is None:  # only possible if the apex itself was emptied; never here
        root = TNode()
    root.cut = False  # apex is never a delegation cut
    return TreeIndex(index.apex, root), stats


# ---------------------------------------------------------------------------
# S3: one mutable tree updated in place (the "maintained index" practice)
# ---------------------------------------------------------------------------
class MutableTreeIndex(TreeIndex):
    def apply(self, ops):
        for owner, kind, rr in ops:
            labels = path_labels(owner, self.apex)
            self._mutate(self.root, labels, kind, rr)
        self.root.cut = False

    def _mutate(self, node: TNode, labels, kind, rr) -> bool:
        """Mutate in place; return whether this node remains alive."""
        if not labels:
            if node.payload is None:
                node.payload = {}
            if rr is None:
                node.payload.pop(kind, None)
                if not node.payload:
                    node.payload = None
            else:
                node.payload[kind] = rr
            node.cut = bool(node.payload and node.payload.get("NS"))
            return not (node.payload is None and node.children is None)
        head, rest = labels[0], labels[1:]
        if node.children is None:
            node.children = {}
        child = node.children.get(head)
        if child is None:
            child = TNode()
            node.children[head] = child
        alive = self._mutate(child, rest, kind, rr)
        if not alive:
            del node.children[head]
        if not node.children and node.payload is None:
            return False
        return True


# ---------------------------------------------------------------------------
# Timing / memory helpers
# ---------------------------------------------------------------------------
def timed(fn, repeats: int) -> tuple[float, float, float]:
    samples = []
    result = None
    for _ in range(repeats):
        t0 = time.perf_counter()
        result = fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples), min(samples), result


def p99(values: list[float]) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = max(0, min(len(values) - 1, int(round(0.99 * (len(values) - 1)))))
    return values[k]


def rss_mib() -> float:
    return _status_kib("VmRSS") / 1024.0


def hwm_mib() -> float:
    return _status_kib("VmHWM") / 1024.0


def _status_kib(field: str) -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    return 0


def maxrss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def http_call(port: int, path: str, data=None, *, raw=False, timeout=30):
    url = f"http://127.0.0.1:{port}/api/{path}"
    body = None
    headers = {"Content-Type": "application/json"}
    if data is not None:
        body = data if raw else encode(data).encode()
    req = Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def start_server(db_path: Path, demo: bool):
    server = create_server(db_path, 0, demo=demo)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                             daemon=True)
    thread.start()
    return server, thread


# ---------------------------------------------------------------------------
# Differential equivalence: real lookup() on all three index implementations
# ---------------------------------------------------------------------------
def random_query_suite(image: ZoneImage, rnd: random.Random, count: int) -> list[Question]:
    questions: list[Question] = []
    owners = [r.owner for r in image.records]
    kinds = ["A", "AAAA", "NS", "TXT", "CNAME"]
    node_names: set[str] = set()
    for owner in owners:
        node_names.update(ancestors(owner, image.apex))
    node_names = sorted(node_names)
    for i in range(count):
        roll = rnd.random()
        if roll < 0.35:
            questions.append(Question(rnd.choice(owners), rnd.choice(kinds)))
        elif roll < 0.6:
            questions.append(Question(rnd.choice(node_names), rnd.choice(kinds)))
        elif roll < 0.85 and node_names:
            base_name = rnd.choice(node_names)
            depth = rnd.randrange(1, 4)
            prefix = ".".join(f"x{j}{rnd.randrange(100)}" for j in range(depth))
            if base_name == image.apex:
                name = f"{prefix}.{image.apex}"
            else:
                name = f"{prefix}.{base_name}"
            questions.append(Question(name, rnd.choice(kinds)))
        else:
            questions.append(Question(rnd.choice(["outside.example.", "www.other.test.",
                                                    "evil.notours."]), "A"))
    return questions


def differential_property_check(rounds: int = 40, queries_per_round: int = 120) -> dict:
    rnd = random.Random(20261205)
    checks = 0
    mismatches: list[str] = []
    ent_case = None

    for round_id in range(rounds):
        apex = f"z{round_id}.lab."
        # Build a small random zone with chains, ENTs, cuts and a wildcard.
        recs: list[RRSet] = [
            RRSet(apex, "NS", 240, (f"ns.{apex}",)),
            RRSet(f"ns.{apex}", "A", 240, ("192.0.2.1",)),
            RRSet(f"*.wild.{apex}", "A", 60, ("198.0.2.9",)),
            RRSet(f"cut.{apex}", "NS", 150, (f"ns.cut.{apex}",)),
            RRSet(f"ns.cut.{apex}", "A", 120, ("198.51.100.3",)),
        ]
        chain_depth = rnd.randrange(2, 5)
        chain_owner = ".".join([f"d{j}" for j in range(chain_depth)]) + f".ent.{apex}"
        recs.append(RRSet(chain_owner, "A", 300, ("192.0.2.77",)))
        for k in range(rnd.randrange(3, 12)):
            depth = rnd.randrange(1, 5)
            owner = ".".join(f"n{round_id}-{k}-{j}" for j in range(depth)) + f".{apex}"
            kind = rnd.choice(["A", "TXT", "AAAA"])
            values = ("192.0.2.8" if kind == "A" else ("2001:db8::1" if kind == "AAAA" else "v=1"))
            recs.append(RRSet(owner, kind, 300, (values,)))
        recs.sort(key=lambda r: (r.owner, r.kind))
        image = ZoneImage(apex, 1, 3600, 300, tuple(recs))

        ref_index = ZoneIndex.build(image)
        tree_index = build_tree(image)
        inc_index = build_tree(image)  # will be advanced by the edit sequence

        all_questions = random_query_suite(image, rnd, queries_per_round)
        for q in all_questions:
            a = lookup(image, ref_index, q)
            b = lookup(image, tree_index, q)
            checks += 1
            if a != b:
                mismatches.append(f"fresh-tree round {round_id} q={q}: ref={a} tree={b}")
                if len(mismatches) > 5:
                    return {"checks": checks, "mismatches": mismatches}

        # Apply a random edit sequence, advancing the incremental tree and the
        # reference image together; compare after every edit batch.
        cur_image = image
        for step in range(12):
            ops = make_edits(cur_image, rnd.randrange(1, 6), seed=rnd.randrange(1 << 30))
            # Keep edits inside this small zone's owner namespace.
            ops = [(o.replace("z0.example.", apex) if o.startswith(("h", "new")) and o.endswith(".z0.example.") else o,
                    k, rr) for o, k, rr in ops]
            cur_image = apply_ops_to_image(cur_image, ops, serial=cur_image.serial + 1)
            inc_index, _ = apply_delta(inc_index, ops)
            ref2 = ZoneIndex.build(cur_image)
            fresh_tree = build_tree(cur_image)
            qs = random_query_suite(cur_image, rnd, queries_per_round // 2)
            for q in qs:
                a = lookup(cur_image, ref2, q)
                b = lookup(cur_image, inc_index, q)
                c = lookup(cur_image, fresh_tree, q)
                checks += 2
                if a != b:
                    mismatches.append(f"incremental round {round_id} step {step} q={q.name}: "
                                     f"ref status={a['status']}/{a.get('reason')} inc={b['status']}/{b.get('reason')}")
                if a != c:
                    mismatches.append(f"fresh-tree-after-edit round {round_id} step {step} q={q.name}")
                if len(mismatches) > 5:
                    return {"checks": checks, "mismatches": mismatches}

        if round_id == 0:
            ent_case = {"apex": apex, "chain_owner": chain_owner}

    # The exact fixture-grounded ENT collapse case from examples/tideline.json.
    ent_demo = tideline_ent_demo()
    return {"checks": checks, "mismatches": mismatches, "ent_case": ent_case,
            "tideline_ent_demo": ent_demo}


def tideline_ent_demo() -> dict:
    """Remove mark.dock's TXT from parent-old and watch the dock ENT chain collapse."""
    example = json.loads((ROOT / "examples" / "tideline.json").read_text(encoding="utf-8"))
    raw_old = next(z["image"] for z in example["zones"] if z["version"] == "parent-old")
    old = read_image(raw_old)
    mutated_raw = {**raw_old,
                   "records": [r for r in raw_old["records"] if r["owner"] != "mark.dock.tidal.test."]}
    new = read_image(mutated_raw)
    questions = [Question("dock.tidal.test.", "A"),
                 Question("missing.dock.tidal.test.", "A"),
                 Question("mark.dock.tidal.test.", "TXT"),
                 Question("g.dock.tidal.test.", "A")]
    idx_old = ZoneIndex.build(old)
    idx_new = ZoneIndex.build(new)
    tree_new = build_tree(new)
    ops = [("mark.dock.tidal.test.", "TXT", None)]
    inc_new, _ = apply_delta(build_tree(old), ops)
    rows = []
    for q in questions:
        before = lookup(old, idx_old, q)
        after_ref = lookup(new, idx_new, q)
        after_tree = lookup(new, tree_new, q)
        after_inc = lookup(new, inc_new, q)
        rows.append({
            "query": q.json(),
            "before": {k: before.get(k) for k in ("status", "reason", "closest", "source")},
            "after_rebuild": {k: after_ref.get(k) for k in ("status", "reason", "closest", "source", "record")},
            "tree_matches_ref": after_tree == after_ref,
            "incremental_matches_ref": after_inc == after_ref,
        })
    return {"rows": rows,
            "old_existing_has_dock": "dock.tidal.test." in idx_old.existing,
            "new_existing_has_dock": "dock.tidal.test." in idx_new.existing}


# ---------------------------------------------------------------------------
# Concurrency: immutable shared roots (S2) vs locked mutable tree (S3)
# ---------------------------------------------------------------------------
def concurrency_check(image: ZoneImage, tree: TreeIndex, roots: list[TreeIndex],
                      seconds: float = 2.0, readers: int = 8) -> dict:
    # Prime the content fingerprint once: lookup() embeds image.identity, and
    # cached_property recomputes on a fresh instance (~1.1 s at 200k). Without
    # priming, the first wave of readers measures fingerprint construction,
    # not index concurrency.
    _ = image.identity
    qs = random_query_suite(image, random.Random(99), 300)
    stop = threading.Event()
    latencies: list[float] = []
    lat_lock = threading.Lock()
    errors: list[str] = []
    root_box = list(roots)
    box_lock = threading.Lock()

    def reader_s2(tid: int):
        rnd = random.Random(900 + tid)  # per-thread RNG
        local = []
        while not stop.is_set():
            with box_lock:
                idx = rnd.choice(root_box)
            q = rnd.choice(qs)
            t0 = time.perf_counter()
            try:
                reply = lookup(image, idx, q)
                assert reply["status"] in {"answer", "nodata", "nxdomain", "referral", "outside", "alias"}
            except Exception as exc:  # noqa: BLE001
                with lat_lock:
                    errors.append(repr(exc))
            local.append((time.perf_counter() - t0) * 1000.0)
        with lat_lock:
            latencies.extend(local)

    def writer_s2():
        # Arrivals of new <=100-change candidates: build an immutable sibling
        # root and publish it by appending (readers never mutate a root).
        rnd = random.Random(777)
        i = 0
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            ops = make_edits(image, 100, seed=6000 + i)
            shared, _ = apply_delta(tree, ops)
            with box_lock:
                root_box.append(shared)
            i += 1
            time.sleep(0.01)

    threads = [threading.Thread(target=reader_s2, args=(t,), daemon=True) for t in range(readers)]
    writer = threading.Thread(target=writer_s2, daemon=True)
    for t in threads:
        t.start()
    writer.start()
    time.sleep(seconds)
    stop.set()
    writer.join(timeout=5)
    for t in threads:
        t.join(timeout=5)
    latencies.sort()
    s2_ops = len(latencies)

    # S3 mutable under a single global lock (the synchronization a mutable
    # maintained index would need for multi-threaded readers/writers).
    mutable = MutableTreeIndex(image.apex, TNode())
    mutable.root = build_tree(image).root
    lock = threading.RLock()
    m_lat: list[float] = []

    def reader_s3(tid: int):
        rnd = random.Random(900 + tid)
        local = []
        while not stop.is_set():
            q = rnd.choice(qs)
            t0 = time.perf_counter()
            with lock:
                reply = lookup(image, mutable, q)
            assert reply["status"]
            local.append((time.perf_counter() - t0) * 1000.0)
        m_lat.extend(local)

    def writer_s3():
        i = 0
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            ops = make_edits(image, 20, seed=5000 + i)
            with lock:
                mutable.apply(ops)
            i += 1
            time.sleep(0.002)

    stop.clear()
    m_threads = [threading.Thread(target=reader_s3, args=(t,), daemon=True) for t in range(readers)]
    wt = threading.Thread(target=writer_s3, daemon=True)
    for t in m_threads:
        t.start()
    wt.start()
    time.sleep(seconds)
    stop.set()
    wt.join(timeout=5)
    for t in m_threads:
        t.join(timeout=5)
    m_lat.sort()
    return {
        "s2_immutable_roots": {"ops": s2_ops, "ops_per_s": round(s2_ops / seconds, 1),
                               "median_us": round(statistics.median(latencies) * 1000, 1),
                               "p99_us": round(p99(latencies) * 1000, 1), "errors": len(errors)},
        "s3_locked_mutable": {"ops": len(m_lat), "ops_per_s": round(len(m_lat) / seconds, 1),
                              "median_us": round(statistics.median(m_lat) * 1000, 1),
                              "p99_us": round(p99(m_lat) * 1000, 1)},
    }


# ---------------------------------------------------------------------------
# RSS worker: clean per-scenario footprint in a fresh subprocess
# ---------------------------------------------------------------------------
def rss_worker(scenario: str):
    patch_record_cap()
    started = time.perf_counter()

    def report(**kw):
        out = {"scenario": scenario, "vmrss_mib": round(rss_mib(), 1),
               "vmhwm_mib": round(hwm_mib(), 1),
               "maxrss_mib": round(maxrss_mib(), 1),
               "trace_current_mib": None, "trace_peak_mib": None,
               "wall_s": round(time.perf_counter() - started, 2), **kw}
        print("RSSWORKER " + json.dumps(out, ensure_ascii=False), flush=True)

    if scenario == "baseline":
        report()
        return

    if scenario in ("s1-20k", "s1-200k"):
        n = 20_000 if scenario == "s1-20k" else 200_000
        image, _ = make_zone(n)
        idx = ZoneIndex.build(image)
        report(records=len(image.records), index_outer_dict_bytes=sys.getsizeof(idx.records),
               existing_set_bytes=sys.getsizeof(idx.existing))
        return

    if scenario == "fleet30-images":
        images = [make_zone(20_000, apex=f"z{z}.fleet.", seed=100 + z)[0] for z in range(30)]
        report(zones=30, records=sum(len(i.records) for i in images), retained="images-only")
        return

    if scenario == "fleet30":
        indices = []
        total_records = 0
        for z in range(30):
            image, _ = make_zone(20_000, apex=f"z{z}.fleet.", seed=100 + z)
            indices.append((image, ZoneIndex.build(image)))
            total_records += len(image.records)
        report(zones=30, records=total_records, retained="images+ZoneIndex")
        return

    if scenario == "fanout-s1-200k":
        base, _ = make_zone(200_000)
        kept = [(base, ZoneIndex.build(base))]
        build_ms = []
        for c in range(24):
            ops = make_edits(base, 100, seed=1000 + c)
            cand = apply_ops_to_image(base, ops, serial=2 + c)
            cand_rt = roundtrip_image(cand)  # fully independent parsed graph
            t0 = time.perf_counter()
            idx = ZoneIndex.build(cand_rt)
            build_ms.append((time.perf_counter() - t0) * 1000)
            kept.append((cand_rt, idx))
        report(versions=25, delta=100, rebuild_build_ms_median=round(statistics.median(build_ms), 1),
               retained=len(kept))
        return

    if scenario == "fanout-s2-200k":
        base, _ = make_zone(200_000)
        base_tree = build_tree(base)
        roots = [base_tree]
        apply_ms = []
        nodes_per = []
        for c in range(24):
            ops = make_edits(base, 100, seed=2000 + c)
            t0 = time.perf_counter()
            shared, stats = apply_delta(base_tree, ops)
            apply_ms.append((time.perf_counter() - t0) * 1000)
            nodes_per.append(stats["nodes"])
            roots.append(shared)
        report(versions=25, delta=100, apply_ms_median=round(statistics.median(apply_ms), 3),
               apply_ms_max=round(max(apply_ms), 3), new_nodes_per_candidate_median=statistics.median(nodes_per),
               roots_retained=len(roots))
        return

    if scenario == "s3-200k":
        base, _ = make_zone(200_000)
        idx = MutableTreeIndex(base.apex, TNode())
        built = build_tree(base)
        idx.root = built.root
        ops = make_edits(base, 100, seed=3000)
        t0 = time.perf_counter()
        idx.apply(ops)
        dt = (time.perf_counter() - t0) * 1000
        report(delta=100, mutable_apply_ms=round(dt, 3))
        return

    raise SystemExit(f"unknown worker scenario {scenario}")


def run_rss_worker(scenario: str) -> dict:
    proc = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()),
                           "rss-worker", scenario],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"worker {scenario} failed: {proc.stderr[-2000:]}")
    for line in proc.stdout.splitlines():
        if line.startswith("RSSWORKER "):
            return json.loads(line[len("RSSWORKER "):])
    raise RuntimeError(f"worker {scenario} produced no report: {proc.stdout[-1000:]}")


# ---------------------------------------------------------------------------
# Main measurement pass
# ---------------------------------------------------------------------------
def measure_scale(n: int, quick: bool) -> dict:
    image, shards = make_zone(n)
    body_bytes = len(encode(image.json()).encode())
    out: dict = {"rrsets": n, "shards": shards, "body_json_mib": round(body_bytes / MB, 2)}

    with TemporaryDirectorySafe() as tmp:
        db_path = Path(tmp) / "bench.sqlite3"
        db = Database(db_path)
        with db.connection(write=True) as conn:
            conn.execute("INSERT INTO benches(name,title,generation) VALUES(?,?,0)", (BENCH, "scale"))
            conn.execute("INSERT INTO stations(bench,name) VALUES(?,?)", (BENCH, STATION))
            save_image(conn, BENCH, image)
            conn.execute("INSERT INTO releases(bench,station,apex,at,identity,generation) "
                         "VALUES(?,?,?,0,?,1)", (BENCH, STATION, image.apex, image.identity))

        parse_reps = 2 if quick else 3
        parse_ms, _, _ = timed(lambda: get_image_quiet(db, image.identity), parse_reps)
        out["get_image_parse_ms_median"] = round(parse_ms, 1)

        build_reps = 2 if quick else 5
        build_ms, build_min, _ = timed(lambda: ZoneIndex.build(image), build_reps)
        out["zone_index_build_ms_median"] = round(build_ms, 1)
        out["zone_index_build_ms_min"] = round(build_min, 1)

        tree_ms, _, _ = timed(lambda: build_tree(image), build_reps)
        out["tree_build_ms_median"] = round(tree_ms, 1)

        idx = ZoneIndex.build(image)
        tree = build_tree(image)
        rnd = random.Random(n)
        qs = random_query_suite(image, rnd, 2000 if not quick else 400)
        q_times: list[float] = []
        t_times: list[float] = []
        for q in qs:
            t0 = time.perf_counter()
            lookup(image, idx, q)
            q_times.append((time.perf_counter() - t0) * 1e6)
            t0 = time.perf_counter()
            lookup(image, tree, q)
            t_times.append((time.perf_counter() - t0) * 1e6)
        out["lookup_ref_us_median"] = round(statistics.median(q_times), 1)
        out["lookup_ref_us_p99"] = round(p99(q_times), 1)
        out["lookup_tree_us_median"] = round(statistics.median(t_times), 1)
        out["lookup_tree_us_p99"] = round(p99(t_times), 1)

        # True cold per-request cost through at_station -> fresh lens -> ask.
        cold_reps = 6 if quick else (12 if n <= 20_000 else 6)
        cold_times, view_times, ask_times = [], [], []
        host_owners = [r.owner for r in image.records if r.owner.startswith("h")]
        for i in range(cold_reps):
            q = Question(host_owners[i % len(host_owners)], "A")
            t_all = time.perf_counter()
            with db.connection() as conn:
                t0 = time.perf_counter()
                view = at_station(conn, BENCH, STATION, 0)
                view_times.append((time.perf_counter() - t0) * 1000)
                lens = AuthorityLens(view.images)
                t0 = time.perf_counter()
                reply = lens.ask(image.apex, q)
                ask_times.append((time.perf_counter() - t0) * 1000)
            cold_times.append((time.perf_counter() - t_all) * 1000)
            assert reply["status"] in {"answer", "nodata"}
        out["cold_request_ms_median"] = round(statistics.median(cold_times), 1)
        out["cold_request_ms_min"] = round(min(cold_times), 1)
        out["cold_view_load_ms_median"] = round(statistics.median(view_times), 1)
        out["cold_ask_build_query_ms_median"] = round(statistics.median(ask_times), 1)

        # Container accounting for the shipped index.
        inner_sizes = sum(sys.getsizeof(d) for d in idx.records.values())
        out["index_containers_bytes"] = {
            "outer_records_dict": sys.getsizeof(idx.records),
            "inner_kind_dicts_sum": inner_sizes,
            "existing_frozenset": sys.getsizeof(idx.existing),
            "cuts_frozenset": sys.getsizeof(idx.cuts),
        }
        # Record graph estimate via memoized deep sizeof of the RRSet tuple.
        out["record_graph_bytes_estimate"] = deep_size(image.records)
    return out


class TemporaryDirectorySafe:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nametide-bench-")

    def __enter__(self):
        return self.tmp.name

    def __exit__(self, *exc):
        self.tmp.cleanup()


def get_image_quiet(db: Database, identity: str) -> ZoneImage:
    with db.connection() as conn:
        return read_image(json.loads(conn.execute(
            "SELECT body FROM images WHERE bench=? AND identity=?", (BENCH, identity)).fetchone()["body"]))


def deep_size(obj, seen: dict[int, int] | None = None) -> int:
    """Memoized recursive sizeof for the immutable RRSet graph (approx)."""
    if seen is None:
        seen = {}
    oid = id(obj)
    if oid in seen:
        return seen[oid]
    total = sys.getsizeof(obj)
    seen[oid] = total
    if isinstance(obj, (tuple, list, frozenset, set)):
        for item in obj:
            total += deep_size(item, seen)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            total += deep_size(k, seen) + deep_size(v, seen)
    elif hasattr(obj, "__dict__"):
        total += deep_size(vars(obj), seen)
    return total


def e2e_http_20k(quick: bool) -> dict:
    patch_record_cap()
    image, _ = make_zone(20_000, apex="e2e.example.", seed=42)
    ops = make_edits(image, 100, seed=77)
    candidate = apply_ops_to_image(image, ops, serial=2)
    result: dict = {}
    with TemporaryDirectorySafe() as tmp1, TemporaryDirectorySafe() as tmp2:
        db1 = Path(tmp1) / "main.sqlite3"
        db2 = Path(tmp2) / "empty.sqlite3"
        db = Database(db1)
        bundle = {"name": "scale20k", "title": "20k scale bench", "stations": ["s1"],
                  "zones": [{"version": "base", "image": image.json()}],
                  "releases": [{"station": "s1", "at": 0, "version": "base"}]}
        with db.connection(write=True) as conn:
            install(conn, bundle)

        server, thread = start_server(db1, demo=False)
        empty_server, empty_thread = start_server(db2, demo=False)
        try:
            port = server.server_port
            eport = empty_server.server_port
            status, saved = http_call(port, "benches/scale20k/images", candidate.json())
            assert status == 200, (status, saved)
            cid = saved["identity"]

            rnd = random.Random(5)
            owners = [r.owner for r in image.records if r.owner.startswith("h")]
            edited_owners = list(dict.fromkeys(o for o, _k, _rr in ops if o.startswith(("h", "new"))))
            queries = []
            # Queries aimed at the edited owners so DNS-level differences are
            # exercised (removal of a deepest leaf also tests ENT collapse).
            for name in edited_owners[:40]:
                queries.append({"name": name, "kind": "A"})
            while len(queries) < 80:
                queries.append({"name": rnd.choice(owners), "kind": "A"})
            while len(queries) < 100:
                kind = rnd.choice(["A", "AAAA"])
                name = rnd.choice([
                    f"probe{len(queries)}.s{rnd.randrange(220):04d}.e2e.example.",
                    "x.wild.e2e.example.", "cut1.e2e.example.",
                    "ghost.cut1.e2e.example.", "ns-cut.cut1.e2e.example.",
                ])
                queries.append({"name": name, "kind": kind})
            payload = {"station": "s1", "at": 0, "apex": image.apex,
                       "candidate": cid, "queries": queries}
            t0 = time.perf_counter()
            status, report = http_call(port, "benches/scale20k/compare", payload, timeout=120)
            compare_ms = (time.perf_counter() - t0) * 1000
            assert status == 200, (status, report)
            changes = {}
            for row in report["rows"]:
                changes[row["change"]] = changes.get(row["change"], 0) + 1
            result["compare_http_ms_100q"] = round(compare_ms, 1)
            result["compare_rows"] = len(report["rows"])
            result["change_classes"] = changes

            t0 = time.perf_counter()
            status, receipt = http_call(port, "benches/scale20k/handoffs", payload, timeout=120)
            handoff_ms = (time.perf_counter() - t0) * 1000
            assert status == 200, (status, receipt)
            receipt_bytes = len(encode(receipt).encode())
            result["handoff_http_ms"] = round(handoff_ms, 1)
            result["receipt_bytes_mib"] = round(receipt_bytes / MB, 2)
            result["receipt_within_8mib"] = receipt_bytes <= 8 * MB

            # Recompute in-process from the receipt (same code as /api/verify).
            t0 = time.perf_counter()
            local_verify = receipt_verify(receipt)
            local_verify_ms = (time.perf_counter() - t0) * 1000
            result["verify_inproc_ms"] = round(local_verify_ms, 1)
            result["result_digest_ok"] = local_verify["valid"]

            # The decisive empty-database check: a second server on a fresh DB
            # with demo=False; /api/verify never opens a bench.
            t0 = time.perf_counter()
            status, verified = http_call(eport, "verify", receipt, timeout=120)
            empty_verify_ms = (time.perf_counter() - t0) * 1000
            assert status == 200, (status, verified)
            result["empty_db_verify_http_ms"] = round(empty_verify_ms, 1)
            result["empty_db_valid"] = verified.get("valid") is True
            result["empty_db_result_digest_matches"] = (
                fingerprint(verified["result"]) == receipt["capsule"]["result_digest"])

            # Body gate demonstration at >8 MiB: the handler rejects on
            # Content-Length before reading the body, so the client may see a
            # 400 or a connection reset while still sending.
            import http.client
            big_body = encode({"pad": "a" * (9 * MB)}).encode()
            gate_outcome = "unknown"
            try:
                conn = http.client.HTTPConnection("127.0.0.1", eport, timeout=30)
                conn.request("POST", "/api/verify", body=big_body,
                             headers={"Content-Type": "application/json",
                                      "Content-Length": str(len(big_body))})
                resp = conn.getresponse()
                gate_outcome = f"HTTP {resp.status}"
                resp.read()
                conn.close()
            except (OSError, http.client.HTTPException) as exc:
                gate_outcome = f"connection reset ({type(exc).__name__})"
            result["oversize_body_gate"] = gate_outcome
        finally:
            server.shutdown()
            empty_server.shutdown()
            thread.join(timeout=5)
            empty_thread.join(timeout=5)
    return result


def handoff_size_200k() -> dict:
    image, _ = make_zone(200_000, apex="big.example.", seed=9)
    ops = make_edits(image, 100, seed=11)
    candidate = apply_ops_to_image(image, ops, serial=2)
    capsule_like = {"version": 1, "station": STATION, "at": 0, "apex": image.apex,
                    "candidate": candidate.json(),
                    "images": [image.json()],
                    "queries": [{"name": f"h{i:06d}.s0000.big.example.", "kind": "A"} for i in range(100)]}
    capsule_bytes = len(encode(capsule_like).encode())
    return {"capsule_bytes_mib": round(capsule_bytes / MB, 1),
            "limit_mib": 8, "fits": capsule_bytes <= 8 * MB,
            "note": "receipt wraps capsule + digest; HTTP body gate and seal() cap both use 8 MiB"}


def identity_cost() -> dict:
    """Cost of image.identity on a fresh parsed instance (paid by every cold
    lookup today because lookup() embeds image.identity in the reply envelope)."""
    out = {}
    for n in (20_000, 200_000):
        img, _ = make_zone(n)
        t0 = time.perf_counter()
        payload = img.json()
        json_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        body = encode(payload)
        encode_ms = (time.perf_counter() - t0) * 1000
        fresh, _ = make_zone(n)
        t0 = time.perf_counter()
        _ = fresh.identity
        id_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        _ = fresh.identity
        cached_us = (time.perf_counter() - t0) * 1e6
        out[str(n)] = {"image_json_ms": round(json_ms, 1), "canonical_encode_ms": round(encode_ms, 1),
                        "identity_first_ms": round(id_ms, 1), "identity_cached_us": round(cached_us, 3),
                        "body_mib": round(len(body.encode()) / MB, 1)}
    return out


def run_all(quick: bool) -> dict:
    patch_record_cap()
    R: dict = {"environment": {
        "python": sys.version.split()[0], "platform": sys.platform,
        "cpu_count": os.cpu_count(),
    }, "quick": quick}

    print("== identity/fingerprint cost on fresh images ==")
    R["identity_cost"] = identity_cost()
    print(json.dumps(R["identity_cost"], ensure_ascii=False))

    print("== scale measurements (real ZoneIndex + lookup + view path) ==")
    R["scales"] = [measure_scale(20_000, quick)]
    if not quick:
        R["scales"].append(measure_scale(200_000, quick))
    for s in R["scales"]:
        print(json.dumps(s, ensure_ascii=False))

    print("== RSS workers (fresh subprocess per scenario) ==")
    worker_scenarios = ["baseline", "s1-20k", "fleet30-images", "fleet30", "s3-200k"]
    if not quick:
        worker_scenarios += ["s1-200k", "fanout-s1-200k", "fanout-s2-200k"]
    R["rss_workers"] = []
    for scenario in worker_scenarios:
        w = run_rss_worker(scenario)
        R["rss_workers"].append(w)
        print(json.dumps(w, ensure_ascii=False))

    print("== strategy change-cost microbench at 200k ==")
    big, _ = make_zone(200_000)
    base_tree = build_tree(big)
    change_cost = {"s1_full_rebuild_ms": R["scales"][-1]["zone_index_build_ms_median"]}
    apply_times = []
    stats_acc = None
    for c in range(24 if not quick else 4):
        ops = make_edits(big, 100, seed=2000 + c)
        t0 = time.perf_counter()
        _, stats = apply_delta(base_tree, ops)
        apply_times.append((time.perf_counter() - t0) * 1000)
        stats_acc = stats
    change_cost["s2_apply_100ops_ms_median"] = round(statistics.median(apply_times), 3)
    change_cost["s2_apply_100ops_ms_max"] = round(max(apply_times), 3)
    change_cost["s2_new_nodes_per_candidate"] = stats_acc["nodes"]
    mutable = MutableTreeIndex(big.apex, TNode())
    mutable.root = build_tree(big).root
    ops = make_edits(big, 100, seed=3000)
    t0 = time.perf_counter()
    mutable.apply(ops)
    change_cost["s3_mutate_100ops_ms"] = round((time.perf_counter() - t0) * 1000, 3)
    R["change_cost_200k"] = change_cost
    print(json.dumps(change_cost, ensure_ascii=False))

    print("== differential equivalence (real lookup across implementations) ==")
    R["equivalence"] = differential_property_check(rounds=12 if quick else 40)
    print("checks:", R["equivalence"]["checks"], "mismatches:", len(R["equivalence"]["mismatches"]))
    for row in R["equivalence"]["tideline_ent_demo"]["rows"]:
        print(json.dumps(row, ensure_ascii=False))

    print("== concurrency ==")
    if not quick:
        roots = [base_tree]
        for c in range(24):
            ops = make_edits(big, 100, seed=4000 + c)
            shared, _ = apply_delta(base_tree, ops)
            roots.append(shared)
        R["concurrency"] = concurrency_check(big, base_tree, roots, seconds=2.0)
        print(json.dumps(R["concurrency"], ensure_ascii=False))

    print("== end-to-end HTTP compare/handoff/empty-db verify at 20k ==")
    R["e2e_http_20k"] = e2e_http_20k(quick)
    print(json.dumps(R["e2e_http_20k"], ensure_ascii=False))

    if not quick:
        print("== handoff document size at 200k ==")
        R["handoff_size_200k"] = handoff_size_200k()
        print(json.dumps(R["handoff_size_200k"], ensure_ascii=False))

    out_json = ROOT / "tools" / "bench-results.json"
    out_json.write_text(json.dumps(R, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(R, ROOT / "tools" / "bench-report.md")
    print(f"\nwrote {out_json} and {ROOT / 'tools' / 'bench-report.md'}")
    return R


def write_markdown(R: dict, path: Path):
    L: list[str] = []
    L.append("# 名称索引三方案测量报告（由 `tools/name_index_bench.py` 生成）\n")
    L.append(f"环境：Python {R['environment']['python']} / {R['environment']['platform']} / "
             f"{R['environment']['cpu_count']} 核；`--quick={R['quick']}`。\n")
    L.append("## 1. 单版本构建与冷查询（真实 `ZoneIndex` + 真实 `lookup` + 真实 `at_station` 路径）\n")
    L.append("| RRset | 规范化 JSON | 读库+解析校验 | 建索引中位 | 建树(S2)中位 | 冷请求(含取映像+建索引+查询)中位 | lookup 中位(参考/S2) |")
    L.append("|---:|---:|---:|---:|---:|---:|---:|")
    for s in R["scales"]:
        L.append(f"| {s['rrsets']:,} | {s['body_json_mib']} MiB | {s['get_image_parse_ms_median']} ms | "
                 f"{s['zone_index_build_ms_median']} ms | {s['tree_build_ms_median']} ms | "
                 f"{s['cold_request_ms_median']} ms (min {s['cold_request_ms_min']}) | "
                 f"{s['lookup_ref_us_median']} / {s['lookup_tree_us_median']} µs |")
    L.append("")
    for s in R["scales"]:
        L.append(f"- {s['rrsets']:,} 冷请求分解：`at_station` 取映像（SQL+JSON 解析+校验）"
                 f"中位 {s.get('cold_view_load_ms_median')} ms；新 lens 建索引+查询中位 "
                 f"{s.get('cold_ask_build_query_ms_median')} ms；整请求（含连接开关）中位 "
                 f"{s['cold_request_ms_median']} ms。")
    L.append("索引容器占用（200k 档实测）：")
    for s in R["scales"]:
        c = s["index_containers_bytes"]
        L.append(f"- {s['rrsets']:,} RRset：outer dict {c['outer_records_dict']/MB:.2f} MiB；"
                 f"内层 kind dict 合计 {c['inner_kind_dicts_sum']/MB:.2f} MiB；"
                 f"existing frozenset {c['existing_frozenset']/MB:.2f} MiB；"
                 f"RRSet 图递归估算 {s['record_graph_bytes_estimate']/MB:.1f} MiB。")
    L.append("")
    L.append("")
    if "identity_cost" in R:
        L.append("## 1b. 新鲜映像的内容指纹成本（当前每次冷查询都会在应答信封里读 `image.identity`）\n")
        L.append("| RRset | `image.json()` | 规范化编码 | 首次 `identity` | 缓存后 |")
        L.append("|---:|---:|---:|---:|---:|")
        for n, c in R["identity_cost"].items():
            L.append(f"| {int(n):,} | {c['image_json_ms']} ms | {c['canonical_encode_ms']} ms | "
                     f"{c['identity_first_ms']} ms | {c['identity_cached_us']} µs |")
        L.append("\n`get_image()` 只 SELECT body，未把 SQLite 主键 identity 注入新实例，"
                 "因此每个请求都按全量记录重算 SHA-256；这是冷查成本的最大单项。\n")
    L.append("## 2. 子进程峰值占用（独立进程；VmRSS 为结束时驻留，VmHWM 为峰值驻留）\n")
    L.append("| 场景 | VmRSS | VmHWM | ru_maxrss | 说明 |")
    L.append("|---|---:|---:|---:|---|")
    notes = {
        "baseline": "解释器+导入 nametide",
        "s1-20k": "1 个 20k 区映像+ZoneIndex 保留",
        "s1-200k": "1 个 200k 区映像+ZoneIndex 保留",
        "fleet30-images": "30 个 20k 区映像（仅记录图）保留",
        "fleet30": "30 个 20k 区各自重建并保留映像+索引（一档全量驻留假设）",
        "fanout-s1-200k": "基准+24 候选，各自 JSON 往返独立解析并全量重建索引",
        "fanout-s2-200k": "基准共享树+24 个 ≤100 改动的 path-copy 兄弟根",
        "s3-200k": "单个可变树应用 100 次变更",
    }
    for w in R["rss_workers"]:
        extra = []
        if "rebuild_build_ms_median" in w:
            extra.append(f"24 次重建中位 {w['rebuild_build_ms_median']} ms")
        if "apply_ms_median" in w:
            extra.append(f"每候选应用中位 {w['apply_ms_median']} ms，新节点中位 {w['new_nodes_per_candidate_median']}")
        if "mutable_apply_ms" in w:
            extra.append(f"100 次变更 {w['mutable_apply_ms']} ms")
        trace = "—" if w.get("trace_current_mib") is None else f"{w['trace_current_mib']} MiB"
        L.append(f"| {w['scenario']} | {w['vmrss_mib']} MiB | {w.get('vmhwm_mib', '—')} MiB | "
                 f"{w['maxrss_mib']} MiB | {notes.get(w['scenario'],'')}；{'；'.join(extra)} |")
    L.append("")
    if "change_cost_200k" in R:
        c = R["change_cost_200k"]
        L.append("## 3. 单次变更成本（200k 热区，每批 ≤100 RRset）\n")
        L.append(f"- S1 全量重建：{c['s1_full_rebuild_ms']} ms/版本（O(R)，与改动量无关）。")
        L.append(f"- S2 共享树 path-copy：{c['s2_apply_100ops_ms_median']} ms/候选（max {c['s2_apply_100ops_ms_max']}），"
                 f"每候选新建节点约 {c['s2_new_nodes_per_candidate']}。")
        L.append(f"- S3 原地可变：{c['s3_mutate_100ops_ms']} ms/批。\n")
    eq = R["equivalence"]
    L.append("## 4. 等价性差分（同一 `lookup()` 换索引实现）\n")
    L.append(f"- 共执行 {eq['checks']} 次答案比较，不一致 {len(eq['mismatches'])} 处。")
    for m in eq["mismatches"][:10]:
        L.append(f"  - MISMATCH {m}")
    te = eq["tideline_ent_demo"]
    L.append(f"- 潮线夹具 `parent-old` 删除 `mark.dock.tidal.test.` TXT 后，"
             f"`dock.tidal.test.` 在旧索引 existing 中={te['old_existing_has_dock']}，"
             f"新重建索引中={te['new_existing_has_dock']}。")
    for row in te["rows"]:
        L.append(f"  - `{row['query']['name']} {row['query']['kind']}`："
                 f"before={row['before']['status']}/{row['before'].get('reason')} "
                 f"closest={row['before'].get('closest')} source={row['before'].get('source')} → "
                 f"after={row['after_rebuild']['status']}/{row['after_rebuild'].get('reason')} "
                 f"closest={row['after_rebuild'].get('closest')} source={row['after_rebuild'].get('source')}；"
                 f"tree 一致={row['tree_matches_ref']}，增量树一致={row['incremental_matches_ref']}")
    L.append("")
    if "concurrency" in R:
        cc = R["concurrency"]
        L.append("## 5. 读写并发微基准（8 读线程 + 写线程，每阶段 2 s）\n")
        L.append(f"- S2 不可变根、读无锁：{cc['s2_immutable_roots']['ops_per_s']} ops/s，"
                 f"中位 {cc['s2_immutable_roots']['median_us']} µs，p99 {cc['s2_immutable_roots']['p99_us']} µs，"
                 f"错误 {cc['s2_immutable_roots']['errors']}。")
        L.append(f"- S3 可变树+全局锁（含写线程）：{cc['s3_locked_mutable']['ops_per_s']} ops/s，"
                 f"中位 {cc['s3_locked_mutable']['median_us']} µs，p99 {cc['s3_locked_mutable']['p99_us']} µs。\n")
    e = R["e2e_http_20k"]
    L.append("## 6. 真实 HTTP 路径（20k 区，100 探针，容量闸门已按改造前提放宽）\n")
    for k, v in e.items():
        L.append(f"- `{k}`: {v}")
    L.append("")
    if "handoff_size_200k" in R:
        h = R["handoff_size_200k"]
        L.append("## 7. 交接件体积与 8 MiB 闸门（200k）\n")
        L.append(f"- 类交接胶囊（1 个基准映像+1 个候选+100 探针）：{h['capsule_bytes_mib']} MiB "
                 f"（上限 {h['limit_mib']} MiB，可封存={h['fits']}）。{h['note']}。\n")
    path.write_text("\n".join(L), encoding="utf-8")


def concurrency_only():
    patch_record_cap()
    big, _ = make_zone(200_000)
    base_tree = build_tree(big)
    roots = [base_tree]
    for c in range(24):
        ops = make_edits(big, 100, seed=4000 + c)
        shared, _ = apply_delta(base_tree, ops)
        roots.append(shared)
    cc = concurrency_check(big, base_tree, roots, seconds=2.0)
    print("CONCURRENCY " + json.dumps(cc, ensure_ascii=False))


def equiv_only():
    eq = differential_property_check(rounds=40, queries_per_round=120)
    print("EQUIV " + json.dumps({"checks": eq["checks"], "mismatches": eq["mismatches"],
                                 "tideline_rows": eq["tideline_ent_demo"]["rows"]},
                                ensure_ascii=False))
    if eq["mismatches"]:
        raise SystemExit(1)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "rss-worker":
        rss_worker(sys.argv[2])
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "concurrency":
        concurrency_only()
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "equiv":
        equiv_only()
        return
    quick = "--quick" in sys.argv
    run_all(quick)


if __name__ == "__main__":
    main()
