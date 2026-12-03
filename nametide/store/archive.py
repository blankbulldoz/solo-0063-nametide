import json

from nametide.canonical import encode
from nametide.errors import Missing
from nametide.zone.image import read_image


def save_image(db, bench, image):
    db.execute("INSERT OR IGNORE INTO images VALUES(?,?,?,?,?)",
               (bench, image.identity, image.apex, image.serial, encode(image.json())))
    return {"identity": image.identity, "apex": image.apex, "serial": image.serial}


def get_image(db, bench, identity):
    row = db.execute("SELECT body FROM images WHERE bench=? AND identity=?", (bench, identity)).fetchone()
    if row is None:
        raise Missing("该工作区没有这个区版本")
    return read_image(json.loads(row["body"]))


def inventory(db, bench):
    return [dict(row) for row in db.execute(
        "SELECT identity,apex,serial FROM images WHERE bench=? ORDER BY apex,serial,identity", (bench,))]
