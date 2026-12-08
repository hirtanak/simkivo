"""simkivo-mcp: MCP over stdio for clients that only start local servers; relays each JSON-RPC
line to a Simkivo server's /api/mcp. Standard library only: the file also works on its own
(`python3 mcp_stdio.py`) on a machine without Simkivo installed.

    SIMKIVO_URL=https://simkivo.example:8443 SIMKIVO_TOKEN=skv_... simkivo-mcp

    SIMKIVO_URL     the dashboard's address (the API is reached through it)
    SIMKIVO_TOKEN   an API token (dashboard > API tokens)
    SIMKIVO_CA      CA certificate file for a self-signed dashboard certificate
    --insecure      skip certificate checks (test setups only)
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="simkivo-mcp", description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=os.environ.get("SIMKIVO_URL"))
    ap.add_argument("--token", default=os.environ.get("SIMKIVO_TOKEN"))
    ap.add_argument("--ca", default=os.environ.get("SIMKIVO_CA"))
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--timeout", type=float, default=300)
    args = ap.parse_args(argv)
    if not args.url or not args.token:
        print("simkivo-mcp: set SIMKIVO_URL and SIMKIVO_TOKEN (or --url/--token)", file=sys.stderr)
        return 2
    endpoint = args.url.rstrip("/") + "/api/mcp"
    ctx = ssl.create_default_context(cafile=args.ca) if args.ca else ssl.create_default_context()
    if args.insecure:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": f"Bearer {args.token}", "User-Agent": "simkivo-mcp"}

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out = _error(None, -32700, "parse error")
        else:
            msg_id = msg.get("id") if isinstance(msg, dict) else None
            req = urllib.request.Request(endpoint, data=line.encode(), headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, context=ctx, timeout=args.timeout) as r:
                    body = r.read()
                    if r.status == 202 or not body:  # a notification was accepted
                        continue
                    if "MCP-Protocol-Version" not in headers and isinstance(msg, dict) and \
                            msg.get("method") == "initialize":
                        ver = (json.loads(body).get("result") or {}).get("protocolVersion")
                        if ver:
                            headers["MCP-Protocol-Version"] = ver
                    sys.stdout.write(body.decode().strip() + "\n")
                    sys.stdout.flush()
                    continue
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:300]
                out = _error(msg_id, -32000, f"Simkivo answered {e.code}: {detail}")
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                out = _error(msg_id, -32000, f"cannot reach {endpoint}: {e}")
            if msg_id is None:  # a notification: nothing to answer
                continue
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
