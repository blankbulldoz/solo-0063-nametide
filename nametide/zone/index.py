from dataclasses import dataclass

from .names import ancestors


@dataclass
class ZoneIndex:
    apex: str
    records: dict
    existing: frozenset
    cuts: frozenset

    @classmethod
    def build(cls, image):
        records = {}
        existing = {image.apex}
        for result in image.records:
            records.setdefault(result.owner, {})[result.kind] = result
            existing.update(ancestors(result.owner, image.apex))
        cuts = frozenset(owner for owner, rrsets in records.items() if owner != image.apex and "NS" in rrsets)
        return cls(image.apex, records, frozenset(existing), cuts)

    def encloser(self, owner):
        return next(parent for parent in ancestors(owner, self.apex) if parent in self.existing)

    def delegation(self, owner):
        # The first cut walked from the apex hides any deeper cuts in the same image.
        return next((parent for parent in reversed(tuple(ancestors(owner, self.apex))) if parent in self.cuts), None)
