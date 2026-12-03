from dataclasses import asdict, dataclass
import ipaddress

from nametide.errors import Rejected, integer, object_value, require, sequence
from .names import domain, inside

TYPES = frozenset({"A", "AAAA", "NS", "CNAME", "TXT"})
MAX_TTL = 86400 * 30


@dataclass(frozen=True)
class RRSet:
    owner: str
    kind: str
    ttl: int
    values: tuple[str, ...]

    def json(self):
        return {**asdict(self), "values": list(self.values)}


def record_type(value):
    require(isinstance(value, str) and value.upper() in TYPES, "记录类型需为 A、AAAA、NS、CNAME 或 TXT")
    return value.upper()


def rdata(kind, value):
    require(isinstance(value, str), "记录值必须是字符串")
    if kind in {"NS", "CNAME"}:
        return domain(value)
    if kind in {"A", "AAAA"}:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as exc:
            raise Rejected("记录地址无效") from exc
        require(address.version == (4 if kind == "A" else 6) and "%" not in value, "地址族和记录类型不匹配")
        return str(address)
    require(len(value.encode()) <= 255, "TXT 单值最多 255 字节")
    return value


def read_record(raw, apex):
    raw = object_value(raw)
    owner = domain(raw.get("owner"), wildcard=True)
    require(inside(owner, apex), "记录所有者须在区内")
    kind = record_type(raw.get("kind"))
    values = tuple(sorted({rdata(kind, v) for v in sequence(raw.get("values"), 32, "记录值")}))
    require(kind != "CNAME" or len(values) == 1, "CNAME 必须指向单个目标")
    require(kind != "NS" or not owner.startswith("*."), "演练区禁止以通配名定义委派")
    return RRSet(owner, kind, integer(raw.get("ttl"), MAX_TTL, "记录 TTL"), values)
