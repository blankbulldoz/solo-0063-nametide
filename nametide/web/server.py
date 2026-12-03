from http.server import ThreadingHTTPServer

from nametide.store.database import Database
from .http import Handler
from .seed import seed


def create_server(path, port, *, demo=True):
    database = Database(path)
    if demo:
        seed(database)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.database = database
    return server
