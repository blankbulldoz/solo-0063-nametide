from .query import Question

MAX_HOPS = 16
# Alias hops carry their own TTL and are cached independently so that only the
# expired hop of a chain needs refetching; referral/loop/external results are
# terminal failures with ttl 0 and never enter the cache.
CACHEABLE = {"answer", "nodata", "nxdomain", "alias"}


def hop_ttl(hop):
    if "record" in hop:
        return hop["record"]["ttl"]
    if "negative_ttl" in hop:
        return hop["negative_ttl"]
    return 0


def follow(lens, start, question):
    apex, current = start, question
    hops, visited, durations = [], set(), []
    for _ in range(MAX_HOPS):
        key = (apex, current.name)
        if key in visited:
            return {"status": "alias_loop", "hops": hops, "ttl": 0, "target": current.name}
        visited.add(key)
        result = lens.ask(apex, current)
        hops.append(result)
        status = result["status"]
        if "record" in result:
            durations.append(result["record"]["ttl"])
        if "negative_ttl" in result:
            durations.append(result["negative_ttl"])
        if status != "alias":
            ttl = min(durations) if status in CACHEABLE else 0
            return {"status": status, "hops": hops, "ttl": ttl, "target": current.name}
        current = Question(result["record"]["values"][0], question.kind)
        apex = lens.zone_for(current.name)
        if apex is None:
            return {"status": "external_target", "hops": hops, "ttl": 0, "target": current.name}
    return {"status": "alias_loop" if (apex, current.name) in visited else "hop_limit",
            "hops": hops, "ttl": 0, "target": current.name}
