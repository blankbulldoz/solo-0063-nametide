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
        key = (station, at)
        if key not in views:
            views[key] = at_station(db, bench, station, at)
        lens = views[key]
        answer = cache.walk(lens, apex, question, at, station)
        segments = answer["segments"]
        states = [segment["cache"] for segment in segments]
        overall = "hit" if states and all(state == "hit" for state in states) else (
            "miss" if all(state == "miss" for state in states) else "partial")
        stations_seen = [segment["source_station"] for segment in segments]
        fetched = [segment["fetched_at"] for segment in segments]
        boundaries = [segment["expires_at"] for segment in segments
                      if segment["expires_at"] is not None]
        expires_at = min(boundaries) if boundaries else None
        observations.append({
            "at": at,
            "station": station,
            "query": question.json(),
            "cache": overall,
            "fetched_at": min(fetched),
            "source_station": stations_seen[0] if len(set(stations_seen)) == 1 else None,
            "source_stations": stations_seen,
            "expires_at": expires_at,
            "remaining": (expires_at - at) if expires_at is not None else None,
            "segments": segments,
            "response": {key: value for key, value in answer.items() if key != "segments"},
        })
    return {"events": observations}
