"""Launch the pinned web-search-fast HTTP service without GeoIP downloads.

The original project is unchanged. Its public search engine and browser lifecycle
are reused; small local pools avoid its 18/36-tab defaults on a desktop host.
"""

import argparse
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--port", type=int, default=8897)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(args.repo).resolve()))
    from src import config

    original = config.get_config

    def local_config():
        value = original()
        value.browser.geoip = False
        value.browser.geo_fingerprint = False
        return value

    config.get_config = local_config
    from src.mcp_server import main as serve

    sys.argv = [sys.argv[0], "--transport", "http", "--host", "127.0.0.1", "--port", str(args.port)]
    serve()


if __name__ == "__main__":
    main()
