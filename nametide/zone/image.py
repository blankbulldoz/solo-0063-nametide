from dataclasses import dataclass
from functools import cached_property

from nametide.canonical import fingerprint
from nametide.errors import integer, object_value, require, sequence
from .names import domain
from .records import MAX_TTL, RRSet, read_record
from .serial import read_serial


@dataclass(frozen=True)
class ZoneImage:
    apex: str
    serial: int
    soa_ttl: int
    negative_minimum: int
    records: tuple[RRSet, ...]

    @cached_property
    def identity(self):
        return fingerprint(self.json())

    def json(self):
        return {"apex": self.apex, "serial": self.serial, "soa_ttl": self.soa_ttl,
                "negative_minimum": self.negative_minimum, "records": [r.json() for r in self.records]}


def read_image(raw):
    raw = object_value(raw)
    apex = domain(raw.get("apex"))
    records = sorted((read_record(r, apex) for r in sequence(raw.get("records"), 2000, "RRset")),
                     key=lambda record: (record.owner, record.kind))
    owners = {}
    for record in records:
        types = owners.setdefault(record.owner, set())
        require(record.kind not in types, f"重复 RRset：{record.owner} {record.kind}")
        types.add(record.kind)
    require("NS" in owners.get(apex, ()), "区顶点需要 NS 记录")
    for owner, types in owners.items():
        require("CNAME" not in types or (len(types) == 1 and owner != apex), f"CNAME 不得和其他记录共存：{owner}")
    return ZoneImage(apex, read_serial(raw.get("serial")), integer(raw.get("soa_ttl"), MAX_TTL, "SOA TTL"),
                     integer(raw.get("negative_minimum"), MAX_TTL, "SOA MINIMUM"), tuple(records))
