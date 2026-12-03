from nametide.zone.names import inside


def referral(index, cut):
    ns = index.records[cut]["NS"]
    glue = []
    for target in ns.values:
        if inside(target, cut):
            records = index.records.get(target, {})
            glue.extend(records[kind].json() for kind in ("A", "AAAA") if kind in records)
    return {"cut": cut, "ns": ns.json(), "glue": glue}
