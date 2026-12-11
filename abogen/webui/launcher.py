"""Start Author's Assistant and open the editor in the browser.

``authors-assistant`` runs the web app on this computer only (127.0.0.1) and
opens http://127.0.0.1:8808/editor/. If it is already running, it just opens
the browser.
"""

from __future__ import annotations

import argparse
import os
import threading
import urllib.request
import webbrowser
from typing import List, Optional


def _already_running(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "api/projects", timeout=1.5) as response:
            return response.status == 200
    except Exception:
        return False


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="authors-assistant",
        description="Author's Assistant: listen to your manuscript, edit it, and re-record what changed.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("AUTHORS_ASSISTANT_HOST", "127.0.0.1"),
        help="Address to listen on. Keep 127.0.0.1 unless other computers should reach it.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("AUTHORS_ASSISTANT_PORT", os.environ.get("ABOGEN_PORT", "8808"))),
    )
    parser.add_argument("--no-browser", action="store_true", help="Don't open the browser.")
    args = parser.parse_args(argv)

    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    url = f"http://{shown_host}:{args.port}/editor/"

    if _already_running(url):
        print(f"Author's Assistant is already running at {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return

    from abogen.utils import setup_console_logging
    from abogen.webui.app import create_app

    setup_console_logging()
    # The request log and the "development server" warning mean nothing to
    # an author; keep the window quiet unless something goes wrong.
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    import flask.cli as flask_cli

    flask_cli.show_server_banner = lambda *_args, **_kwargs: None

    application = create_app()
    print()
    print("  Author's Assistant · Powered by Abogen")
    print(f"  Open {url} in your browser. Close this window to quit.")
    print()
    if not args.no_browser:
        threading.Timer(1.2, webbrowser.open, (url,)).start()
    application.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":  # pragma: no cover
    main()
