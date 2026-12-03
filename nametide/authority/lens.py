from nametide.errors import Missing
from nametide.zone.index import ZoneIndex
from nametide.zone.names import inside
from .lookup import lookup


class AuthorityLens:
    def __init__(self, images):
        self.images = dict(images)
        self.indices = {}

    def ask(self, apex, question):
        image = self.images.get(apex)
        if image is None:
            raise Missing(f"站点此时未服务 {apex}")
        if apex not in self.indices:
            self.indices[apex] = ZoneIndex.build(image)
        return lookup(image, self.indices[apex], question)

    def zone_for(self, name):
        return max((apex for apex in self.images if inside(name, apex)), key=len, default=None)
