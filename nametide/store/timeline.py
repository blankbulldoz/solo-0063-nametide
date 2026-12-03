from dataclasses import dataclass

from nametide.errors import Conflict, integer, object_value, require, sequence
from nametide.parameters import second, token
from nametide.zone.serial import relation
from .archive import get_image
from .benches import bench_row, station_names


@dataclass(frozen=True)
class Release:
    station: str
    at: int
    identity: str


def read_release(raw):
    raw = object_value(raw)
    identity = raw.get("identity")
    require(isinstance(identity, str) and len(identity) == 64, "发布需要区版本指纹")
    return Release(token(raw.get("station"), "站点"), second(raw.get("at")), identity)


def publish(db, bench, expected, releases):
    generation = bench_row(db, bench)["generation"]
    if integer(expected, 2**31 - 1, "工作区代次") != generation:
        raise Conflict("工作区代次已变化，请刷新发布时间线")
    stations = set(station_names(db, bench))
    entries = [read_release(row) for row in sequence(releases, 200, "发布项")]
    generation += 1
    for release in entries:
        require(release.station in stations, f"未知站点：{release.station}")
        image = get_image(db, bench, release.identity)
        head = db.execute("""SELECT r.at, i.serial FROM releases r JOIN images i
            ON i.bench=r.bench AND i.identity=r.identity
            WHERE r.bench=? AND r.station=? AND r.apex=? ORDER BY r.at DESC LIMIT 1""",
                          (bench, release.station, image.apex)).fetchone()
        if head is not None:
            if release.at <= head["at"]:
                raise Conflict(f"{release.station} 的 {image.apex} 发布刻度必须递增")
            direction = relation(head["serial"], image.serial)
            if direction != "forward":
                reason = {"equal": "相同", "ambiguous": "半圈差，顺序未定义", "backward": "后退"}[direction]
                raise Conflict(f"{release.station} 的 {image.apex} 序列：{reason}")
        if head is None:
            count = db.execute("SELECT COUNT(DISTINCT apex) FROM releases WHERE bench=? AND station=?",
                               (bench, release.station)).fetchone()[0]
            require(count < 64, "每站最多服务 64 个权威区")
        db.execute("INSERT INTO releases VALUES(?,?,?,?,?,?)",
                   (bench, release.station, image.apex, release.at, release.identity, generation))
    db.execute("UPDATE benches SET generation=? WHERE name=?", (generation, bench))
    return generation


def timeline(db, bench):
    return [dict(row) for row in db.execute("""SELECT r.station,r.at,r.apex,r.identity,r.generation,i.serial
        FROM releases r JOIN images i ON i.bench=r.bench AND i.identity=r.identity
        WHERE r.bench=? ORDER BY r.at,r.station,r.apex""", (bench,))]
