"""Container healthcheck. Sends the bearer token when one is configured.

The token comes from DICTAPHONE_TOKEN, or from the ``token`` line in the
config file. A loopback bind with an empty token is checked without a header.
"""

from __future__ import annotations

import os
import pathlib
import re
import urllib.request

_TOKEN = re.compile(r'(?m)^token = "(.*)"$')


def main() -> None:
    port = os.environ.get("DICTAPHONE_PORT", "8765")
    token = os.environ.get("DICTAPHONE_TOKEN", "").strip()
    if not token:
        path = pathlib.Path(os.environ.get("DICTAPHONE_CONFIG", "/data/config.toml"))
        if path.is_file():
            match = _TOKEN.search(path.read_text(encoding="utf-8"))
            token = match.group(1) if match else ""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1/health",
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=4) as response:
        response.read()


if __name__ == "__main__":
    main()
