"""A gateway on 127.0.0.1 over the tests' fake MetricService (made-up metrics), for run.sh.

python scripts/gateway-drivers/fake_serve.py PORT USERS_FILE: self-signed TLS, SCRAM sign-in
with USERS_FILE; stops on Ctrl-C or SIGTERM.
"""

from __future__ import annotations

import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from pg_fake import FakeService  # noqa: E402

from concilium.pg import ServeConfig, make_server  # noqa: E402


def main() -> None:
    port, users = int(sys.argv[1]), Path(sys.argv[2])
    cfg = ServeConfig(port=port, users=users, tls_self_signed=True)
    server, gateway = make_server(FakeService(), cfg)
    signal.signal(signal.SIGTERM, lambda *_: server.shutdown())
    print(f"fake gateway on 127.0.0.1:{server.bind()[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        gateway.close()


if __name__ == "__main__":
    main()
