import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDIN = os.path.join(ROOT, "IdeaTo3D")
sys.path.insert(0, ADDIN)

from core import mcp_package, mcp_server  # noqa: E402
from core.schema import PLAN_SCHEMA  # noqa: E402


def fake_executor(calls):
    def run(name, args):
        calls.append((name, args))
        if name == "capture_view":
            return mcp_server.image_result("iVBORw0KGgo=", "view")
        if name == "export_part":
            raise RuntimeError("nothing to export")
        return mcp_server.text_result({"tool": name, "args": args})
    return run


def rpc(mid, method, params=None):
    m = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        m["params"] = params
    return m


# ---------------------------------------------------------------- protocol
def test_initialize_and_list():
    proto = mcp_server.Protocol(fake_executor([]), "0.4.0")
    init = proto.handle(rpc(1, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-ai"}}))
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert "get_design_rules" in init["result"]["instructions"]
    assert proto.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = proto.handle(rpc(2, "tools/list"))["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"get_design_rules", "build_part", "set_parameters", "check_printability", "capture_view",
            "export_part", "get_current_part", "get_reference_from_selection"} <= names
    build = next(t for t in tools if t["name"] == "build_part")
    assert build["inputSchema"]["properties"]["plan"] is PLAN_SCHEMA


def test_unknown_protocol_version_falls_back():
    proto = mcp_server.Protocol(fake_executor([]))
    r = proto.handle(rpc(1, "initialize", {"protocolVersion": "1999-01-01"}))
    assert r["result"]["protocolVersion"] in mcp_server.KNOWN_PROTOCOLS


def test_tool_call_results_and_errors():
    calls = []
    proto = mcp_server.Protocol(fake_executor(calls))
    r = proto.handle(rpc(3, "tools/call", {"name": "set_parameters", "arguments": {"values": {"wall": "2 mm"}}}))
    assert r["result"]["isError"] is False
    assert json.loads(r["result"]["content"][0]["text"])["args"] == {"values": {"wall": "2 mm"}}
    r = proto.handle(rpc(4, "tools/call", {"name": "export_part", "arguments": {"format": "stl"}}))
    assert r["result"]["isError"] is True and "nothing to export" in r["result"]["content"][0]["text"]
    r = proto.handle(rpc(5, "tools/call", {"name": "rm_rf", "arguments": {}}))
    assert r["error"]["code"] == -32602
    assert proto.handle(rpc(6, "nope"))["error"]["code"] == -32601
    assert proto.handle(rpc(7, "ping"))["result"] == {}


def test_design_rules_text_has_profile_and_rules():
    from core import dfm
    text = mcp_server.design_rules_text(dfm.normalize_profile({"material": "PETG"}))
    assert "Feature plan format" in text and "overhang" in text.lower() and "PETG" in text


# -------------------------------------------------------------------- http
@pytest.fixture
def server():
    calls = []
    srv = mcp_server.McpHttpServer(mcp_server.Protocol(fake_executor(calls), "0.4.0"), 0, "secret").start()
    yield srv, calls
    srv.stop()


def post(port, body, token="secret", origin=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request("http://127.0.0.1:{}/mcp".format(port), data=json.dumps(body).encode(), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        return exc.code, None


def test_http_auth_origin_and_calls(server):
    srv, calls = server
    assert post(srv.port, rpc(1, "ping"), token=None)[0] == 401
    assert post(srv.port, rpc(1, "ping"), token="wrong")[0] == 401
    assert post(srv.port, rpc(1, "ping"), origin="https://evil.example")[0] == 403
    assert post(srv.port, rpc(1, "ping"), origin="http://localhost:3000")[0] == 200
    assert post(srv.port, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
    code, body = post(srv.port, rpc(2, "tools/call", {"name": "check_printability", "arguments": {}}))
    assert code == 200 and body["id"] == 2 and calls == [("check_printability", {})]


# ------------------------------------------------------------------ bridges
def run_bridge(cmd, home, messages):
    env = dict(os.environ, HOME=home, USERPROFILE=home)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)
    proc = subprocess.run(cmd, input="\n".join(json.dumps(m) for m in messages) + "\n",
                          capture_output=True, text=True, timeout=30, env=env)
    out = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return sorted(out, key=lambda m: m.get("id") or 0), proc.stderr


BRIDGES = [
    pytest.param([sys.executable, os.path.join(ADDIN, "mcp", "bridge.py")], id="python"),
    pytest.param(["node", os.path.join(ADDIN, "mcp", "bridge.js")], id="node",
                 marks=pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")),
]


@pytest.mark.parametrize("cmd", BRIDGES)
def test_bridge_forwards_to_fusion(cmd, server, tmp_path):
    srv, calls = server
    cfg_dir = tmp_path / ".idea_to_3d"
    cfg_dir.mkdir()
    (cfg_dir / "mcp.json").write_text(json.dumps({"port": srv.port, "token": "secret"}))
    out, err = run_bridge(cmd, str(tmp_path), [
        rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        rpc(2, "tools/list"),
        rpc(3, "tools/call", {"name": "capture_view", "arguments": {"view": "iso"}}),
    ])
    assert [m["id"] for m in out] == [1, 2, 3], err
    assert out[0]["result"]["serverInfo"]["name"] == "idea-to-3d-fusion"
    assert len(out[1]["result"]["tools"]) == len(mcp_server.tool_definitions())
    assert out[2]["result"]["content"][0]["type"] == "image"


@pytest.mark.parametrize("cmd", BRIDGES)
def test_bridge_when_fusion_is_closed(cmd, tmp_path):
    cfg_dir = tmp_path / ".idea_to_3d"
    cfg_dir.mkdir()
    (cfg_dir / "mcp.json").write_text(json.dumps({"port": 1, "token": "x"}))  # nothing listens on port 1
    (cfg_dir / "mcp_tools.json").write_text(json.dumps({"tools": mcp_server.tool_definitions(), "instructions": "hi"}))
    out, err = run_bridge(cmd, str(tmp_path), [rpc(1, "initialize", {"protocolVersion": "2025-06-18"}),
                                               rpc(2, "tools/list"),
                                               rpc(3, "tools/call", {"name": "build_part", "arguments": {}})])
    assert [m["id"] for m in out] == [1, 2, 3], err
    assert len(out[1]["result"]["tools"]) == len(mcp_server.tool_definitions())
    assert out[2]["result"]["isError"] is True and "Fusion" in out[2]["result"]["content"][0]["text"]


# ----------------------------------------------------------------- package
def test_mcpb_package(tmp_path):
    path = mcp_package.build_mcpb(str(tmp_path / "x.mcpb"), "0.4.0")
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
    assert {"manifest.json", "server/index.js", "icon.png"} <= names
    assert manifest["server"]["type"] == "node"
    assert manifest["server"]["mcp_config"]["args"] == ["${__dirname}/server/index.js"]
    assert manifest["version"] == "0.4.0"
    assert len(manifest["tools"]) == len(mcp_server.tool_definitions())


def test_claude_code_command():
    cmd = mcp_server.claude_code_command({"port": 7811, "token": "abc"})
    assert "--transport http" in cmd and "127.0.0.1:7811/mcp" in cmd and "Bearer abc" in cmd


@pytest.mark.parametrize("cmd", BRIDGES)
def test_bridge_serves_design_rules_offline(cmd, tmp_path):
    cfg_dir = tmp_path / ".idea_to_3d"
    cfg_dir.mkdir()
    (cfg_dir / "mcp.json").write_text(json.dumps({"port": 1, "token": "x"}))
    (cfg_dir / "mcp_tools.json").write_text(json.dumps({"tools": [], "design_rules": "RULES TEXT"}))
    out, err = run_bridge(cmd, str(tmp_path), [rpc(1, "tools/call", {"name": "get_design_rules", "arguments": {}})])
    assert out[0]["result"] == {"content": [{"type": "text", "text": "RULES TEXT"}], "isError": False}, err


def test_tools_cache_has_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_server, "TOOLS_CACHE", str(tmp_path / "t.json"))
    mcp_server.write_tools_cache({"material": "PETG"})
    data = json.loads((tmp_path / "t.json").read_text())
    assert "PETG" in data["design_rules"] and data["prompts"][0]["name"] == "listen"
    names = {t["name"] for t in data["tools"]}
    assert {"create_part_document", "save_current_part", "create_assembly"} <= names


def test_phase_gating_in_instructions():
    assert "CONCEPT PHASE" in mcp_server.INSTRUCTIONS and "create_assembly" in mcp_server.INSTRUCTIONS
