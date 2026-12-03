from nametide.authority.query import read_question
from nametide.canonical import MAX_DOCUMENT_BYTES, encode, fingerprint
from nametide.errors import object_value, require, sequence
from nametide.zone.image import read_image
from nametide.zone.names import domain
from .compare import compare
from .inspect import location


def seal(data):
    capsule = {"version": 1, "station": data["station"], "at": data["at"], "apex": data["apex"],
               "candidate": data["candidate"].json(),
               "images": [data["images"][apex].json() for apex in sorted(data["images"])],
               "queries": [question.json() for question in data["questions"]],
               "result_digest": fingerprint(compare(data))}
    receipt = {"capsule": capsule, "digest": fingerprint(capsule)}
    require(len(encode(receipt).encode()) <= MAX_DOCUMENT_BYTES, "站点交接件超过 8 MiB")
    return receipt


def verify(raw):
    raw = object_value(raw)
    capsule = object_value(raw.get("capsule"))
    require(type(capsule.get("version")) is int and capsule["version"] == 1, "不支持的交接件版本")
    require(raw.get("digest") == fingerprint(capsule), "交接件完整性摘要不符")
    station, at = location(capsule)
    apex = domain(capsule.get("apex"))
    images = [read_image(value) for value in sequence(capsule.get("images"), 64, "封存区")]
    by_apex = {image.apex: image for image in images}
    candidate = read_image(capsule.get("candidate"))
    require(len(by_apex) == len(images) and apex in by_apex and candidate.apex in by_apex, "封存区映像关系无效")
    questions = [read_question(value) for value in sequence(capsule.get("queries"), 100, "封存探针")]
    data = {"station": station, "at": at, "apex": apex, "images": by_apex,
            "candidate": candidate, "questions": questions}
    result = compare(data)
    require(capsule.get("result_digest") == fingerprint(result), "重算结果与交接件摘要不符")
    return {"valid": True, "digest": raw["digest"], "result": result}
