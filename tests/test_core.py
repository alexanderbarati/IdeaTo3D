import copy
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "IdeaTo3D"))

from core import dfm, prompts  # noqa: E402
from core import expressions as ex  # noqa: E402
from core.schema import FEATURE_TYPES, PLAN_SCHEMA  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "phone_stand.json")


def load_plan():
    with open(FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)


# ------------------------------------------------------------- expressions
def test_units_and_params():
    assert ex.evaluate("10 mm") == 10
    assert ex.evaluate("2 cm + 5 mm") == 25
    assert ex.evaluate("1 in") == pytest.approx(25.4)
    assert ex.evaluate("w / 2 - 1 mm", {"w": 40}) == 19
    assert ex.evaluate("sqrt(16) * 2") == 8


def test_unknown_parameter_raises():
    with pytest.raises(ex.ExpressionError):
        ex.evaluate("missing + 1 mm")


def test_parameters_any_order():
    values, errors = ex.evaluate_parameters([
        {"name": "b", "expression": "a * 2"},
        {"name": "a", "expression": "5 mm"},
    ])
    assert errors == []
    assert values == {"a": 5, "b": 10}


def test_referenced_names():
    assert ex.referenced_names("base_w / 2 - 3 mm + sqrt(x)") == {"base_w", "x"}


# ------------------------------------------------------------------ schema
def test_fixture_matches_schema():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(load_plan(), PLAN_SCHEMA)


def test_schema_covers_all_feature_types():
    variants = PLAN_SCHEMA["properties"]["features"]["items"]["anyOf"]
    types = [v["properties"]["type"]["enum"][0] for v in variants]
    assert sorted(types) == sorted(FEATURE_TYPES)


def test_schema_objects_are_closed():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(PLAN_SCHEMA)


# ------------------------------------------------------------- plan checks
def test_valid_plan_has_no_failures():
    checks = dfm.check_plan(load_plan())
    assert not [c for c in checks if c["status"] == "fail"], checks


def test_bad_reference_and_first_feature():
    plan = load_plan()
    plan["features"][4]["target"] = "nope"
    plan["features"].insert(0, plan["features"].pop(4))
    errors = dfm.validate_structure(plan)
    assert any("not defined before" in e for e in errors)
    assert any("first feature" in e for e in errors)


def test_thin_shell_fails():
    plan = load_plan()
    plan["features"].append({
        "id": "hollow", "type": "shell", "name": "Hollow", "purpose": "", "thickness": "0.5 mm",
        "open_faces": ["top"], "target": ""})
    checks = dfm.check_plan(plan)
    assert any(c["rule"] == "Wall thickness" and c["status"] == "fail" for c in checks)


def test_bottom_fillet_warns():
    plan = load_plan()
    plan["features"][-1] = {"id": "foot", "type": "fillet", "name": "Foot", "purpose": "", "radius": "1 mm",
                            "edges": {"mode": "bottom", "feature": ""}, "target": ""}
    checks = dfm.check_plan(plan)
    assert any(c["rule"] == "Bed edges" and c["status"] == "warn" for c in checks)


def test_build_volume_exceeded():
    plan = load_plan()
    plan["parameters"][0]["expression"] = "400 mm"
    checks = dfm.check_plan(plan)
    assert any(c["rule"] == "Build volume" and c["status"] == "fail" for c in checks)


def test_profile_min_wall():
    assert dfm.normalize_profile({"nozzle": 0.4})["min_wall"] >= 1.2
    assert dfm.normalize_profile({"process": "SLA"})["min_wall"] == 0.8


# --------------------------------------------------------------- mesh checks
def box_mesh(x0, y0, z0, x1, y1, z1):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    # outward-facing triangles (counter-clockwise seen from outside)
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
         (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return v, f


def flatten(parts):
    coords, idx = [], []
    for v, f in parts:
        base = len(coords) // 3
        for p in v:
            coords.extend(p)
        for t in f:
            idx.extend(base + i for i in t)
    return coords, idx


def statuses(report):
    return {c["rule"]: c["status"] for c in report["checks"]}


def test_cube_is_clean():
    coords, idx = flatten([box_mesh(0, 0, 0, 20, 20, 20)])
    r = dfm.mesh_report(coords, idx)
    s = statuses(r)
    assert s["Overhangs"] == "pass"
    assert s["Bed contact"] == "pass"
    assert r["stats"]["volume_mm3"] == pytest.approx(8000)


def test_t_shape_overhang_detected():
    # A thin post with a wide plate on top: the plate's underside overhangs.
    coords, idx = flatten([box_mesh(-3, -3, 0, 3, 3, 30), box_mesh(-25, -25, 30, 25, 25, 34)])
    r = dfm.mesh_report(coords, idx)
    s = statuses(r)
    assert s["Overhangs"] in ("warn", "fail")
    assert r["stats"]["overhang_mm2"] > 2000
    assert r["stats"]["best_orientation"] == "upside down"


def test_inverted_winding_is_handled():
    v, f = box_mesh(0, 0, 0, 10, 10, 10)
    f = [(a, c, b) for a, b, c in f]
    coords, idx = flatten([(v, f)])
    r = dfm.mesh_report(coords, idx)
    assert statuses(r)["Bed contact"] == "pass"


def test_too_big_for_printer():
    coords, idx = flatten([box_mesh(0, 0, 0, 300, 20, 10)])
    r = dfm.mesh_report(coords, idx, {"printer": "ender3"})
    assert statuses(r)["Build volume"] == "fail"


def test_score():
    assert dfm.score_checks([{"status": "pass"}]) == 100
    assert dfm.score_checks([{"status": "fail"}, {"status": "warn"}]) == 67


# ------------------------------------------------------------------ prompts
def test_user_content_with_images_and_refinement():
    prof = dfm.normalize_profile({})
    content = prompts.build_user_content(
        "make it taller", prof,
        images=[{"media_type": "image/jpeg", "data": "AAAA"}],
        reference={"summary": "box 10 x 10 x 10", "image": {"media_type": "image/png", "data": "BBBB"}},
        previous_plan=load_plan(),
        issues=[{"rule": "Overhangs", "status": "fail", "detail": "too steep"}])
    assert [b["type"] for b in content] == ["image", "image", "text"]
    text = content[-1]["text"]
    assert "Requested change" in text and "too steep" in text and "box 10 x 10 x 10" in text


def test_plan_roundtrip_is_deterministic():
    plan = load_plan()
    assert dfm.check_plan(copy.deepcopy(plan)) == dfm.check_plan(plan)


# -------------------------------------------------------------- ai client
class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _fake_sdk(plan_text, calls, stop_reason="end_turn"):
    import types

    mod = types.ModuleType("anthropic")

    class APIStatusError(Exception):
        status_code = 500
        message = "x"

    for name in ("BadRequestError", "AuthenticationError", "RateLimitError"):
        setattr(mod, name, type(name, (APIStatusError,), {}))
    mod.APIStatusError = APIStatusError
    mod.APIConnectionError = type("APIConnectionError", (Exception,), {})

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield _Obj(type="content_block_delta", delta=_Obj(type="thinking_delta", thinking="planning walls"))
            yield _Obj(type="content_block_delta", delta=_Obj(type="text_delta", text=plan_text))

        def get_final_message(self):
            return _Obj(stop_reason=stop_reason, model="claude-opus-5-5",
                        content=[_Obj(type="thinking", thinking=""), _Obj(type="text", text=plan_text)],
                        usage=_Obj(input_tokens=10, output_tokens=20))

    class Messages:
        def stream(self, **kw):
            calls.append(kw)
            return Stream()

    class Anthropic:
        def __init__(self, **kw):
            self.beta = _Obj(messages=Messages())

    mod.Anthropic = Anthropic
    return mod


def test_generate_plan_with_fake_sdk(monkeypatch):
    from core import ai_client
    calls, progress = [], []
    text = json.dumps(load_plan())
    monkeypatch.setitem(sys.modules, "anthropic", _fake_sdk(text, calls))
    plan, info = ai_client.generate_plan("sk-test", "phone stand", dfm.normalize_profile({}),
                                         on_progress=lambda s, d: progress.append(s))
    assert plan["name"] == "Phone Stand"
    kw = calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["thinking"]["type"] == "adaptive"
    assert kw["output_config"]["format"]["schema"] is PLAN_SCHEMA
    assert kw["fallbacks"] == "default"
    assert "sending" in progress
    assert info["output_tokens"] == 20


def test_generate_plan_refusal(monkeypatch):
    from core import ai_client
    monkeypatch.setitem(sys.modules, "anthropic", _fake_sdk("{}", [], stop_reason="refusal"))
    with pytest.raises(ai_client.AIError):
        ai_client.generate_plan("sk-test", "x", dfm.normalize_profile({}))
