#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp-court CLI: build corpus, run server, run checks."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def cmd_build(args):
    from dkp_court.api.app import CourtApp
    app = CourtApp(data_dir=args.data, build_corpus=True)
    import json
    print(json.dumps(app.corpus_stats(), ensure_ascii=False, indent=2))
    return 0


def cmd_login(args, register=False):
    import getpass
    import json
    import urllib.request
    username = input("username: ").strip()
    password = getpass.getpass("password: ")
    body = json.dumps({"username": username,
                       "password": password}).encode()
    port = args.port if hasattr(args, "port") else 8600
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1/auth/"
        f"{'register' if register else 'login'}",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode())
    token = data["session_token"]
    cred_dir = os.path.join(os.path.expanduser("~"), ".dkp-court")
    os.makedirs(cred_dir, exist_ok=True)
    cred_file = os.path.join(cred_dir, "session")
    with open(cred_file, "w") as f:
        f.write(token)
    os.chmod(cred_file, 0o600)
    print(f"authenticated as {data['username']}; token stored (0600) at {cred_file}")
    return 0


def cmd_serve(args):
    from dkp_court.api.server import create_app, resolve_bind_host
    import uvicorn
    host = resolve_bind_host(args.host)      # DKP OS: loopback unless opted in
    api = create_app(data_dir=args.data)
    uvicorn.run(api, host=host, port=args.port)
    return 0


def cmd_check(args):
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run([sys.executable, "-m", "pytest",
                        os.path.join(here, "..", "dkp_court_tests"), "-q"])
    return r.returncode


def main(argv=None):
    p = argparse.ArgumentParser(prog="dkp-court")
    p.add_argument("--data", default=None, help="data directory")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the legal corpus")
    b.set_defaults(func=cmd_build)
    s = sub.add_parser("serve", help="run the web server")
    s.add_argument("--host", default=None,
                   help="bind address (default 127.0.0.1; other addresses "
                        "need DKP_COURT_ALLOW_REMOTE=1)")
    s.add_argument("--port", type=int, default=8600)
    s.set_defaults(func=cmd_serve)
    c = sub.add_parser("check", help="run the test suite")
    c.set_defaults(func=cmd_check)
    lg = sub.add_parser("login", help="authenticate against a local server")
    lg.add_argument("--port", type=int, default=8600)
    lg.set_defaults(func=lambda a: cmd_login(a, register=False))
    rg = sub.add_parser("register", help="register a new account")
    rg.add_argument("--port", type=int, default=8600)
    rg.set_defaults(func=lambda a: cmd_login(a, register=True))
    args = p.parse_args(argv)
    args.data = args.data or os.environ.get("DKP_COURT_DATA")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
