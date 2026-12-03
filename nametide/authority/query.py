from dataclasses import dataclass

from nametide.errors import object_value
from nametide.zone.names import domain
from nametide.zone.records import record_type


@dataclass(frozen=True)
class Question:
    name: str
    kind: str

    def json(self):
        return {"name": self.name, "kind": self.kind}


def read_question(raw):
    raw = object_value(raw)
    return Question(domain(raw.get("name"), wildcard=True), record_type(raw.get("kind")))
