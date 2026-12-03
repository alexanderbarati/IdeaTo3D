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
import time
import uuid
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
    "Work in two phases. CONCEPT PHASE (no Fusion): call get_design_rules (it works even when Fusion is closed), "
    "then design on paper: propose concepts, show each as a realistic 3D render in an artifact, take the user's "
    "comments and revise until the user approves the final design and says to go to Fusion. Do not call any tool "
    "that changes Fusion before that approval. FUSION PHASE: build every printable part as its own document with "
    "create_part_document (one call per part, same project name), read its per-part printability report and fix "
    "every failed check yourself (set_parameters + save_current_part, or create_part_document again with the same "
    "part name to rebuild it), then call create_assembly to open a new assembly, insert all parts (and purchased "
    "STEP parts) at their positions and join them. Check it with capture_view and check_printability. The user "
    "should not have to do anything in Fusion. build_part is for a quick single-part build inside the open design. "
    "The user can also send requests from the Fusion panel: check get_pending_requests, and when asked to listen, "
    "loop on wait_for_request and call complete_request when done. "
    "Use get_reference_from_selection when the user refers to a model they selected in Fusion."
)

LISTEN_PROMPT = (
    "Listen to the Idea to 3D panel in Fusion. Call get_design_rules once. Then repeat: call wait_for_request; "
    "when it returns a request, do it completely (build or change the part, read the per-part printability report, "
    "fix failed checks yourself, look at it with capture_view), then call complete_request with its id and a short "
    "summary, and call wait_for_request again. If wait_for_request returns no request, just call it again. "
    "Keep going until I say stop."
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
            "name": "create_part_document",
            "description": "FUSION PHASE, only after the user approved the design. Build one printable part as its own Fusion design document (bodies in the root component, user parameters, editable timeline), run the per-part print checks, save it as '<plan name>' in folder IdeaTo3D/<project> of the active Fusion project, and export it (stl by default) to ~/Documents/IdeaTo3D/<project>. Calling it again with the same plan name and project rebuilds that same document as a new version. Use one call per part, all with the same project.",
            "inputSchema": obj({"plan": PLAN_SCHEMA, "project": {"type": "string", "description": "Product name, shared by all its parts and the assembly."},
                                "export": {"type": "string", "enum": ["stl", "3mf", "step", "none"]}}, ["plan", "project"]),
        },
        {
            "name": "save_current_part",
            "description": "Save the current part document as a new version after set_parameters changes.",
            "inputSchema": obj({}, []),
        },
        {
            "name": "create_assembly",
            "description": "FUSION PHASE, after every part is saved with create_part_document. Opens a new assembly document, inserts the saved parts (as linked references) at the given positions, imports purchased parts from local STEP files, grounds the first part and rigidly joins the others where they were placed (as-built joints), then saves it in IdeaTo3D/<project>. Positions are in mm in assembly coordinates (Z up), rotations in degrees applied X, then Y, then Z. Insert a part several times by listing it again with a different label. Returns per-part print checks; purchased parts are not checked.",
            "inputSchema": obj({
                "name": {"type": "string"},
                "project": {"type": "string"},
                "parts": {"type": "array", "items": {"type": "object", "properties": {
                    "part": {"type": "string", "description": "Plan name of a part saved with create_part_document."},
                    "label": {"type": "string", "description": "Optional unique label when the same part is inserted more than once."},
                    "x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"},
                    "rx": {"type": "number"}, "ry": {"type": "number"}, "rz": {"type": "number"},
                    "joint": {"type": "string", "enum": ["rigid", "none"]},
                    "join_to": {"type": "string", "description": "Part or label to join to; default the first (grounded) part."}},
                    "required": ["part"]}},
                "purchased": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string"}, "step_path": {"type": "string", "description": "Local path of a STEP file, e.g. ~/Downloads/608zz.step"},
                    "x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"},
                    "rx": {"type": "number"}, "ry": {"type": "number"}, "rz": {"type": "number"},
                    "joint": {"type": "string", "enum": ["rigid", "none"]}, "join_to": {"type": "string"}},
                    "required": ["name", "step_path"]}},
                "description": {"type": "string"}}, ["name", "project", "parts"]),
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
            "description": "Re-run the 3D-printing checks (overhangs, bed contact, build volume, orientation, walls, holes) on each part separately. scope: current_part (the AI part, default) | all_bodies (every visible body in the design) | selection (bodies or components selected in Fusion). Bodies named REF... are treated as reference geometry and not checked.",
            "inputSchema": obj({"scope": {"type": "string", "enum": ["current_part", "all_bodies", "selection"]}}, []),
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
        {
            "name": "get_pending_requests",
            "description": "Return requests the user sent from the Fusion panel with 'Send to Claude' (new designs, changes, fix requests with the failing checks, photos) that you have not picked up yet. Picking them up marks them as 'Claude is working' in the panel.",
            "inputSchema": obj({}, []),
        },
        {
            "name": "wait_for_request",
            "description": "Wait up to timeout_s seconds (default 45, max 50) for the user to send a request from the Fusion panel and return it. Returns {request: null} if none arrived; call it again to keep listening.",
            "inputSchema": obj({"timeout_s": {"type": "integer", "minimum": 1, "maximum": 50}}, []),
            "annotations": {"readOnlyHint": True},
        },
        {
            "name": "complete_request",
            "description": "Tell the Fusion panel that you finished a request it sent, with a one-line summary of what you did.",
            "inputSchema": obj({"id": {"type": "string"}, "summary": {"type": "string"}}, ["id", "summary"]),
        },
    ]


def prompt_definitions():
    return [{"name": "listen", "title": "Listen to Fusion",
             "description": "Keep picking up and doing the requests sent from the Idea to 3D panel in Fusion."}]


# ------------------------------------------------------------ request queue
class RequestQueue:
    """Requests typed in the Fusion panel, waiting for Claude. Thread-safe."""

    def __init__(self, on_change=None):
        self._cond = threading.Condition()
        self._items = []
        self.on_change = on_change or (lambda: None)

    def add(self, kind, text, images=None, context=None):
        item = {"id": uuid.uuid4().hex[:8], "kind": kind, "text": text or "", "images": list(images or []),
                "context": context, "status": "pending", "created": time.time(), "summary": ""}
        with self._cond:
            self._items.append(item)
            del self._items[:-20]
            self._cond.notify_all()
        self.on_change()
        return item

    def _take(self):
        taken = [i for i in self._items if i["status"] == "pending"]
        for i in taken:
            i["status"] = "working"
        return taken

    def take(self):
        with self._cond:
            taken = self._take()
        if taken:
            self.on_change()
        return taken

    def wait(self, timeout):
        deadline = time.time() + timeout
        with self._cond:
            while True:
                taken = self._take()
                left = deadline - time.time()
                if taken or left <= 0:
                    break
                self._cond.wait(left)
        if taken:
            self.on_change()
        return taken

    def complete(self, rid, summary):
        with self._cond:
            item = next((i for i in self._items if i["id"] == rid), None)
            if item:
                item["status"] = "done"
                item["summary"] = summary or ""
        if item:
            self.on_change()
        return item

    def cancel(self, rid):
        with self._cond:
            before = len(self._items)
            self._items = [i for i in self._items if not (i["id"] == rid and i["status"] == "pending")]
            removed = len(self._items) != before
        if removed:
            self.on_change()
        return removed

    def public(self):
        with self._cond:
            return [dict({k: i[k] for k in ("id", "kind", "text", "status", "summary", "created")}, images=len(i["images"]))
                    for i in self._items][::-1]


def requests_result(items):
    """MCP tool result for picked-up requests (text plus any photos)."""
    if not items:
        return text_result({"request": None, "message": "No request from the Fusion panel yet."})
    content = []
    for item in items:
        body = {"id": item["id"], "kind": item["kind"], "request": item["text"]}
        if item.get("context"):
            body["context"] = item["context"]
        body["next"] = "Do this now, then call complete_request with id {}.".format(item["id"])
        content.append({"type": "text", "text": json.dumps(body, indent=1, default=str)})
        for img in item["images"]:
            content.append({"type": "image", "data": img.get("data", ""), "mimeType": img.get("media_type", "image/png")})
    return {"content": content, "isError": False}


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


def write_tools_cache(profile=None):
    """Cache tools, prompts and the design rules so the bridges can serve them while Fusion is closed."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    data = {"tools": tool_definitions(), "prompts": prompt_definitions(), "instructions": INSTRUCTIONS}
    try:
        from . import dfm
        data["design_rules"] = design_rules_text(dfm.normalize_profile(profile))
    except Exception:
        pass
    with open(TOOLS_CACHE, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


# ---------------------------------------------------------------- protocol
class Protocol:
    """JSON-RPC handling. executor(name, arguments) -> MCP tool result dict."""

    LOCAL_TOOLS = ("get_pending_requests", "wait_for_request", "complete_request")

    def __init__(self, executor, version="0.0.0", on_activity=None, queue=None):
        self.executor = executor
        self.version = version
        self.on_activity = on_activity or (lambda event: None)
        self.queue = queue if queue is not None else RequestQueue()

    def _local_tool(self, name, args):
        """Queue tools run on the HTTP thread so waiting never blocks Fusion."""
        if name == "get_pending_requests":
            return requests_result(self.queue.take())
        if name == "wait_for_request":
            timeout = max(1, min(50, int(args.get("timeout_s") or 45)))
            return requests_result(self.queue.wait(timeout))
        item = self.queue.complete(str(args.get("id", "")), str(args.get("summary", "")))
        if not item:
            return text_result("No request with id {}.".format(args.get("id")), is_error=True)
        return text_result({"ok": True, "message": "Marked as done in the Fusion panel."})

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
                    "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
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
                    args = params.get("arguments") or {}
                    result = self._local_tool(name, args) if name in self.LOCAL_TOOLS else self.executor(name, args)
                except Exception as exc:  # tool errors are reported to the model, not as protocol errors
                    result = text_result("Error: {}".format(exc), is_error=True)
                return _result(mid, result)
            if method == "prompts/list":
                return _result(mid, {"prompts": prompt_definitions()})
            if method == "prompts/get":
                if params.get("name") != "listen":
                    return _error(mid, -32602, "Unknown prompt: {}".format(params.get("name")))
                return _result(mid, {"description": "Listen to Fusion", "messages": [
                    {"role": "user", "content": {"type": "text", "text": LISTEN_PROMPT}}]})
            if method == "resources/list":
                return _result(mid, {"resources": []})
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
