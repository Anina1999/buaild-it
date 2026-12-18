"""`python -m app`: recover the state from the data directory, then serve on `PORT`."""
import os

from .http_server import Server
from .service import App


def main() -> None:
    """Recovery finishes before the listener opens, so /health is 200 only when ready."""
    app = App(os.environ.get("DATA_DIR", "/var/lib/exposure"))
    server = Server(int(os.environ.get("PORT", "8080")), app)
    print(f"exposure: serving on port {server.server_address[1]}", flush=True)
    server.serve_forever()


main()
