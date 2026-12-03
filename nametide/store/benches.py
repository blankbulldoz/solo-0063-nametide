from nametide.errors import Missing


def bench_row(db, name):
    row = db.execute("SELECT * FROM benches WHERE name=?", (name,)).fetchone()
    if row is None:
        raise Missing(f"未找到演练 {name}")
    return dict(row)


def station_names(db, bench):
    return [row["name"] for row in db.execute("SELECT name FROM stations WHERE bench=? ORDER BY name", (bench,))]


def list_benches(db):
    return [dict(row) for row in db.execute("SELECT * FROM benches ORDER BY name")]
