"""A minimal MCP server (Streamable HTTP, JSON responses) that runs inside Fusion.

It lets the Claude desktop app or Claude Code drive the add-in on the user's
Claude subscription, without an API key. The server listens on 127.0.0.1
only and requires a bearer token stored in ~/.idea_to_3d/mcp.json. Tool calls
are handed to an ``executor`` callback (in Fusion it runs them on the main
thread) and the HTTP thread waits for the result.

No Fusion imports here, so the protocol is unit-testable.
"""

import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import prompts
from .schema import PLAN_SCHEMA

SERVER_NAME = "idea-to-3d-fusion"
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".idea_to_3d")
CONFIG_FILE = os.path.join(CONFIG_DIR, "mcp.json")
TOOLS_CACHE = os.path.join(CONFIG_DIR, "mcp_tools.json")
DEFAULT_PORT = 7811
KNOWN_PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "You are connected to Autodesk Fusion through the Idea to 3D add-in. "
    "To design a part: 1) call get_design_rules once to learn the feature-plan format, the "
    "product design rules, the 3D-printing rules and the user's printer profile; "
    "2) call build_part with a complete parametric feature plan; 3) read the printability report it "
    "returns and call capture_view to look at the result; 4) fix problems with set_parameters for "
    "dimension changes or with build_part again for structural changes; 5) export_part when the user "
    "is happy. Use get_reference_from_selection when the user refers to a model they selected in Fusion."
)

PLAN_DOC = """# Feature plan format

`build_part` takes a JSON feature plan. Every important dimension is a named user parameter, and every
feature references parameters through Fusion expressions ("body_w", "wall * 2", "base_h - 1 mm").
The add-in builds it as an editable Fusion timeline in a new component and replaces the previous part.

Feature types:
- extrude: sketch {plane XY|XZ|YZ, offset} + shapes (rectangle cx,cy,width,height | circle cx,cy,diameter |
  polygon points[{x,y}]) + profile all|largest|smallest + distance + direction positive|negative|symmetric +
  operation new_body|join|cut|intersect + target ("" = main body).
- revolve: profile_points [{x: radius >= 0, y: z}] in the XZ plane revolved about Z, angle, operation, target.
- fillet / chamfer: radius|distance + edges {mode: all|top|bottom|vertical|feature_end|feature_start|feature_side|feature_all, feature: id or ""}.
- shell: thickness + open_faces [top|bottom|front|back|left|right].
- rectangular_pattern: features[ids], x_count, x_spacing, y_count, y_spacing (y_count "1" for one row).
- circular_pattern: features[ids], count, angle (around Z).
- mirror: features[ids], plane XY|XZ|YZ.
All fields listed in the schema are required; use "" for an unused target/feature.
"""


def tool_definitions():
    obj = lambda props, req: {"type": "object", "properties": props, "required": req, "additionalProperties": False}
    return [
        {
            "name": "get_design_rules",
            "description": "Read first. Returns the feature-plan format, product-design and 3D-printing rules, and the user's printer/material profile (min wall, clearance, max overhang, build volume).",
            "inputSchema": obj({}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "build_part",
            "description": "Build a complete parametric feature plan in Fusion (user parameters + editable timeline features in a new component, replacing the previous AI part). Returns per-feature build status and a printability report with score, checks, size, volume and mass.",
            "inputSchema": obj({"plan": PLAN_SCHEMA}, ["plan"]),
        },
        {
            "name": "set_parameters",
            "description": "Change user parameters of the current part, e.g. {\"wall\": \"2.4 mm\", \"count\": \"6\"}. Fusion recomputes the timeline; returns the new printability report.",
            "inputSchema": obj({"values": {"type": "object", "additionalProperties": {"type": "string"}}}, ["values"]),
        },
        {
            "name": "get_current_part",
            "description": "Return the current part's feature plan, parameters (current values) and latest printability report.",
            "inputSchema": obj({}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "check_printability",
            "description": "Re-run the 3D-printing checks on the current part (overhangs, bed contact, build volume, orientation, walls, holes) and return the report.",
            "inputSchema": obj({}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "capture_view",
            "description": "Return an image of the Fusion viewport so you can see the part. view: iso | front | top | right | current.",
            "inputSchema": obj({"view": {"type": "string", "enum": ["iso", "front", "top", "right", "current"]}}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "get_reference_from_selection",
            "description": "Describe the body/mesh/component the user selected in Fusion (sizes, hole diameters) and return a picture of it, to use as a reference or mating part.",
            "inputSchema": obj({}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "export_part",
            "description": "Export the current part for printing. format: stl | 3mf | step. Saved to ~/Documents/IdeaTo3D unless folder is given. Returns the file path.",
            "inputSchema": obj({"format": {"type": "string", "enum": ["stl", "3mf", "step"]},
                                "folder": {"type": "string"}}, ["format"]),
        },
    ]


def design_rules_text(profile):
    return "\n\n".join([PLAN_DOC, prompts.SYSTEM_PROMPT.split("## Output")[0].strip(),
                        "# User's printer and material profile\n```json\n" + prompts.profile_text(profile) + "\n```"])


# ------------------------------------------------------------------ config
def load_config():
    cfg = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        pass
    changed = False
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(24)
        changed = True
    if not cfg.get("port"):
        cfg["port"] = DEFAULT_PORT
        changed = True
    if changed:
        save_config(cfg)
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass


def write_tools_cache():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(TOOLS_CACHE, "w", encoding="utf-8") as fh:
        json.dump({"tools": tool_definitions(), "instructions": INSTRUCTIONS}, fh)


# ---------------------------------------------------------------- protocol
class Protocol:
    """JSON-RPC handling. executor(name, arguments) -> MCP tool result dict."""

    def __init__(self, executor, version="0.0.0", on_activity=None):
        self.executor = executor
        self.version = version
        self.on_activity = on_activity or (lambda event: None)

    def handle(self, msg):
        """Return a response dict, or None for notifications."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(None, -32600, "Invalid Request")
        mid = msg.get("id")
        method = msg.get("method")
        if mid is None:  # notification
            if method == "notifications/initialized":
                self.on_activity({"type": "connected"})
            return None
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                version = requested if requested in KNOWN_PROTOCOLS else KNOWN_PROTOCOLS[0]
                client = (params.get("clientInfo") or {}).get("name", "client")
                self.on_activity({"type": "initialize", "client": client})
                return _result(mid, {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "title": "Idea to 3D (Fusion)", "version": self.version},
                    "instructions": INSTRUCTIONS,
                })
            if method == "ping":
                return _result(mid, {})
            if method == "tools/list":
                return _result(mid, {"tools": tool_definitions()})
            if method == "tools/call":
                name = params.get("name")
                if name not in {t["name"] for t in tool_definitions()}:
                    return _error(mid, -32602, "Unknown tool: {}".format(name))
                self.on_activity({"type": "call", "tool": name})
                try:
                    result = self.executor(name, params.get("arguments") or {})
                except Exception as exc:  # tool errors are reported to the model, not as protocol errors
                    result = text_result("Error: {}".format(exc), is_error=True)
                return _result(mid, result)
            if method in ("resources/list", "prompts/list"):
                return _result(mid, {method.split("/")[0]: []})
            return _error(mid, -32601, "Method not found: {}".format(method))
        except Exception as exc:
            return _error(mid, -32603, str(exc))


def text_result(text, is_error=False):
    if not isinstance(text, str):
        text = json.dumps(text, indent=1, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def image_result(png_b64, caption=""):
    content = [{"type": "image", "data": png_b64, "mimeType": "image/png"}]
    if caption:
        content.append({"type": "text", "text": caption})
    return {"content": content, "isError": False}


def _result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


# -------------------------------------------------------------------- http
def _local_origin(origin):
    if not origin or origin == "null":
        return True
    o = origin.lower()
    return any(o.startswith(p) for p in ("http://127.0.0.1", "http://localhost", "https://127.0.0.1", "https://localhost"))


class _Handler(BaseHTTPRequestHandler):
    server_version = "IdeaTo3D-MCP"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body=None, ctype="application/json"):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        self.send_response(code)
        if data:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _authorized(self):
        if not _local_origin(self.headers.get("Origin")):
            self._send(403, {"error": "Origin not allowed"})
            return False
        if self.headers.get("Authorization", "") != "Bearer " + self.server.token:
            self._send(401, {"error": "Missing or wrong bearer token (see ~/.idea_to_3d/mcp.json)"})
            return False
        return True

    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            return self._send(200, {"ok": True, "name": SERVER_NAME, "version": self.server.protocol.version})
        self._send(405, {"error": "Use POST /mcp"})

    def do_DELETE(self):
        self._send(405)

    def do_POST(self):
        if self.path.split("?")[0].rstrip("/") != "/mcp":
            return self._send(404, {"error": "Not found"})
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, _error(None, -32700, "Parse error"))
        if isinstance(payload, list):
            responses = [r for r in (self.server.protocol.handle(m) for m in payload) if r is not None]
            return self._send(200, responses) if responses else self._send(202)
        response = self.server.protocol.handle(payload)
        if response is None:
            return self._send(202)
        self._send(200, response)


class McpHttpServer:
    def __init__(self, protocol, port, token, host="127.0.0.1"):
        self.httpd = ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.protocol = protocol
        self.httpd.token = token
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


# ---------------------------------------------------------- client snippets
def claude_code_command(cfg):
    return ('claude mcp add --transport http --scope user fusion http://127.0.0.1:{}/mcp '
            '--header "Authorization: Bearer {}"').format(cfg["port"], cfg["token"])


def desktop_config_snippet(bridge_py, python="/usr/bin/python3"):
    return json.dumps({"mcpServers": {"fusion": {"command": python, "args": [bridge_py]}}}, indent=2)
