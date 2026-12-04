"""委派引导演练：只读演练数据，复算“只有父区地址的观察者”能否走到子区权威。

时间语义与项目其余部分一致：时间段为半开区间 ``[from, to)``，发布刻度在该秒
生效（``at <= t``），TTL 到期边界为 ``t < expires_at``。

一次演练只在事件边界上求值：父区/任意已发布区的版本刻度、端点时段边界、旧引荐
各条 NS 与地址的取数时刻加各自 TTL 都是边界。相邻且结论证据签名相同的原子区间
合并为输出时段，因此一百万秒跨度只需要少量几次图遍历，不逐秒重查。
"""
from bisect import bisect_right

from nametide.authority.query import Question
from nametide.authority.referral import referral
from nametide.canonical import encode
from nametide.errors import Missing, Rejected, object_value, require, sequence
from nametide.parameters import second, token
from nametide.store.benches import station_names
from nametide.store.view import at_station
from nametide.zone.index import ZoneIndex
from nametide.zone.names import domain, inside
from nametide.zone.records import MAX_TTL

MAX_ENDPOINT_SEGMENTS = 500
MAX_ENDPOINT_NS = 32
MAX_ENDPOINT_ADDRESSES = 16
MAX_OLD_NS = 32
MAX_OLD_ADDRESSES = 64
MAX_BOOTSTRAP_DEPTH = 32

REACHABLE = "reachable"
BLOCKED = "blocked"

REASON_LABELS = {
    "parent_missing": "所选站点此时未服务父区",
    "no_referral": "父区此时没有该委派切点",
    "no_endpoint_data": "该秒没有子区实际端点时段数据",
    "bootstrap_cycle": "NS 地址相互等待，引导成环",
    "endpoint_mismatch": "取得的地址不匹配当秒实际服务端点",
    "unresolved_ns": "NS 名没有可沿权威路径取得的地址",
    "old_cache_expired": "旧引荐事实已全部到期",
}


# ---------------------------------------------------------------------------
# 输入读取与校验
# ---------------------------------------------------------------------------

def read_ip(value, label):
    import ipaddress

    require(isinstance(value, str), f"{label}必须是 IP 字符串")
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError as exc:
        raise Rejected(f"{label}不是有效 IP：{value}") from exc


def _read_endpoint_ns(raw):
    raw = object_value(raw)
    name = domain(raw.get("name"))
    addresses = sequence(raw.get("addresses"), MAX_ENDPOINT_ADDRESSES, "端点 NS 地址")
    parsed = []
    for value in addresses:
        ip = read_ip(value, f"端点 {name} 的地址")
        if ip not in parsed:
            parsed.append(ip)
    require(parsed, f"端点 NS {name} 至少需要一个地址")
    return {"name": name, "addresses": tuple(parsed)}


def read_endpoints(raw, stations):
    segments = sequence(raw.get("endpoints"), MAX_ENDPOINT_SEGMENTS, "端点时段")
    parsed = []
    for item in segments:
        item = object_value(item)
        zone = domain(item.get("zone"))
        station = token(item.get("station"), "端点站点")
        require(station in stations, f"端点时段引用了未知站点：{station}")
        start = second(item.get("from"))
        end = second(item.get("to"))
        require(start < end, "端点时段的 from 必须小于 to（半开区间）")
        ns_list = sequence(item.get("ns"), MAX_ENDPOINT_NS, "时段实际 NS")
        ns = tuple(_read_endpoint_ns(row) for row in ns_list)
        names = [row["name"] for row in ns]
        require(len(set(names)) == len(names), f"同一时段 {zone}@{station} 的 NS 名重复")
        parsed.append({"zone": zone, "station": station, "from": start, "to": end, "ns": ns})
    grouped = {}
    for segment in parsed:
        grouped.setdefault((segment["zone"], segment["station"]), []).append(segment)
    for key, rows in grouped.items():
        rows.sort(key=lambda row: (row["from"], row["to"]))
        for previous, current in zip(rows, rows[1:]):
            require(previous["to"] <= current["from"],
                    f"端点时段重叠：{key[0]}@{key[1]} [{previous['from']},{previous['to']}) "
                    f"与 [{current['from']},{current['to']})")
    parsed.sort(key=lambda row: (row["station"], row["zone"], row["from"], row["to"]))
    return tuple(parsed)


def read_old_referral(raw, cut):
    if raw is None:
        return None
    raw = object_value(raw)
    fetched_at = second(raw.get("fetched_at"))
    captured_cut = domain(raw.get("cut"))
    require(captured_cut == cut, "旧引荐记录的 cut 必须与所选委派名一致")
    ns_ttl = _ttl(raw.get("ns_ttl"), "旧 NS TTL")
    names = tuple(domain(value) for value in sequence(raw.get("ns"), MAX_OLD_NS, "旧引荐 NS"))
    require(len(set(names)) == len(names), "旧引荐 NS 名重复")
    addresses_raw = raw.get("addresses", ())
    require(isinstance(addresses_raw, list) and len(addresses_raw) <= MAX_OLD_ADDRESSES,
            f"旧引荐地址须为至多 {MAX_OLD_ADDRESSES} 项的数组")
    addresses = []
    for row in addresses_raw:
        row = object_value(row)
        name = domain(row.get("name"))
        ip = read_ip(row.get("ip"), "旧引荐地址")
        ttl = _ttl(row.get("ttl"), f"旧地址 {name} {ip} 的 TTL")
        addresses.append({"name": name, "ip": ip, "ttl": ttl})
    return {"fetched_at": fetched_at, "cut": cut, "ns_ttl": ns_ttl,
            "ns": names, "addresses": tuple(addresses)}


def _ttl(value, label):
    require(type(value) is int and 0 <= value <= MAX_TTL, f"{label}需要 0 至 {MAX_TTL} 的整数秒")
    return value


def read_bootstrap_request(db, bench, raw):
    raw = object_value(raw)
    stations = set(station_names(db, bench))
    parent = domain(raw.get("parent"))
    cut = domain(raw.get("delegation"))
    require(cut != parent and inside(cut, parent), "委派名须是父区之下的子区绝对名")
    station = token(raw.get("station"), "演练站点")
    if station not in stations:
        raise Missing(f"工作区没有站点 {station}")
    start = second(raw.get("start"))
    end = second(raw.get("end"))
    require(start <= end, "时间范围的 start 不得晚于 end")
    parent_address = None
    if raw.get("parent_address") is not None:
        parent_address = read_ip(raw.get("parent_address"), "父区地址")
    endpoints = read_endpoints(raw, stations)
    old = read_old_referral(raw.get("old_referral"), cut)
    return {"parent": parent, "cut": cut, "station": station, "start": start, "end": end,
            "parent_address": parent_address, "endpoints": endpoints, "old": old}


# ---------------------------------------------------------------------------
# 时段索引与边界
# ---------------------------------------------------------------------------

class EndpointTable:
    """按 (区, 站点) 组织的半开端点时段，支持某一秒的活动时段查找。"""

    def __init__(self, segments):
        self.groups = {}
        for segment in segments:
            self.groups.setdefault((segment["zone"], segment["station"]), []).append(segment)
        self.index = {}
        for key, rows in self.groups.items():
            rows.sort(key=lambda row: row["from"])
            self.index[key] = ([row["from"] for row in rows], rows)

    def active(self, zone, station, at):
        entry = self.index.get((zone, station))
        if entry is None:
            return None
        starts, rows = entry
        pos = bisect_right(starts, at) - 1
        if pos < 0:
            return None
        segment = rows[pos]
        return segment if at < segment["to"] else None


def collect_boundaries(db, bench, request):
    start, end = request["start"], request["end"]
    bounds = {start, end}
    rows = db.execute(
        "SELECT at FROM releases WHERE bench=? AND station=? AND at>? AND at<?",
        (bench, request["station"], start, end)).fetchall()
    bounds.update(row["at"] for row in rows)
    for segment in request["endpoints"]:
        if segment["station"] != request["station"]:
            continue
        for moment in (segment["from"], segment["to"]):
            if start < moment < end:
                bounds.add(moment)
    old = request["old"]
    if old is not None:
        moments = [old["fetched_at"], old["fetched_at"] + old["ns_ttl"]]
        moments.extend(old["fetched_at"] + item["ttl"] for item in old["addresses"])
        bounds.update(moment for moment in moments if start < moment < end)
    return sorted(bounds)


# ---------------------------------------------------------------------------
# 单秒引导求解
# ---------------------------------------------------------------------------

class BootstrapSolver:
    def __init__(self, request, table: EndpointTable, view, at, persona):
        self.request = request
        self.table = table
        self.view = view
        self.at = at
        self.persona = persona  # "cold" | "old"
        self.parent = request["parent"]
        self.cut = request["cut"]
        self.station = request["station"]
        self.old = request["old"] if persona == "old" else None
        self.parent_image = view.images.get(self.parent)
        self.pindex = ZoneIndex.build(self.parent_image) if self.parent_image is not None else None
        self.steps = []
        self.channels = {self.parent: []}
        self.refs = {}
        self.memo = {}
        self.stack = []
        self.vias = []
        self.cycle = None
        self.cycles = []
        self.cycle_found = False
        self.cycle_steps = set()
        self.failure = None
        self.cache = None

    # -- 证据小工具 ---------------------------------------------------------

    def _step(self, kind, **fields):
        self.steps.append({"kind": kind, **fields})

    def seed_pairs(self):
        if self.request["parent_address"] is not None:
            ip = self.request["parent_address"]
            self.channels[self.parent].append({"name": None, "ip": ip})
            self._step("seed", zone=self.parent, addresses=[ip], source="request")
            return
        ns_rr = self.pindex.records.get(self.parent, {}).get("NS")
        pairs = []
        if ns_rr is not None:
            for name in ns_rr.values:
                if not inside(name, self.parent):
                    continue
                for kind in ("A", "AAAA"):
                    rrset = self.pindex.records.get(name, {}).get(kind)
                    if rrset is not None:
                        for ip in rrset.values:
                            pairs.append({"name": name, "ip": ip, "ttl": rrset.ttl})
        require(pairs, "父区顶点没有域内 NS 地址线索，且请求未提供 parent_address")
        for pair in pairs:
            self.channels[self.parent].append({"name": pair["name"], "ip": pair["ip"]})
        self._step("seed", zone=self.parent,
                   addresses=[{"name": p["name"], "ip": p["ip"]} for p in pairs],
                   source="apex_glue")

    def old_cache_view(self):
        """返回旧引荐在当前秒的 NS/地址可用性，并记录证据。"""
        old = self.old
        if old is None:
            return None
        fetched = old["fetched_at"]
        if self.at < fetched:
            ns_state = "not_yet"
            ns_expires = fetched + old["ns_ttl"]
            self._step("cache_ns", cut=self.cut, fetched_at=fetched, ttl=old["ns_ttl"],
                       expires_at=ns_expires, state=ns_state, names=list(old["ns"]))
            return {"ns_state": ns_state, "names": (), "addresses": {}}
        ns_expires = fetched + old["ns_ttl"]
        ns_state = "valid" if self.at < ns_expires else "expired"
        self._step("cache_ns", cut=self.cut, fetched_at=fetched, ttl=old["ns_ttl"],
                   expires_at=ns_expires, state=ns_state, names=list(old["ns"]))
        addresses = {}
        for item in old["addresses"]:
            expires = fetched + item["ttl"]
            state = "valid" if self.at < expires else "expired"
            self._step("cache_address", name=item["name"], ip=item["ip"], ttl=item["ttl"],
                       expires_at=expires, state=state)
            if state == "valid":
                addresses[(item["name"], item["ip"])] = item["ttl"]
        return {"ns_state": ns_state,
                "names": old["ns"] if ns_state == "valid" else (),
                "addresses": addresses}

    def owner_zone(self, name):
        endpoint_zones = {zone for zone, _station in self.table.groups}
        candidates = sorted(set(self.view.images.keys()) | endpoint_zones | {self.parent},
                           key=len, reverse=True)
        return next((zone for zone in candidates if inside(name, zone)), None)

    def fetch_referral(self, cut):
        if cut in self.refs:
            return self.refs[cut]
        if cut not in self.pindex.cuts:
            self._step("referral_missing", zone=self.parent, cut=cut)
            self.refs[cut] = None
            return None
        data = referral(self.pindex, cut)
        self._step("referral", zone=self.parent, cut=cut, serial=self.parent_image.serial,
                   identity=self.parent_image.identity, ns=data["ns"], glue=data["glue"])
        self.refs[cut] = data
        return data

    def check_match(self, cut, name, ip):
        active = self.table.active(cut, self.station, self.at)
        if active is None:
            self._step("endpoint_match", zone=cut, station=self.station, name=name, ip=ip,
                       segment=None, ok=False, reason="no_endpoint_segment")
            return False
        ok = any(endpoint_ns["name"] == name and ip in endpoint_ns["addresses"]
                 for endpoint_ns in active["ns"])
        self._step("endpoint_match", zone=cut, station=self.station, name=name, ip=ip,
                   segment=[active["from"], active["to"]], ok=ok)
        return ok

    def query_addresses(self, owner, name):
        """沿已建立的 owner 权威路径查询 NS 主机地址；返回 [(ip, ttl, source)]。"""
        channel = self.channels.get(owner)
        channel_ip = channel[0]["ip"] if channel else None
        answers = []
        image = self.view.images.get(owner)
        if image is not None:
            for kind in ("A", "AAAA"):
                result = self.view.ask(owner, Question(name, kind))
                if result.get("status") == "answer" and "record" in result:
                    record = result["record"]
                    for ip in record["values"]:
                        answers.append((ip, record["ttl"], "zone_image"))
            self._step("address_query", name=name, owner=owner, via=channel_ip,
                       source="zone_image", answers=[ip for ip, _ttl, _src in answers])
            return answers
        segment = self.table.active(owner, self.station, self.at)
        if segment is not None:
            for endpoint_ns in segment["ns"]:
                if endpoint_ns["name"] == name:
                    for ip in endpoint_ns["addresses"]:
                        answers.append((ip, None, "endpoint_table"))
        self._step("address_query", name=name, owner=owner, via=channel_ip,
                   source="endpoint_table", answers=[ip for ip, _ttl, _src in answers])
        return answers

    # -- 图遍历 -------------------------------------------------------------

    def reach(self, cut, root_names=None):
        """尝试建立到 cut 的可用端点通道，返回 (ok, matched)。"""
        if cut in self.memo:
            cached = self.memo[cut]
            return cached["ok"], cached.get("match")
        if cut in self.stack:
            index = self.stack.index(cut)
            path = self.stack[index:] + [cut]
            via = self.vias[index:]
            cycle = {"path": path, "via": via}
            self.cycle_found = True
            fingerprint = encode({"path": path, "via": via})
            if fingerprint not in self.cycle_steps:
                self.cycle_steps.add(fingerprint)
                self.cycles.append(cycle)
                if self.cycle is None:
                    self.cycle = cycle
                self._step("cycle", path=path, via=via)
            return False, None
        if len(self.stack) >= MAX_BOOTSTRAP_DEPTH:
            self._step("hop_limit", cut=cut)
            result = {"ok": False, "reason": "unresolved_ns"}
            self.memo[cut] = result
            return False, None

        self.stack.append(cut)
        ref = self.fetch_referral(cut)
        if ref is None:
            self.stack.pop()
            self.memo[cut] = {"ok": False, "reason": "no_referral"}
            return False, None

        cache_view = self.cache if cut == self.cut and self.persona == "old" else None
        if root_names is not None and cache_view is not None:
            names = list(root_names)
        elif cache_view is not None and cache_view["names"]:
            names = list(cache_view["names"])
        else:
            names = list(ref["ns"]["values"])

        saw_mismatch = False
        saw_unresolved = False
        for name in names:
            candidates = []  # (ip, ttl, source)
            if cache_view is not None:
                for (cname, ip), ttl in cache_view["addresses"].items():
                    if cname == name:
                        candidates.append((ip, ttl, "old_cache"))
            for glue in ref["glue"]:
                if glue["owner"] == name:
                    for ip in glue["values"]:
                        candidates.append((ip, glue["ttl"], "parent_glue"))
            for ip, ttl, source in candidates:
                if self.check_match(cut, name, ip):
                    match = {"zone": cut, "name": name, "ip": ip, "source": source}
                    self.channels.setdefault(cut, []).append({"name": name, "ip": ip})
                    self.stack.pop()
                    self.memo[cut] = {"ok": True, "match": match}
                    return True, match
            if candidates:
                saw_mismatch = True

            # 父区 glue / 旧缓存没有直接打通：跨切 NS 名只能沿已建立路径解析。
            owner = self.owner_zone(name)
            if owner is not None and owner != cut:
                if owner not in self.channels:
                    self.vias.append(name)
                    ok, _match = self.reach(owner)
                    if self.vias and self.vias[-1] == name:
                        self.vias.pop()
                    if not ok:
                        saw_unresolved = True
                        continue
                answers = self.query_addresses(owner, name)
                if not answers:
                    saw_unresolved = True
                    continue
                for ip, ttl, source in answers:
                    if self.check_match(cut, name, ip):
                        match = {"zone": cut, "name": name, "ip": ip, "source": source}
                        self.channels.setdefault(cut, []).append({"name": name, "ip": ip})
                        self.stack.pop()
                        self.memo[cut] = {"ok": True, "match": match}
                        return True, match
                saw_mismatch = True
            elif not candidates:
                saw_unresolved = True

        self.stack.pop()
        if self.cycle_found:
            reason = "bootstrap_cycle"
        elif saw_mismatch:
            reason = "endpoint_mismatch"
        elif self.table.active(cut, self.station, self.at) is None:
            reason = "no_endpoint_data"
        else:
            reason = "unresolved_ns"
        self.failure = reason
        self.memo[cut] = {"ok": False, "reason": reason}
        return False, None

    def solve(self):
        if self.parent_image is None or self.pindex is None:
            self._step("parent_missing", zone=self.parent, station=self.station)
            return self._outcome(False, "parent_missing", None)
        self.seed_pairs()
        self.cache = self.old_cache_view() if self.persona == "old" else None
        root_names = list(self.cache["names"]) if self.cache is not None and self.cache["ns_state"] == "valid" else None
        segment = self.table.active(self.cut, self.station, self.at)
        if segment is None:
            self._step("no_endpoint_segment", zone=self.cut, station=self.station)
            outcome = self._outcome(False, "no_endpoint_data", None)
            return outcome
        ok, match = self.reach(self.cut, root_names=root_names)
        if ok:
            return self._outcome(True, None, match)
        return self._outcome(False, self.failure or "unresolved_ns", None)

    def _outcome(self, reachable, reason, match):
        mode = "fresh"
        cache_state = None
        if self.persona == "old" and self.cache is not None:
            cache_state = self.cache["ns_state"]
            mode = "cached" if cache_state == "valid" else "fresh_fallback"
        return {"persona": self.persona, "mode": mode, "cache_state": cache_state,
                "at": self.at, "reachable": reachable, "status": REACHABLE if reachable else BLOCKED,
                "reason": reason, "reason_text": REASON_LABELS.get(reason) if reason else None,
                "matched": match, "cycle": self.cycle, "cycles": self.cycles,
                "steps": self.steps}


def solve_at(request, table, db, bench, at):
    view = at_station(db, bench, request["station"], at)
    cold = BootstrapSolver(request, table, view, at, "cold").solve()
    old = BootstrapSolver(request, table, view, at, "old").solve() if request["old"] is not None else None
    return cold, old


# ---------------------------------------------------------------------------
# 分段演练入口
# ---------------------------------------------------------------------------

def _signature(outcome):
    if outcome is None:
        return "no-old-record"
    return encode({
        "reachable": outcome["reachable"], "reason": outcome["reason"],
        "matched": outcome["matched"], "cycle": outcome["cycle"], "cycles": outcome["cycles"],
        "mode": outcome["mode"],
        "steps": [(step["kind"], step.get("cut"), step.get("zone"), step.get("name"),
                   step.get("ip"), step.get("ok"), step.get("state"), step.get("serial"),
                   step.get("segment"), step.get("path"), step.get("via"))
                  for step in outcome["steps"]],
    })


def bootstrap_run(db, bench, raw):
    request = read_bootstrap_request(db, bench, raw)
    table = EndpointTable(request["endpoints"])
    boundaries = collect_boundaries(db, bench, request)
    atomic = []
    intervals = list(zip(boundaries, boundaries[1:]))
    if not intervals and request["start"] == request["end"]:
        # 零长度范围按“复验该秒”处理：在该秒求值一次。
        intervals = [(request["start"], request["end"])]
    for left, right in intervals:
        cold, old = solve_at(request, table, db, bench, left)
        atomic.append({"from": left, "to": right, "cold": cold, "old": old,
                       "signature": (_signature(cold), _signature(old))})

    segments = []
    for item in atomic:
        if segments and segments[-1]["signature"] == item["signature"]:
            segments[-1]["to"] = item["to"]
            continue
        segments.append({"from": item["from"], "to": item["to"],
                         "cold": item["cold"], "old": item["old"],
                         "signature": item["signature"]})
    for segment in segments:
        segment.pop("signature", None)
    for item in atomic:
        item.pop("signature", None)

    def ranges(persona_key):
        result = []
        for segment in segments:
            outcome = segment[persona_key]
            if outcome is not None and outcome["reachable"]:
                if result and result[-1][1] == segment["from"]:
                    result[-1][1] = segment["to"]
                else:
                    result.append([segment["from"], segment["to"]])
        return result

    return {
        "bench": bench,
        "parent": request["parent"],
        "delegation": request["cut"],
        "station": request["station"],
        "start": request["start"],
        "end": request["end"],
        "span": request["end"] - request["start"],
        "boundaries": boundaries,
        "evaluated_intervals": len(atomic),
        "segments": segments,
        "reachable_ranges": {"cold": ranges("cold"), "old": ranges("old")},
        "has_old_referral": request["old"] is not None,
    }
