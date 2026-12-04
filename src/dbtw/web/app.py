"""The Flask app of `dbtw web`: the guide at `/guide/`, and the server.

`create_app` makes the app over one `GuideState`. `/` sends the browser to the
guide. Everything else is the guide blueprint (`dbtw.web.guide`).

This is the one module of the package that the CLI imports after
`require_flask`, so `dbtw convert` and `dbtw.web` itself import without Flask.
"""

from __future__ import annotations

import sys
import webbrowser

from flask import Flask, redirect, url_for
from werkzeug.wrappers.response import Response

from dbtw.web.guide import GuideState, guide_blueprint


def create_app(state: GuideState) -> Flask:
    """The app that serves the guide over `state`.

    Keyed by nothing (spec 4.1): this is a local tool for one person, and a
    second tab is a second view of the same work.
    """
    app = Flask(__name__)
    app.config["dbtw_guide"] = state
    app.register_blueprint(guide_blueprint())

    @app.get("/")
    def root() -> Response:
        return redirect(url_for("guide.home"))

    return app


def serve(app: Flask, host: str, port: int, open_browser: bool, path: str = "/") -> None:
    """Serve the guide until the person stops it.

    The socket is bound before the address is printed or a browser opened, so
    a port already in use is an error the person reads on their terminal, and
    the address printed is the one actually bound (`--port 0` asks the
    operating system to choose).

    The address goes to stderr, so stdout keeps the one line this command
    prints. `host` is the caller's; the CLI gives the loopback address.
    """
    # Werkzeug is Flask's own dependency.
    from werkzeug.serving import make_server

    server = make_server(host, port, app)
    url = f"http://{host}:{server.server_port}{path}"
    print(f"Serving the guide at {url} — press Ctrl-C to stop.", file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        # Ctrl-C is how a local server is stopped, not a failure to report.
        server.server_close()
