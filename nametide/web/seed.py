import json

from nametide.lab.install import install
from nametide.store.benches import list_benches
from .paths import EXAMPLES


def seed(db):
    with db.connection(write=True) as connection:
        if list_benches(connection):
            return
        with (EXAMPLES / "tideline.json").open(encoding="utf-8") as source:
            install(connection, json.load(source))
