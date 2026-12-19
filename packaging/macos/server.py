"""Starts the bundled OpenViking server for OpenViking.app.

Only what an app needs around the server belongs here. How OpenViking behaves is
decided in the server itself.

The app holds the write end of our stdin. When it quits or crashes we read EOF
and shut down, so no server is ever left behind. The server restarts itself with
os.execv, which re-runs this file with the same stdin.
"""

import json
import os
import secrets
import signal
import socket
import sys
import threading
import time
from pathlib import Path

DEFAULT_PORT = 1933  # the server's own default, which MCP clients expect


def stop_when_app_exits() -> None:
    while os.read(0, 4096):
        pass
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(8)
    os._exit(1)


def port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def write_config(path: Path, config: dict) -> None:
    new = path.with_name(f".{path.name}.new")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(config, f, indent=2)
    os.replace(new, path)


def create_config(path: Path) -> None:
    ports = range(DEFAULT_PORT, DEFAULT_PORT + 50)
    port = next((p for p in ports if port_is_free("0.0.0.0", p)), None)
    if port is None:
        sys.exit(f"No free port between {ports[0]} and {ports[-1]}.")
    config = {
        "server": {
            "port": port,
            # The app hands this key to Studio, so nobody has to type it.
            "auth_mode": "api_key",
            "root_api_key": secrets.token_urlsafe(32),
            # The default is "*", which would let any website talk to the server.
            "cors_origins": [f"http://127.0.0.1:{port}"],
        },
        "storage": {"workspace": str(path.parent / "data")},
    }
    write_config(path, config)


def drop_old_host(path: Path) -> None:
    """Once: earlier versions of the app wrote "host": "127.0.0.1" into every ov.conf,
    which nobody chose. From then on that setting is the user's."""
    done = path.with_name(".host-setting-is-the-users")
    if done.exists():
        return
    try:
        config = json.loads(path.read_bytes())
        if config["server"].get("host") == "127.0.0.1":
            del config["server"]["host"]
            write_config(path, config)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass  # Written by hand, so not by the app.
    done.touch()


def announce(config_path: Path) -> None:
    """Tells the app where to connect. It waits for this, so it never shows a
    different server that happens to own the port."""
    from openviking.server.config import load_server_config, map_bind_host_to_loopback

    server = load_server_config(str(config_path))
    if not port_is_free(server.host, server.port):
        sys.exit(
            f"Port {server.port} is already in use, possibly by another OpenViking server. "
            f"Stop it, or change server.port in {config_path}."
        )
    host = map_bind_host_to_loopback(server.host)
    # An address like 0.0.0.0 also answers other computers.
    print(
        f"OPENVIKING_APP_SHARED={'no' if host.strip('[]') == server.host.strip('[]') else 'yes'}",
        flush=True,
    )
    print(f"OPENVIKING_APP_URL=http://{host}:{server.port}/studio/next/filesystem", flush=True)


def main() -> None:
    threading.Thread(target=stop_when_app_exits, daemon=True).start()

    config_path = Path(os.environ["OPENVIKING_CONFIG_FILE"])
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        create_config(config_path)
    drop_old_host(config_path)

    try:
        announce(config_path)
    except ValueError:
        pass  # An invalid ov.conf: the server reports it, or restores the previous one.

    from openviking_cli.server_bootstrap import main as serve

    sys.argv = ["openviking-server", "--config", str(config_path)]
    serve()


if __name__ == "__main__":
    main()
