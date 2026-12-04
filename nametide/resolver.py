from dataclasses import dataclass

from nametide.authority.chain import CACHEABLE, MAX_HOPS, hop_ttl
from nametide.authority.query import Question


@dataclass(frozen=True)
class CachedHop:
    status: str
    fetched_at: int
    expires_at: int
    station: str
    hop: dict

    def segment(self):
        return {"cache": "hit", "fetched_at": self.fetched_at, "source_station": self.station,
                "expires_at": self.expires_at, "hop": self.hop}


class ObserverCache:
    """Per-hop resolver cache keyed by queried name and type.

    Entries are independent of the requesting station: a hop fetched from one
    station keeps answering later requests from other stations while it stays
    live, and its source station is preserved. Name errors are stored per name
    (kind=None) so they can answer other types of the same name, while NODATA
    and positive records stay bound to their type. Expiry uses a half-open
    interval: a record fetched at s with TTL t is live while second < s + t.
    """

    def __init__(self):
        self.entries = {}

    @staticmethod
    def _keys(question):
        return (question.name, None), (question.name, question.kind)

    def lookup(self, question, second):
        for key in self._keys(question):
            entry = self.entries.get(key)
            if entry and second < entry.expires_at:
                return entry
            self.entries.pop(key, None)
        return None

    def remember(self, question, second, station, hop):
        ttl = hop_ttl(hop)
        if not ttl:
            return None
        name_error = hop["status"] == "nxdomain"
        key = (question.name, None if name_error else question.kind)
        if name_error:
            for prior in tuple(self.entries):
                if prior[0] == key[0]:
                    del self.entries[prior]
        entry = CachedHop(hop["status"], second, second + ttl, station, hop)
        self.entries[key] = entry
        return entry

    def walk(self, lens, apex, question, second, station):
        """Resolve a question, fetching only the hops that are missing or stale."""
        current = question
        hops, segments, visited = [], [], set()
        for _ in range(MAX_HOPS):
            zone = apex if not hops else lens.zone_for(current.name)
            if zone is None:
                return self._reply("external_target", current, hops, segments)
            marker = (zone, current.name)
            if marker in visited:
                return self._reply("alias_loop", current, hops, segments)
            visited.add(marker)
            entry = self.lookup(current, second)
            if entry is None:
                hop = lens.ask(zone, current)
                hops.append(hop)
                if hop["status"] in CACHEABLE:
                    self.remember(current, second, station, hop)
                segments.append({"cache": "miss", "fetched_at": second, "source_station": station,
                                 "expires_at": second + hop_ttl(hop) if hop_ttl(hop) else None,
                                 "hop": hop})
            else:
                hop = entry.hop
                hops.append(hop)
                segments.append(entry.segment())
            if hop["status"] != "alias":
                return self._reply(hop["status"], current, hops, segments)
            current = Question(hop["record"]["values"][0], question.kind)
        return self._reply("hop_limit", current, hops, segments)

    @staticmethod
    def _reply(status, current, hops, segments):
        ttl = min((hop_ttl(hop) for hop in hops), default=0) if status in CACHEABLE else 0
        return {"status": status, "hops": hops, "ttl": ttl, "target": current.name,
                "segments": segments}
