"""`python -m app`: recover the state from the data directory, then serve on `PORT`."""
import gc
import os

from .http_server import Server
from .service import App


def main() -> None:
    """Recovery finishes before the listener opens, so /health is 200 only when ready. A
    request allocates many short-lived objects: young collections are made rarer."""
    gc.set_threshold(50_000, 20, 100)
    app = App(os.environ.get("DATA_DIR", "/var/lib/exposure"))
    server = Server(int(os.environ.get("PORT", "8080")), app)
    print(f"exposure: serving on port {server.server_address[1]}", flush=True)
    server.serve_forever()


main()
