from dataclasses import dataclass


@dataclass(frozen=True)
class CachedReply:
    status: str
    fetched_at: int
    expires_at: int
    station: str
    answer: dict

    def observation(self, second, hit):
        return {"cache": "hit" if hit else "miss", "fetched_at": self.fetched_at,
                "source_station": self.station, "expires_at": self.expires_at,
                "remaining": self.expires_at - second, "response": self.answer}


class ObserverCache:
    def __init__(self):
        self.entries = {}

    def lookup(self, apex, question, second):
        for key in ((apex, question.name, None), (apex, question.name, question.kind)):
            entry = self.entries.get(key)
            if entry and second < entry.expires_at:
                return entry
            self.entries.pop(key, None)
        return None

    def remember(self, apex, question, second, station, answer):
        entry = CachedReply(answer["status"], second, second + answer["ttl"], station, answer)
        if answer["ttl"]:
            name_error = answer["status"] == "nxdomain" and len(answer["hops"]) == 1
            key = (apex, question.name, None if name_error else question.kind)
            if name_error:
                for prior in tuple(self.entries):
                    if prior[:2] == key[:2]:
                        del self.entries[prior]
            self.entries[key] = entry
        return entry
