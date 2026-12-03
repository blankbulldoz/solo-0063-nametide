import json

from nametide.canonical import encode
from nametide.errors import Missing


def save(db, bench, receipt):
    identity = receipt["digest"]
    db.execute("INSERT OR IGNORE INTO handoffs VALUES(?,?,?)", (bench, identity, encode(receipt)))
    return identity


def download(db, bench, identity):
    row = db.execute("SELECT body FROM handoffs WHERE bench=? AND identity=?", (bench, identity)).fetchone()
    if row is None:
        raise Missing("找不到该交接件")
    return json.loads(row["body"])
