from nametide.errors import Missing
from nametide.lab.bootstrap import bootstrap_run
from nametide.lab.compare import compare, comparison_input
from nametide.lab.inspect import observe
from nametide.lab.install import install
from nametide.lab.receipt import seal, verify
from nametide.lab.replay import replay
from nametide.store.archive import get_image, inventory, save_image
from nametide.store.benches import bench_row, list_benches, station_names
from nametide.store.handoffs import download, save
from nametide.store.timeline import publish, timeline
from nametide.zone.image import read_image
from .paths import EXAMPLES

WRITES = {"images", "releases", "handoffs"}
EXAMPLE_FILES = {
    "example": "tideline.json",
    "bootstrap-sample": "bootstrap-ring.json",
    "ringline-bundle": "ringline.json",
}


def get(database, path):
    with database.connection() as db:
        if path == ["benches"]:
            return {"benches": list_benches(db)}
        if len(path) == 1 and path[0] in EXAMPLE_FILES:
            return (EXAMPLES / EXAMPLE_FILES[path[0]]).read_bytes()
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
        if action in ("bootstrap", "bootstrap-drill"):
            return bootstrap_run(db, bench, body)
        if action == "handoffs":
            receipt = seal(comparison_input(db, bench, body))
            save(db, bench, receipt)
            return receipt
    raise Missing("未找到接口")
