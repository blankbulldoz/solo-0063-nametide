from nametide.authority.lens import AuthorityLens
from nametide.errors import Missing
from .archive import get_image
from .benches import station_names


def at_station(db, bench, station, at):
    if station not in station_names(db, bench):
        raise Missing(f"工作区没有站点 {station}")
    rows = db.execute("""SELECT apex,identity FROM (
        SELECT apex,identity,ROW_NUMBER() OVER(PARTITION BY apex ORDER BY at DESC) AS priority
        FROM releases WHERE bench=? AND station=? AND at<=?
        ) WHERE priority=1 ORDER BY apex""", (bench, station, at))
    return AuthorityLens({row["apex"]: get_image(db, bench, row["identity"]) for row in rows})
