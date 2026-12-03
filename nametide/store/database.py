from contextlib import closing, contextmanager
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS benches (
    name TEXT PRIMARY KEY, title TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS stations (
    bench TEXT NOT NULL REFERENCES benches(name), name TEXT NOT NULL,
    PRIMARY KEY (bench, name)
);
CREATE TABLE IF NOT EXISTS images (
    bench TEXT NOT NULL REFERENCES benches(name), identity TEXT NOT NULL,
    apex TEXT NOT NULL, serial INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (bench, identity)
);
CREATE TABLE IF NOT EXISTS releases (
    bench TEXT NOT NULL, station TEXT NOT NULL, apex TEXT NOT NULL, at INTEGER NOT NULL,
    identity TEXT NOT NULL, generation INTEGER NOT NULL,
    PRIMARY KEY (bench, station, apex, at),
    FOREIGN KEY (bench, station) REFERENCES stations(bench, name),
    FOREIGN KEY (bench, identity) REFERENCES images(bench, identity)
);
CREATE TABLE IF NOT EXISTS handoffs (
    bench TEXT NOT NULL REFERENCES benches(name), identity TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (bench, identity)
);
"""


class Database:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
