from nametide.zone.index import ZoneIndex
from nametide.zone.names import inside
from .referral import referral


def lookup(image, index: ZoneIndex, question):
    name, kind = question.name, question.kind
    result = {"zone": image.apex, "revision": image.identity, "serial": image.serial,
              "question": question.json()}
    if not inside(name, image.apex):
        return {**result, "status": "outside", "reason": "outside_zone"}
    cut = index.delegation(name)
    if cut:
        return {**result, "status": "referral", "reason": "zone_cut", "referral": referral(index, cut)}
    closest = index.encloser(name)
    source = name if closest == name else "*." + closest
    details = {**result, "closest": closest, "source": source if source in index.existing else None}
    rrsets = index.records.get(source, {})
    record = rrsets.get(kind) or rrsets.get("CNAME")
    if record:
        status = "alias" if record.kind == "CNAME" and kind != "CNAME" else "answer"
        return {**details, "status": status, "reason": "exact" if source == name else "wildcard",
                "record": {**record.json(), "owner": name}}
    status = "nodata" if source in index.existing else "nxdomain"
    if status == "nxdomain":
        reason = "no_synthesis_source"
    elif source not in index.records:
        reason = "empty_nonterminal"
    else:
        reason = "missing_type"
    return {**details, "status": status, "reason": reason,
            "negative_ttl": min(image.soa_ttl, image.negative_minimum)}
