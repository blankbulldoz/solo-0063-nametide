from nametide.errors import Missing
from nametide.lab.compare import compare, comparison_input
from nametide.lab.inspect import observe
from nametide.lab.install import install
from nametide.lab.receipt import seal, verify
from nametide.lab.rehearsal import rehearse
from nametide.lab.replay import replay
from nametide.store.archive import get_image, inventory, save_image
from nametide.store.benches import bench_row, list_benches, station_names
from nametide.store.handoffs import download, save
from nametide.store.timeline import publish, timeline
from nametide.zone.image import read_image
from .paths import EXAMPLES

WRITES = {"images", "releases", "handoffs"}


def rehearsal_example(db, bench):
    """生成一份已填入封存指纹的潮线 www 切换排程样例（只读）。"""
    images = inventory(db, bench)
    wanted = {
        ("vault.tidal.test.", 10): "vault",
        ("tidal.test.", 0): "parent",
        ("relay.tidal.test.", 81): "relay",
    }
    ident = {}
    for row in images:
        key = (row["apex"], row["serial"])
        if key in wanted:
            ident[wanted[key]] = row["identity"]
    if len(ident) != 3:
        raise Missing("当前工作区缺少 vault-new/parent-new/relay-new 封存版本，无法生成潮线样例")
    stations = station_names(db, bench)
    steps = [{
        "station": station,
        "prepare": [100, 105, 110], "prepare_images": [ident["vault"]],
        "repoint": [115, 120, 130, 140], "repoint_images": [ident["parent"]],
        "retire": [150, 160, 170, 180], "retire_images": [ident["relay"]],
    } for station in stations]
    return {
        "baseline_at": 0,
        "apex": "tidal.test.",
        "query": {"name": "www.tidal.test.", "kind": "A"},
        "steps": steps,
        "prefix": [{"station": stations[0], "at": 105, "apex": "tidal.test.",
                    "query": {"name": "www.tidal.test.", "kind": "A"}}],
        "reviews": [
            {"at": 125, "stations": list(stations)},
            {"at": 145, "stations": list(reversed(stations))},
            {"at": 175, "stations": list(stations)},
        ],
    }


def get(database, path):
    with database.connection() as db:
        if path == ["benches"]:
            return {"benches": list_benches(db)}
        if path == ["example"]:
            return (EXAMPLES / "tideline.json").read_bytes()
        if len(path) < 2 or path[0] != "benches":
            raise Missing("未找到接口")
        bench, detail = path[1], path[2:]
        info = bench_row(db, bench)
        if not detail:
            return {**info, "stations": station_names(db, bench), "images": inventory(db, bench),
                    "releases": timeline(db, bench)}
        if len(detail) == 2 and detail[0] == "images":
            return get_image(db, bench, detail[1]).json()
        if len(detail) == 2 and detail[0] == "handoffs":
            return download(db, bench, detail[1])
        if detail == ["rehearsal-example"]:
            return rehearsal_example(db, bench)
    raise Missing("未找到接口")


def post(database, path, body):
    if path == ["verify"]:
        return verify(body)
    if path == ["benches"]:
        with database.connection(write=True) as db:
            return install(db, body)
    if len(path) != 3 or path[0] != "benches":
        raise Missing("未找到接口")
    bench, action = path[1:]
    with database.connection(write=action in WRITES) as db:
        bench_row(db, bench)
        if action == "images":
            return save_image(db, bench, read_image(body))
        if action == "releases":
            return {"generation": publish(db, bench, body.get("expected"), body.get("releases"))}
        if action == "observe":
            return observe(db, bench, body)
        if action == "compare":
            return compare(comparison_input(db, bench, body))
        if action == "replay":
            return replay(db, bench, body)
        if action == "rehearsal":
            return rehearse(db, bench, body)
        if action == "handoffs":
            receipt = seal(comparison_input(db, bench, body))
            save(db, bench, receipt)
            return receipt
    raise Missing("未找到接口")
