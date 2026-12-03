from nametide.authority.chain import follow
from nametide.authority.query import read_question
from nametide.errors import object_value, require
from nametide.parameters import second, token
from nametide.store.view import at_station
from nametide.zone.names import domain


def location(raw):
    raw = object_value(raw)
    return token(raw.get("station"), "站点"), second(raw.get("at"))


def observe(db, bench, raw):
    station, at = location(raw)
    lens = at_station(db, bench, station, at)
    apex = domain(raw.get("apex"))
    question = read_question(raw.get("query"))
    mode = raw.get("mode", "authority")
    require(mode in ("authority", "chain"), "未知查询模式")
    response = follow(lens, apex, question) if mode == "chain" else lens.ask(apex, question)
    return {"station": station, "at": at, "response": response}
