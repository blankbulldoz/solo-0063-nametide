from nametide.authority.chain import follow
from nametide.authority.lens import AuthorityLens
from nametide.authority.query import read_question
from nametide.errors import require, sequence
from nametide.store.archive import get_image
from nametide.store.view import at_station
from nametide.zone.names import domain
from .inspect import location


def dns_projection(reply):
    # Zone fingerprints and synthesis provenance are separate from visible DNS records.
    keys = ("status", "record", "negative_ttl", "referral")
    return {"status": reply["status"], "hops": [{key: hop[key] for key in keys if key in hop}
                                               for hop in reply["hops"]]}


def matrix(images, candidate, apex, questions):
    base = AuthorityLens(images)
    revised = AuthorityLens({**images, candidate.apex: candidate})
    rows = []
    for question in questions:
        before, after = follow(base, apex, question), follow(revised, apex, question)
        change = "same"
        if dns_projection(before) != dns_projection(after):
            change = "dns"
        elif before != after:
            change = "evidence"
        rows.append({"query": question.json(), "change": change, "before": before, "after": after})
    return rows


def comparison_input(db, bench, raw):
    station, at = location(raw)
    candidate_id = raw.get("candidate")
    require(isinstance(candidate_id, str), "请选择候选区版本")
    candidate = get_image(db, bench, candidate_id)
    apex = domain(raw.get("apex"))
    images = at_station(db, bench, station, at).images
    require(apex in images and candidate.apex in images, "起始区和候选区必须已在该站点服务")
    questions = [read_question(value) for value in sequence(raw.get("queries"), 100, "探针")]
    return {"station": station, "at": at, "apex": apex, "images": images, "candidate": candidate,
            "questions": questions}


def compare(data):
    return {"station": data["station"], "at": data["at"], "candidate": data["candidate"].identity,
            "rows": matrix(data["images"], data["candidate"], data["apex"], data["questions"])}
