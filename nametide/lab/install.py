from nametide.errors import Conflict, object_value, require, sequence
from nametide.parameters import token
from nametide.store.archive import save_image
from nametide.store.timeline import publish
from nametide.zone.image import read_image


def install(db, raw):
    raw = object_value(raw)
    name = token(raw.get("name"), "工作区标识")
    title = raw.get("title")
    require(isinstance(title, str) and 0 < len(title.strip()) <= 80, "工作区标题须为 1 至 80 字")
    stations = [token(item, "站点") for item in sequence(raw.get("stations"), 16, "站点")]
    require(len(set(stations)) == len(stations), "站点标识重复")
    if db.execute("SELECT 1 FROM benches WHERE name=?", (name,)).fetchone():
        raise Conflict(f"演练 {name} 已存在")
    versions = {}
    db.execute("INSERT INTO benches(name,title) VALUES(?,?)", (name, title.strip()))
    db.executemany("INSERT INTO stations VALUES(?,?)", ((name, station) for station in stations))
    for entry in sequence(raw.get("zones"), 64, "区版本"):
        entry = object_value(entry)
        label = token(entry.get("version"), "区版本标签")
        require(label not in versions, f"重复区版本标签：{label}")
        versions[label] = save_image(db, name, read_image(entry.get("image")))["identity"]
    releases = []
    for record in sequence(raw.get("releases"), 200, "初始发布"):
        record = object_value(record)
        label = token(record.get("version"), "发布版本标签")
        require(label in versions, f"未知区版本标签：{label}")
        releases.append({**record, "identity": versions[label]})
    generation = publish(db, name, 0, releases)
    return {"name": name, "generation": generation, "versions": versions}
