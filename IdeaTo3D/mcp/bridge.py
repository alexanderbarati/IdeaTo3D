#!/usr/bin/env python3
"""Idea to 3D: stdio <-> HTTP bridge for the MCP server inside Autodesk Fusion.

Use this with any Python 3 when you configure Claude Desktop by hand. It forwards
each JSON-RPC line to http://127.0.0.1:<port>/mcp with the token from
~/.idea_to_3d/mcp.json. Standard library only.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

DIR = os.path.join(os.path.expanduser("~"), ".idea_to_3d")
OFFLINE = ("Fusion isn't reachable. Open Autodesk Fusion, make sure the Idea to 3D add-in is running "
           "(Utilities > Add-Ins) and that 'Claude app' is enabled in its Settings, then try again.")
_lock = threading.Lock()


def read_json(name):
    try:
        with open(os.path.join(DIR, name), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write(msg):
    if msg is None:
        return
    with _lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def has_id(msg):
    return isinstance(msg, dict) and msg.get("id") is not None


def forward(msg):
    cfg = read_json("mcp.json")
    if not cfg:
        raise OSError("no config")
    req = urllib.request.Request(
        "http://127.0.0.1:{}/mcp".format(cfg["port"]), data=json.dumps(msg).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                 "Authorization": "Bearer " + cfg["token"]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never route localhost via a proxy
    try:
        with opener.open(req, timeout=300) as resp:
            if resp.status == 202:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if not has_id(msg):
            return None
        return {"jsonrpc": "2.0", "id": msg["id"],
                "error": {"code": -32000, "message": "Fusion add-in HTTP {}: {}".format(exc.code, exc.read()[:300])}}


def offline(msg):
    if not has_id(msg):
        return None
    cache = read_json("mcp_tools.json") or {"tools": [], "instructions": ""}
    method = msg.get("method")
    ok = lambda result: {"jsonrpc": "2.0", "id": msg["id"], "result": result}
    if method == "initialize":
        return ok({"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
                   "serverInfo": {"name": "idea-to-3d-fusion", "version": "bridge"},
                   "instructions": cache.get("instructions") or OFFLINE})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": cache.get("tools") or []})
    if method == "tools/call":
        if (msg.get("params") or {}).get("name") == "get_design_rules" and cache.get("design_rules"):
            return ok({"content": [{"type": "text", "text": cache["design_rules"]}], "isError": False})
        return ok({"content": [{"type": "text", "text": OFFLINE}], "isError": True})
    if method == "prompts/list":
        return ok({"prompts": cache.get("prompts") or []})
    if method == "resources/list":
        return ok({"resources": []})
    return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": OFFLINE}}


def handle(line):
    try:
        msg = json.loads(line)
    except ValueError:
        write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        return
    try:
        write(forward(msg))
    except (OSError, ValueError):
        write(offline(msg))


def main():
    threads = []
    for line in sys.stdin:
        line = line.strip()
        if line:
            t = threading.Thread(target=handle, args=(line,), daemon=True)
            t.start()
            threads.append(t)
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
