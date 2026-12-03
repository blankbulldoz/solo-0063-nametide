from nametide.authority.chain import follow
from nametide.authority.query import read_question
from nametide.errors import object_value, require, sequence
from nametide.resolver import ObserverCache
from nametide.store.benches import station_names
from nametide.store.view import at_station
from nametide.zone.names import domain
from .inspect import location


def replay(db, bench, raw):
    raw = object_value(raw)
    events = sequence(raw.get("events"), 200, "观察事件")
    previous = -1
    observations = []
    cache = ObserverCache()
    views = {}
    stations = set(station_names(db, bench))
    for event in events:
        station, at = location(event)
        require(at >= previous, "回放事件须按秒递增，同秒按输入次序执行")
        require(station in stations, f"未知站点：{station}")
        previous = at
        apex = domain(event.get("apex"))
        question = read_question(event.get("query"))
        cached = cache.lookup(apex, question, at)
        hit = cached is not None
        if not hit:
            key = (station, at)
            if key not in views:
                views[key] = at_station(db, bench, station, at)
            answer = follow(views[key], apex, question)
            cached = cache.remember(apex, question, at, station, answer)
        observations.append({"at": at, "station": station, "query": question.json(),
                             **cached.observation(at, hit)})
    return {"events": observations}
