import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "IdeaTo3D"))

from core import dfm, mcp_server  # noqa: E402


def box(x0, y0, z0, w, d, h):
    """Closed box mesh (mm) as flat coords + indices, outward normals."""
    xs, ys, zs = (x0, x0 + w), (y0, y0 + d), (z0, z0 + h)
    coords = []
    for k in range(2):
        for j in range(2):
            for i in range(2):
                coords += [xs[i], ys[j], zs[k]]
    v = lambda i, j, k: i + 2 * j + 4 * k
    quads = [
        (v(0, 0, 0), v(0, 1, 0), v(1, 1, 0), v(1, 0, 0)),  # bottom (normal -z)
        (v(0, 0, 1), v(1, 0, 1), v(1, 1, 1), v(0, 1, 1)),  # top
        (v(0, 0, 0), v(1, 0, 0), v(1, 0, 1), v(0, 0, 1)),  # front -y
        (v(0, 1, 0), v(0, 1, 1), v(1, 1, 1), v(1, 1, 0)),  # back +y
        (v(0, 0, 0), v(0, 0, 1), v(0, 1, 1), v(0, 1, 0)),  # left -x
        (v(1, 0, 0), v(1, 1, 0), v(1, 1, 1), v(1, 0, 1)),  # right +x
    ]
    idx = []
    for a, b, c, d2 in quads:
        idx += [a, b, c, a, c, d2]
    return coords, idx


def part(name, *args, **kw):
    c, i = box(*args)
    return dict({"name": name, "coords": c, "indices": i}, **kw)


def test_each_part_is_checked_on_its_own():
    # A tall assembly (stacked) would fail the build volume as one piece; separate parts fit.
    parts = [part("Lamp / body", 0, 0, 0, 100, 100, 200), part("Lamp / shade", 0, 0, 200, 150, 150, 120),
             part("REF bulb", 0, 0, 150, 60, 60, 100)]
    rep = dfm.parts_report(parts, {"printer": "bambu_x1"})
    names = [p["name"] for p in rep["parts"]]
    assert names == ["Lamp / body", "Lamp / shade", "REF bulb"]
    body, shade, bulb = rep["parts"]
    assert body["status"] == "pass" and shade["status"] == "pass"
    assert bulb["reference"] and bulb["status"] == "skip" and bulb["checks"] == []
    assert [c["rule"] for c in rep["checks"]] == ["Part: Lamp / body", "Part: Lamp / shade"]
    assert not any(c["rule"] in ("Single body", "Build volume") for c in rep["checks"])
    assert rep["stats"]["parts"] == 2 and rep["stats"]["reference_parts"] == 1
    assert abs(body["stats"]["volume_mm3"] - 2_000_000) < 1
    assert body["stats"]["mass_g"] > 0
    assert rep["score"] == min(body["score"], shade["score"])


def test_too_big_part_fails_alone():
    rep = dfm.parts_report([part("small", 0, 0, 0, 20, 20, 20), part("huge", 0, 0, 0, 300, 20, 20)], {"printer": "bambu_x1"})
    status = {p["name"]: p["status"] for p in rep["parts"]}
    assert status == {"small": "pass", "huge": "fail"}
    huge = next(c for c in rep["checks"] if c["rule"] == "Part: huge")
    assert huge["status"] == "fail" and "Build volume" in huge["detail"]
    assert rep["score"] <= 75


def test_only_reference_bodies():
    rep = dfm.parts_report([{"name": "REF socket"}, {"name": "phone reference"}])
    assert rep["score"] == 0 and rep["checks"][0]["rule"] == "Geometry"
    assert dfm.is_reference_name("ref_bulb") and dfm.is_reference_name("REF socket") and dfm.is_reference_name("REF")
    assert not dfm.is_reference_name("Refill cap") and not dfm.is_reference_name("Shade")


# ------------------------------------------------------------- request queue
def test_queue_take_wait_complete():
    changes = []
    q = mcp_server.RequestQueue(lambda: changes.append(1))
    assert q.take() == []
    t0 = time.time()
    assert q.wait(0.2) == [] and time.time() - t0 >= 0.19
    item = q.add("design", "a hook", [{"media_type": "image/png", "data": "iVBOR"}])
    got = q.take()
    assert [i["id"] for i in got] == [item["id"]] and got[0]["status"] == "working"
    assert q.take() == []

    def later():
        time.sleep(0.2)
        q.add("fix", "fix it", context={"current_part": {}})
    threading.Thread(target=later).start()
    got = q.wait(5)
    assert got and got[0]["kind"] == "fix"
    assert q.complete(item["id"], "Built it")["status"] == "done"
    pub = q.public()
    assert pub[-1]["summary"] == "Built it" and pub[-1]["images"] == 1 and "data" not in json.dumps(pub)
    pending = q.add("change", "taller")
    assert q.cancel(pending["id"]) and not q.cancel(item["id"])
    assert changes


def test_queue_tools_over_protocol():
    calls = []
    q = mcp_server.RequestQueue()
    proto = mcp_server.Protocol(lambda n, a: calls.append(n) or mcp_server.text_result("x"), "0.5.0", queue=q)
    rpc = lambda mid, name, args: proto.handle({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                                                "params": {"name": name, "arguments": args}})["result"]
    r = rpc(1, "get_pending_requests", {})
    assert json.loads(r["content"][0]["text"])["request"] is None
    item = q.add("design", "a box", [{"media_type": "image/jpeg", "data": "/9j/"}])
    r = rpc(2, "wait_for_request", {"timeout_s": 2})
    body = json.loads(r["content"][0]["text"])
    assert body["id"] == item["id"] and body["request"] == "a box" and "complete_request" in body["next"]
    assert r["content"][1] == {"type": "image", "data": "/9j/", "mimeType": "image/jpeg"}
    r = rpc(3, "complete_request", {"id": item["id"], "summary": "done"})
    assert r["isError"] is False and q.public()[0]["status"] == "done"
    assert rpc(4, "complete_request", {"id": "nope", "summary": ""})["isError"] is True
    assert calls == []  # queue tools never go to Fusion's main thread


def test_prompts_and_instructions():
    proto = mcp_server.Protocol(lambda n, a: None)
    init = proto.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]
    assert "prompts" in init["capabilities"] and "wait_for_request" in init["instructions"]
    assert "fix every failed check yourself" in init["instructions"]
    lst = proto.handle({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"})["result"]["prompts"]
    assert lst[0]["name"] == "listen"
    got = proto.handle({"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "listen"}})["result"]
    assert "wait_for_request" in got["messages"][0]["content"]["text"]
    assert proto.handle({"jsonrpc": "2.0", "id": 4, "method": "prompts/get", "params": {"name": "x"}})["error"]


def test_check_printability_has_scope():
    tool = next(t for t in mcp_server.tool_definitions() if t["name"] == "check_printability")
    assert tool["inputSchema"]["properties"]["scope"]["enum"] == ["current_part", "all_bodies", "selection"]
