"""Idea to 3D: an AI design assistant add-in for Autodesk Fusion.

Describe a product, add photos or a reference model, and Claude produces a
parametric feature plan that this add-in builds as an editable Fusion
timeline, then checks it for 3D printability and exports STL/3MF/STEP.
"""

import importlib
import json
import os
import threading
import time
import traceback
import uuid

import adsk.core
import adsk.fusion

from .core import ai_client, dfm, installer, mcp_server, updater, settings as settings_store

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
CMD_ID = "IdeaTo3D_Open"
PALETTE_ID = "IdeaTo3D_Palette"
EVENT_ID = "IdeaTo3D_WorkerEvent"
MCP_EVENT_ID = "IdeaTo3D_MCPCall"
PANEL_IDS = ["SolidScriptsAddinsPanel", "SolidCreatePanel"]

_app = None
_ui = None
_handlers = []
_event = None
_mcp_event = None
_settings = None
_lock = threading.Lock()
_state = {
    "plan": None,
    "occurrence": None,
    "reference": None,
    "report": None,
    "job": 0,
    "busy": False,
    "fix_rounds": 0,
    "last_request": "",
}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _log(msg):
    try:
        _app.log("[IdeaTo3D] " + str(msg))
    except Exception:
        print("[IdeaTo3D] " + str(msg))


def _palette():
    return _ui.palettes.itemById(PALETTE_ID) if _ui else None


def _send(action, payload):
    pal = _palette()
    if pal:
        try:
            pal.sendInfoToHTML(action, json.dumps(payload))
        except Exception:
            _log(traceback.format_exc())


def _fire(kind, job, **data):
    data.update({"kind": kind, "job": job})
    _app.fireCustomEvent(EVENT_ID, json.dumps(data))


def _profile():
    return dfm.normalize_profile(_settings.get("profile"))


def _design():
    return adsk.fusion.Design.cast(_app.activeProduct)


def _occurrence():
    occ = _state.get("occurrence")
    try:
        if occ is not None and occ.isValid:
            return occ
    except Exception:
        pass
    return None


def _param_rows(plan):
    design = _design()
    rows = []
    if not design or not plan:
        return rows
    um = design.unitsManager
    for p in plan.get("parameters", []):
        up = design.userParameters.itemByName(p["name"])
        if not up:
            continue
        try:
            shown = um.formatInternalValue(up.value, up.unit, True) if up.unit else "{:g}".format(up.value)
        except Exception:
            shown = up.expression
        rows.append({"name": up.name, "expression": up.expression, "value": shown, "unit": up.unit, "comment": up.comment})
    return rows


# --------------------------------------------------------------------------
# Worker threads
# --------------------------------------------------------------------------

def _start_generation(request, images, mode):
    with _lock:
        if _state["busy"]:
            _send("error", {"message": "Already working on a design."})
            return
        _state["busy"] = True
        _state["job"] += 1
        job = _state["job"]
    key = settings_store.api_key(_settings)
    profile = _profile()
    reference = _state["reference"]
    previous = _state["plan"] if mode in ("refine", "fix") else None
    issues = None
    if mode == "fix" and _state.get("report"):
        issues = [c for c in _state["report"]["checks"] if c["status"] != "pass"]
        issues += [{"rule": "Feature failed", "status": "fail", "detail": "{} ({}): {}".format(f["name"], f["id"], f["message"])}
                   for f in _state["report"].get("features", []) if f["status"] == "error"]
    if mode == "new":
        _state["fix_rounds"] = 0
        _state["last_request"] = request
    model = _settings.get("model") or ai_client.DEFAULT_MODEL
    effort = _settings.get("effort") or "high"

    def cancelled():
        return _state["job"] != job

    def worker():
        try:
            plan, info = ai_client.generate_plan(
                key, request, profile, images=images, reference=reference, previous_plan=previous,
                issues=issues, model=model, effort=effort,
                on_progress=lambda stage, detail: _fire("progress", job, stage=stage, detail=detail),
                cancelled=cancelled)
            _fire("plan", job, plan=plan, info=info, mode=mode)
        except Exception as exc:
            if not isinstance(exc, ai_client.AIError):
                _log(traceback.format_exc())
            _fire("error", job, message=str(exc))

    _send("status", {"busy": True, "stage": "sending", "detail": "Starting…", "mode": mode})
    threading.Thread(target=worker, daemon=True).start()


_maint = {"busy": None}  # "deps" | "update" | None


def _progress_cb(kind):
    """Throttled progress callback usable from worker threads."""
    last = {"t": 0.0, "pct": -1}

    def cb(percent, step, line=""):
        now = time.time()
        if percent != last["pct"] or now - last["t"] > 0.15:
            last["t"], last["pct"] = now, percent
            _fire(kind, 0, percent=percent, step=step, line=line)
    return cb


def _install_deps():
    if _maint["busy"]:
        _send("error", {"message": "Please wait, an install or update is already running."})
        return
    _maint["busy"] = "deps"

    def worker():
        try:
            res = installer.install(_progress_cb("deps_progress")) or {}
            msg = ("Dependencies installed. Restart Fusion to finish." if res.get("restart_needed")
                   else "Dependencies installed. The add-in is ready.")
            _fire("deps", 0, ok=True, message=msg)
        except Exception as exc:
            _fire("deps", 0, ok=False, message=str(exc))

    _send("deps", {"busy": True, "percent": 1, "step": "Starting…", "line": ""})
    threading.Thread(target=worker, daemon=True).start()


def _check_update(silent=False):
    src = dict(_settings.get("update_source") or {})

    def worker():
        local = updater.local_version()
        try:
            info = updater.check_remote(src)
            _fire("update_check", 0, ok=True, silent=silent, local=local, remote=info["version"],
                  newer=updater.is_newer(info["version"], local))
        except Exception as exc:
            _fire("update_check", 0, ok=False, silent=silent, local=local, message=str(exc))

    _settings["last_update_check"] = time.time()
    try:
        settings_store.save(_settings)
    except Exception:
        pass
    threading.Thread(target=worker, daemon=True).start()


def _run_update(zip_path=None):
    if _maint["busy"]:
        _send("error", {"message": "Please wait, an install or update is already running."})
        return
    _maint["busy"] = "update"
    src = dict(_settings.get("update_source") or {})

    def worker():
        cb = _progress_cb("update_progress")
        try:
            if zip_path:
                cb(10, "Reading {}…".format(os.path.basename(zip_path)))
                with open(zip_path, "rb") as fh:
                    data = fh.read()
            else:
                cb(5, "Checking GitHub for a newer version…")
                remote = updater.check_remote(src)
                local = updater.local_version()
                if not updater.is_newer(remote["version"], local):
                    raise updater.UpdateError("You already have the latest version ({}).".format(local))
                cb(12, "Downloading version {}…".format(remote["version"]))
                data = updater.download(src, cb)
            res = updater.install_zip_bytes(data, cb, allow_same=bool(zip_path))
            _fire("update_done", 0, ok=True, **res)
        except Exception as exc:
            if not isinstance(exc, updater.UpdateError):
                _log(traceback.format_exc())
            _fire("update_done", 0, ok=False, message=str(exc))

    _send("update", {"busy": True, "percent": 2, "step": "Starting update…"})
    threading.Thread(target=worker, daemon=True).start()


# --------------------------------------------------------------------------
# Main-thread work: build, analyze, report
# --------------------------------------------------------------------------

def _build_and_report(plan, info=None):
    structure = dfm.validate_structure(plan)
    if structure and not plan.get("features"):
        msg = "The plan could not be built: " + "; ".join(structure)
        _send("error", {"message": msg})
        raise ValueError(msg)

    from .fusion import builder  # needs adsk; import lazily
    old = _occurrence()
    try:
        if old is not None and not old.component.parentDesign.parentDocument.isActive:
            old = None  # belongs to another open document; leave it alone
    except Exception:
        old = None
    if old is not None:
        try:
            if _settings.get("replace_previous", True):
                old.deleteMe()
            else:
                old.isLightBulbOn = False
        except Exception:
            _log(traceback.format_exc())

    b = builder.PlanBuilder(plan, log=_log)
    occ = b.build()
    _state["plan"] = plan
    _state["occurrence"] = occ
    _state["part_doc"] = None
    try:
        _app.activeViewport.fit()
    except Exception:
        pass
    return _report(plan, b.results, info)


# --------------------------------------------------------------------------
# Part documents and assemblies
# --------------------------------------------------------------------------

_parts = {}  # project -> {part name: {"doc": Document, "data_file": DataFile, "name": saved name}}


def _part_export_dir(project):
    from .fusion import exporter
    folder = os.path.join(os.path.expanduser("~"), "Documents", "IdeaTo3D", exporter._safe(project))
    os.makedirs(folder, exist_ok=True)
    return folder


def _doc_alive(doc):
    try:
        return doc is not None and doc.isValid
    except Exception:
        return False


def _create_part_document(plan, project, export_fmt="stl"):
    """Build one part as its own Fusion design document, check it, save it in the project folder."""
    from .fusion import builder, documents, exporter
    errors = dfm.validate_structure(plan)
    if errors and not (plan or {}).get("features"):
        raise ValueError("Plan cannot be built: " + "; ".join(errors))
    name = (plan.get("name") or "Part").strip()
    project = (project or name).strip()
    known = _parts.setdefault(project, {}).get(name)
    if known and _doc_alive(known["doc"]):
        doc = known["doc"]
        doc.activate()
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        tl = design.timeline
        if tl.count:
            tl.moveToBeginning()
            tl.deleteAllAfterMarker()
        rebuilt = True
    else:
        doc, design = documents.new_design_document(name)
        rebuilt = False
    b = builder.PlanBuilder(plan, log=_log)
    b.build(into_root=True)
    _state.update({"plan": plan, "occurrence": None, "part_doc": name})
    try:
        _app.activeViewport.fit()
    except Exception:
        pass
    report = _report(plan, b.results, {"source": "claude-app", "model": _mcp.get("client") or "Claude app"})
    folder = documents.project_folder("IdeaTo3D/" + project)
    data_file = documents.save_document(doc, name, folder, plan.get("summary", ""))
    _parts[project][name] = {"doc": doc, "data_file": data_file, "name": data_file.name}
    out = {"saved_as": "{} (Fusion project {} / IdeaTo3D / {})".format(data_file.name, _app.data.activeProject.name, project),
           "updated_existing_document": rebuilt}
    if export_fmt and export_fmt != "none":
        path = os.path.join(_part_export_dir(project), "{}.{}".format(exporter._safe(name), export_fmt))
        try:
            out["exported"] = exporter.export(design.rootComponent, export_fmt, path)
        except Exception as exc:
            out["export_error"] = str(exc)
    return report, out


def _save_current_part():
    name = _state.get("part_doc")
    for project, parts in _parts.items():
        info = parts.get(name or "")
        if info and _doc_alive(info["doc"]):
            info["doc"].activate()
            if not info["doc"].save("Updated by Idea to 3D"):
                raise RuntimeError("Fusion could not save {}.".format(name))
            return {"saved": info["name"], "project": project}
    raise RuntimeError("The current part is not a saved part document. Use create_part_document first.")


def _create_assembly(args):
    """New assembly document: insert saved parts and purchased STEP parts, ground the first, join the rest."""
    from .fusion import documents
    name = (args.get("name") or "Assembly").strip()
    project = (args.get("project") or name).strip()
    folder = documents.project_folder("IdeaTo3D/" + project)
    known = _parts.get(project, {})
    specs = args.get("parts") or []
    if not specs:
        raise ValueError("List the parts to insert.")
    data_files = []
    for spec in specs:
        part = spec.get("part", "")
        info = known.get(part)
        df = info["data_file"] if info else documents.find_file(folder, part)
        if df is None:
            raise ValueError("No saved part named '{}' in IdeaTo3D/{}. Create it with create_part_document first.".format(part, project))
        data_files.append(df)

    doc, design = documents.new_design_document(name)
    root = design.rootComponent
    placed, notes = {}, []
    for spec, df in zip(specs, data_files):
        occ = documents.insert_part(root, df, spec)
        placed.setdefault(spec["part"], occ)
        label = spec.get("label") or spec["part"]
        placed[label] = occ
    for spec in args.get("purchased") or []:
        try:
            label = "Purchased - " + (spec.get("name") or os.path.splitext(os.path.basename(spec["step_path"]))[0])
            occ = documents.import_step(design, spec["step_path"], dict(spec, name=label))
            placed[spec.get("name") or label] = occ
            specs = specs + [dict(spec, part=spec.get("name") or label, _occ=occ)]
        except Exception as exc:
            notes.append("Purchased part {}: {}".format(spec.get("name") or spec.get("step_path"), exc))
    try:
        design.snapshots.add()  # capture moved imports in the parametric timeline
    except Exception:
        pass

    base_spec = specs[0]
    base = placed[base_spec.get("label") or base_spec["part"]]
    try:
        base.isGrounded = True
    except Exception:
        pass
    joints = []
    for spec in specs[1:]:
        occ = spec.get("_occ") or placed[spec.get("label") or spec["part"]]
        mode = spec.get("joint", "rigid")
        if mode == "none":
            continue
        target = placed.get(spec.get("join_to") or "") or base
        try:
            documents.rigid_join(design, target, occ, "{} to {}".format(spec.get("label") or spec["part"], target.component.name))
            joints.append("{} -> {}".format(spec.get("label") or spec["part"], target.component.name))
        except Exception as exc:
            notes.append("Joint for {} failed: {}".format(spec.get("label") or spec["part"], exc))
    try:
        _app.activeViewport.fit()
    except Exception:
        pass
    data_file = documents.save_document(doc, name, folder, args.get("description", ""))
    _state.update({"plan": None, "occurrence": None, "part_doc": None})
    report = _report(None, scope="all_bodies")
    return report, {"assembly": data_file.name, "folder": "IdeaTo3D/" + project, "grounded": base.component.name,
                    "rigid_joints": joints, "notes": notes}


def _analyze_scope(scope, profile):
    """Per-part printability for 'current_part', 'all_bodies' or 'selection'."""
    from .fusion import analysis
    if scope == "all_bodies":
        design = _design()
        if not design:
            raise RuntimeError("Open a design first.")
        return analysis.analyze_bodies(analysis.bodies_of_design(design), profile)
    if scope == "selection":
        found = analysis.bodies_of_selection(_ui)
        if not found:
            raise RuntimeError("Select one or more bodies or components in Fusion first.")
        return analysis.analyze_bodies(found, profile)
    if _state.get("part_doc") is not None and _occurrence() is None:
        return analysis.analyze_bodies(analysis.bodies_of_design(_design()), profile)
    return analysis.analyze(_occurrence(), profile)


def _report(plan, feature_results=None, info=None, scope="current_part"):
    profile = _profile()
    if scope == "current_part" and _occurrence() is None and _state.get("part_doc") is None and not plan:
        scope = "all_bodies"
    static = dfm.check_plan(plan, profile) if plan else []
    # Static size/orientation estimates are superseded by the real per-part geometry.
    static = [c for c in static if c["rule"] not in ("Build volume",)]
    geo = {"checks": [], "stats": {}, "parts": [], "score": 100}
    try:
        geo = _analyze_scope(scope, profile)
    except Exception as exc:
        _log(traceback.format_exc())
        geo["checks"].append({"rule": "Geometry analysis", "status": "warn", "detail": str(exc)})
    if scope != "current_part":
        feature_results = []
    elif feature_results is None:
        feature_results = (_state.get("report") or {}).get("features", [])
    failed = [f for f in feature_results if f["status"] == "error"]
    other = []
    if failed:
        other.append({"rule": "Timeline", "status": "fail",
                      "detail": "{} of {} features failed to build.".format(len(failed), len(feature_results))})
    elif feature_results:
        other.append({"rule": "Timeline", "status": "pass",
                      "detail": "All {} features built and are editable in the timeline.".format(len(feature_results))})
    other += [c for c in static if c["status"] != "pass" or c["rule"] in ("Parameter math", "Wall thickness")]
    checks = other + geo["checks"]
    score = min(geo.get("score", 100) if geo.get("parts") else dfm.score_checks(geo["checks"]), dfm.score_checks(other))
    report = {
        "plan": plan,
        "scope": scope,
        "features": feature_results,
        "checks": checks,
        "parts": geo.get("parts", []),
        "score": score,
        "stats": geo.get("stats", {}),
        "parameters": _param_rows(plan),
        "info": info or (_state.get("report") or {}).get("info"),
    }
    _state["report"] = report
    _send("result", report)

    needs_fix = any(c["status"] == "fail" for c in checks)
    from_api = info is not None and (info or {}).get("source") != "claude-app"
    if needs_fix and from_api and _settings.get("auto_fix") and _state["fix_rounds"] < 2:
        _state["fix_rounds"] += 1
        _start_generation(_state.get("last_request", ""), None, "fix")
    return report



# --------------------------------------------------------------------------
# Claude app (MCP) mode: a local server that lets Claude Desktop / Claude Code
# drive the add-in on the user's subscription, without an API key.
# --------------------------------------------------------------------------

_mcp = {"server": None, "error": None, "port": None, "client": None, "last_tool": None, "calls": {}}


def _queue_changed():
    try:
        _app.fireCustomEvent(EVENT_ID, json.dumps({"kind": "queue", "job": 0}))
    except Exception:
        pass


_queue = mcp_server.RequestQueue(_queue_changed)


def _send_to_claude(kind, text, images):
    """Queue a request from the panel for the Claude app to pick up."""
    text = (text or "").strip()
    context = None
    if kind == "fix":
        rep = _state.get("report")
        if not rep:
            raise RuntimeError("Run the print check first.")
        context = {"current_part": _compact(rep)}
        text = text or "Fix the failing print checks on every part, keep the design intent, and check again."
    elif kind == "change":
        if not _state.get("plan"):
            raise RuntimeError("Build a part first, or send it as a new design.")
        if not text:
            raise RuntimeError("Describe the change first.")
        context = {"current_part": _compact(_state.get("report")),
                   "hint": "Call get_current_part for the full plan; use set_parameters for dimension-only changes."}
    else:
        if not text and not images:
            raise RuntimeError("Describe the part or add a photo first.")
        kind = "design"
    item = _queue.add(kind, text, images or [], context)
    return item["id"]


def _mcp_executor(name, args):
    """Called on an HTTP thread: hand the call to Fusion's main thread and wait."""
    call_id = uuid.uuid4().hex
    entry = {"name": name, "args": args, "event": threading.Event(), "result": None}
    _mcp["calls"][call_id] = entry
    _app.fireCustomEvent(MCP_EVENT_ID, call_id)
    if not entry["event"].wait(240):
        _mcp["calls"].pop(call_id, None)
        return mcp_server.text_result("Fusion did not respond within 4 minutes. Close any open dialog in Fusion and try again.", is_error=True)
    return entry["result"]


def _mcp_activity(event):
    if event.get("type") == "initialize":
        _mcp["client"] = event.get("client")


def _compact(report):
    if not report:
        return {"part": None, "message": "No part has been built yet."}
    parts = []
    for p in report.get("parts", []):
        if p.get("reference"):
            parts.append({"name": p["name"], "status": "reference (not checked)"})
            continue
        st = p.get("stats") or {}
        parts.append({
            "name": p["name"], "status": p["status"], "score": p.get("score"),
            "size_mm": [round(v, 1) for v in st.get("size_mm", [])], "mass_g": round(st.get("mass_g", 0), 1),
            "problems": [{"rule": c["rule"], "status": c["status"], "detail": c["detail"]}
                         for c in p.get("checks", []) if c["status"] != "pass"],
        })
    other = [{k: c[k] for k in ("rule", "status", "detail")} for c in report.get("checks", [])
             if not c["rule"].startswith("Part: ")]
    features = [{"id": f["id"], "status": f["status"], "message": f.get("message", "")} for f in report.get("features", [])]
    failing = [p["name"] for p in parts if p.get("status") == "fail"]
    failing += [c["rule"] for c in other if c["status"] == "fail"]
    failing += ["feature " + f["id"] for f in features if f["status"] == "error"]
    warning = [p["name"] for p in parts if p.get("status") == "warn"]
    if failing:
        nxt = ("Fix these now, without asking the user: {}. Use set_parameters for dimensions or build_part for "
               "structural changes, then check again.").format(", ".join(failing))
    elif warning:
        nxt = ("Everything prints. Consider fixing the warnings on {} if it does not change the design intent, "
               "then tell the user it is ready.").format(", ".join(warning))
    else:
        nxt = "All parts pass. Show the user with capture_view and offer export_part."
    return {
        "part": (report.get("plan") or {}).get("name"),
        "scope": report.get("scope", "current_part"),
        "printability_score": report.get("score"),
        "parts": parts,
        "checks": other,
        "features": features,
        "parameters": [{"name": p["name"], "expression": p["expression"], "value": p["value"]} for p in report.get("parameters", [])],
        "next_steps": nxt,
    }


def _capture(view="current"):
    import base64
    import tempfile
    vp = _app.activeViewport
    orient = {
        "iso": adsk.core.ViewOrientations.IsoTopRightViewOrientation,
        "front": adsk.core.ViewOrientations.FrontViewOrientation,
        "top": adsk.core.ViewOrientations.TopViewOrientation,
        "right": adsk.core.ViewOrientations.RightViewOrientation,
    }.get(view)
    if orient is not None:
        cam = vp.camera
        cam.viewOrientation = orient
        cam.isFitView = True
        vp.camera = cam
        adsk.doEvents()
    path = os.path.join(tempfile.gettempdir(), "idea_to_3d_view.png")
    if not vp.saveAsImageFile(path, 1024, 768):
        raise RuntimeError("Fusion could not capture the viewport.")
    with open(path, "rb") as fh:
        return base64.standard_b64encode(fh.read()).decode("ascii")


def _mcp_tool(name, args):
    tr = mcp_server.text_result
    if name == "get_design_rules":
        return tr(mcp_server.design_rules_text(_profile()))
    if name == "build_part":
        plan = args.get("plan")
        if isinstance(plan, str):
            plan = json.loads(plan)
        errors = dfm.validate_structure(plan)
        if errors and not (plan or {}).get("features"):
            return tr({"error": "Plan cannot be built", "problems": errors}, is_error=True)
        _send("status", {"busy": True, "stage": "building", "detail": "Building from the Claude app…"})
        try:
            report = _build_and_report(plan, {"source": "claude-app", "model": _mcp.get("client") or "Claude app"})
        finally:
            _send("status", {"busy": False})
        out = _compact(report)
        if errors:
            out["plan_warnings"] = errors
        return tr(out)
    if name == "create_part_document":
        plan = args.get("plan")
        if isinstance(plan, str):
            plan = json.loads(plan)
        _send("status", {"busy": True, "stage": "building", "detail": "Building a part document…"})
        try:
            report, saved = _create_part_document(plan, args.get("project", ""), args.get("export", "stl"))
        finally:
            _send("status", {"busy": False})
        out = _compact(report)
        out.update(saved)
        return tr(out)
    if name == "save_current_part":
        return tr(_save_current_part())
    if name == "create_assembly":
        _send("status", {"busy": True, "stage": "building", "detail": "Building the assembly…"})
        try:
            report, info = _create_assembly(args)
        finally:
            _send("status", {"busy": False})
        out = _compact(report)
        out.update(info)
        out["next_steps"] = "Look at it with capture_view. " + out["next_steps"]
        return tr(out)
    if name == "set_parameters":
        design = _design()
        values = args.get("values") or {}
        problems = []
        for pname, expr in values.items():
            up = design.userParameters.itemByName(pname) if design else None
            if not up:
                problems.append("{}: no such parameter".format(pname))
                continue
            old = up.expression
            try:
                up.expression = str(expr)
                for p in (_state.get("plan") or {}).get("parameters", []):
                    if p["name"] == pname:
                        p["expression"] = str(expr)
            except Exception as exc:
                up.expression = old
                problems.append("{}: Fusion rejected '{}' ({})".format(pname, expr, exc))
        out = _compact(_report(_state["plan"])) if _state.get("plan") else {}
        if problems:
            out["problems"] = problems
        return tr(out, is_error=bool(problems) and len(problems) == len(values))
    if name == "get_current_part":
        if not _state.get("plan"):
            return tr({"part": None, "message": "No part has been built in this Fusion session yet."})
        return tr({"plan": _state["plan"], "report": _compact(_state.get("report"))})
    if name == "check_printability":
        scope = args.get("scope") or "current_part"
        if scope == "current_part" and not _state.get("plan"):
            scope = "all_bodies"
        return tr(_compact(_report(_state.get("plan"), scope=scope)))
    if name == "capture_view":
        return mcp_server.image_result(_capture(args.get("view") or "iso"), "Fusion viewport ({})".format(args.get("view") or "iso"))
    if name == "get_reference_from_selection":
        from .fusion import reference
        ref = reference.from_selection()
        _state["reference"] = ref
        content = []
        if ref.get("image"):
            content.append({"type": "image", "data": ref["image"]["data"], "mimeType": ref["image"]["media_type"]})
        content.append({"type": "text", "text": ref.get("summary", "")})
        return {"content": content, "isError": False}
    if name == "export_part":
        from .fusion import exporter
        occ = _occurrence()
        if occ is None and _state.get("part_doc") is not None and _design():
            occ = _design().rootComponent
        if occ is None:
            return tr("Nothing to export yet. Build a part first.", is_error=True)
        fmt = args.get("format", "stl")
        folder = os.path.expanduser(args.get("folder") or os.path.join("~", "Documents", "IdeaTo3D"))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "{}.{}".format(exporter._safe(getattr(occ, "component", occ).name), fmt))
        return tr({"exported": exporter.export(occ, fmt, path)})
    return tr("Unknown tool " + name, is_error=True)


class McpCallHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        entry = _mcp["calls"].pop(args.additionalInfo, None)
        if entry is None:
            return
        try:
            _mcp["last_tool"] = entry["name"]
            _send("mcp", _mcp_public())
            entry["result"] = _mcp_tool(entry["name"], entry["args"])
        except Exception as exc:
            _log(traceback.format_exc())
            entry["result"] = mcp_server.text_result("Error in Fusion: {}".format(exc), is_error=True)
        finally:
            entry["event"].set()


def _start_mcp():
    _stop_mcp()
    if not _settings.get("mcp_enabled", True):
        return
    try:
        cfg = mcp_server.load_config()
        mcp_server.write_tools_cache(_settings.get("profile"))
        proto = mcp_server.Protocol(_mcp_executor, updater.local_version(), _mcp_activity, _queue)
        _mcp["server"] = mcp_server.McpHttpServer(proto, int(cfg["port"]), cfg["token"]).start()
        _mcp["port"] = _mcp["server"].port
        _mcp["error"] = None
    except Exception as exc:
        _mcp["error"] = "Could not start the local server on port {}: {}".format(
            (mcp_server.load_config() or {}).get("port"), exc)
        _log(_mcp["error"])


def _stop_mcp():
    if _mcp.get("server"):
        _mcp["server"].stop()
    _mcp["server"] = None


def _mcp_public():
    cfg = mcp_server.load_config()
    from .core import mcp_package
    return {
        "enabled": bool(_settings.get("mcp_enabled", True)),
        "running": _mcp.get("server") is not None,
        "port": cfg["port"],
        "error": _mcp.get("error"),
        "client": _mcp.get("client"),
        "last_tool": _mcp.get("last_tool"),
        "queue": _queue.public(),
        "claude_code": mcp_server.claude_code_command(cfg),
        "desktop_snippet": mcp_server.desktop_config_snippet(mcp_package.BRIDGE_PY),
    }


def _install_desktop_extension():
    import subprocess
    from .core import mcp_package
    path = os.path.join(mcp_server.CONFIG_DIR, "IdeaTo3D-Fusion.mcpb")
    mcp_package.build_mcpb(path, updater.local_version())
    try:
        if os.name == "nt":
            os.startfile(path)  # noqa: S606 - opens the file with Claude Desktop
        else:
            subprocess.Popen(["open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        opened = True
    except Exception:
        _log(traceback.format_exc())
        opened = False
    return {"path": path, "opened": opened}

# --------------------------------------------------------------------------
# Event handlers
# --------------------------------------------------------------------------

class WorkerEventHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        try:
            data = json.loads(args.additionalInfo)
            kind = data.get("kind")
            if kind == "deps_progress":
                _send("deps", {"busy": True, "percent": data.get("percent"), "step": data.get("step"),
                               "line": data.get("line", "")})
                return
            if kind == "deps":
                _maint["busy"] = None
                importlib.invalidate_caches()
                _send("deps", {"busy": False, "ok": data.get("ok"), "message": data.get("message"),
                               "sdk": ai_client.sdk_available()})
                return
            if kind == "queue":
                _send("queue", {"items": _queue.public()})
                return
            if kind == "update_progress":
                _send("update", {"busy": True, "percent": data.get("percent"), "step": data.get("step")})
                return
            if kind == "update_check":
                _send("update_check", data)
                return
            if kind == "update_done":
                _maint["busy"] = None
                if data.get("ok"):
                    msg = "Updated from {} to {}. Restart Fusion (or stop and run the add-in) to load the new version.".format(
                        data.get("previous"), data.get("version"))
                    _send("update", {"busy": False, "ok": True, "restart": True, "message": msg,
                                     "version": data.get("version"), "backup": data.get("backup")})
                    if data.get("deps_changed"):
                        _install_deps()
                else:
                    _send("update", {"busy": False, "ok": False, "message": data.get("message")})
                return
            if data.get("job") != _state["job"]:
                return  # cancelled or superseded
            if kind == "progress":
                _send("status", {"busy": True, "stage": data.get("stage"), "detail": data.get("detail")})
            elif kind == "error":
                _state["busy"] = False
                _send("status", {"busy": False})
                _send("error", {"message": data.get("message")})
            elif kind == "plan":
                _send("status", {"busy": True, "stage": "building", "detail": "Building the Fusion timeline…"})
                _state["busy"] = False  # lets an automatic fix round start from _report
                try:
                    _build_and_report(data["plan"], data.get("info"))
                except Exception as exc:
                    _log(traceback.format_exc())
                    _send("error", {"message": "Build failed: {}".format(exc)})
                if not _state["busy"]:
                    _send("status", {"busy": False})
        except Exception:
            _state["busy"] = False
            _log(traceback.format_exc())


class PaletteHTMLHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        global _settings
        try:
            html_args = adsk.core.HTMLEventArgs.cast(args)
            action = html_args.action
            data = json.loads(html_args.data) if html_args.data else {}
            result = {"ok": True}

            if action == "ready":
                result = {"settings": settings_store.public(_settings), "sdk": ai_client.sdk_available(),
                          "printers": dfm.PRINTERS, "materials": list(dfm.MATERIALS),
                          "models": ai_client.MODELS, "report": _state.get("report"),
                          "reference": _ref_public(), "version": updater.local_version(),
                          "maintenance": _maint["busy"], "mcp": _mcp_public()}
                due = time.time() - float(_settings.get("last_update_check") or 0) > 12 * 3600
                if _settings.get("check_updates", True) and due and (_settings.get("update_source") or {}).get("repo"):
                    _check_update(silent=True)
            elif action == "mcp_info":
                result = {"mcp": _mcp_public()}
            elif action == "mcp_enable":
                _settings["mcp_enabled"] = bool(data.get("enabled"))
                settings_store.save(_settings)
                _start_mcp()
                result = {"mcp": _mcp_public()}
            elif action == "mcp_install_desktop":
                result = _install_desktop_extension()
            elif action == "reveal_file":
                import subprocess
                target = data.get("path") or mcp_server.CONFIG_DIR
                if os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", target])
                else:
                    subprocess.Popen(["open", "-R", target], stdin=subprocess.DEVNULL)
            elif action == "check_update":
                _check_update(silent=False)
            elif action == "update_github":
                _run_update()
            elif action == "update_zip":
                dlg = _ui.createFileDialog()
                dlg.title = "Install Idea to 3D update from zip"
                dlg.filter = "Zip archive (*.zip)"
                if dlg.showOpen() == adsk.core.DialogResults.DialogOK:
                    _run_update(dlg.filename)
                else:
                    result = {"cancelled": True}
            elif action == "save_settings":
                for k in ("model", "effort", "replace_previous", "auto_fix", "check_updates", "engine"):
                    if k in data:
                        _settings[k] = data[k]
                if isinstance(data.get("update_source"), dict):
                    src = _settings.setdefault("update_source", {})
                    for k in ("repo", "branch"):
                        if k in data["update_source"]:
                            src[k] = str(data["update_source"][k]).strip()
                    if data["update_source"].get("token"):
                        src["token"] = data["update_source"]["token"].strip()
                    if data["update_source"].get("clear_token"):
                        src["token"] = ""
                if data.get("api_key"):
                    _settings["api_key"] = data["api_key"].strip()
                if data.get("clear_key"):
                    _settings["api_key"] = ""
                if isinstance(data.get("profile"), dict):
                    _settings["profile"].update(data["profile"])
                    try:
                        mcp_server.write_tools_cache(_settings.get("profile"))
                    except Exception:
                        _log(traceback.format_exc())
                settings_store.save(_settings)
                result = {"settings": settings_store.public(_settings)}
            elif action == "install_deps":
                _install_deps()
            elif action == "generate":
                if not settings_store.api_key(_settings):
                    result = {"ok": False, "error": "Add your Anthropic API key in Settings first."}
                elif data.get("mode") in ("refine", "fix") and not _state.get("plan"):
                    result = {"ok": False, "error": "Generate a part first."}
                else:
                    _start_generation(data.get("prompt", ""), data.get("images") or [], data.get("mode", "new"))
            elif action == "cancel":
                _state["job"] += 1
                _state["busy"] = False
                _send("status", {"busy": False})
            elif action == "reference_selection":
                from .fusion import reference
                _state["reference"] = reference.from_selection()
                result = {"reference": _ref_public()}
            elif action == "reference_import":
                from .fusion import reference
                ref = reference.import_file()
                if ref:
                    _state["reference"] = ref
                result = {"reference": _ref_public()}
            elif action == "reference_clear":
                _state["reference"] = None
                result = {"reference": None}
            elif action == "set_param":
                design = _design()
                up = design.userParameters.itemByName(data["name"]) if design else None
                if not up:
                    result = {"ok": False, "error": "Parameter not found."}
                else:
                    old_expr = up.expression
                    try:
                        up.expression = data["expression"]
                        for p in (_state.get("plan") or {}).get("parameters", []):
                            if p["name"] == data["name"]:
                                p["expression"] = data["expression"]
                        _report(_state["plan"])
                    except Exception as exc:
                        up.expression = old_expr
                        result = {"ok": False, "error": "Fusion rejected '{}': {}".format(data["expression"], exc)}
            elif action == "analyze":
                scope = data.get("scope") or "current_part"
                if scope == "current_part" and not _state.get("plan"):
                    scope = "all_bodies"
                _report(_state.get("plan"), scope=scope)
            elif action == "copy_text":
                result = {"ok": _copy_to_clipboard(data.get("text", ""))}
            elif action == "send_to_claude":
                rid = _send_to_claude(data.get("kind", "design"), data.get("text", ""), data.get("images") or [])
                result = {"ok": True, "id": rid, "queue": _queue.public(),
                          "connected": bool(_mcp.get("client")), "running": _mcp.get("server") is not None}
            elif action == "cancel_request":
                _queue.cancel(data.get("id", ""))
                result = {"queue": _queue.public()}
            elif action == "rebuild":
                if _state.get("plan"):
                    _build_and_report(_state["plan"], (_state.get("report") or {}).get("info"))
            elif action == "export":
                from .fusion import exporter
                occ = _occurrence()
                if occ is None:
                    result = {"ok": False, "error": "Nothing to export yet."}
                else:
                    path = exporter.ask_path(data["format"], occ.component.name)
                    result = {"path": exporter.export(occ, data["format"], path)} if path else {"cancelled": True}
            else:
                result = {"ok": False, "error": "Unknown action " + action}
            html_args.returnData = json.dumps(result)
        except Exception as exc:
            _log(traceback.format_exc())
            try:
                args.returnData = json.dumps({"ok": False, "error": str(exc)})
            except Exception:
                pass


def _copy_to_clipboard(text):
    """The palette webview can't reach the clipboard on macOS, so copy from Python."""
    import subprocess
    try:
        if os.name == "nt":
            subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=10,
                           env=dict(os.environ, LANG="en_US.UTF-8"))
        return True
    except Exception:
        _log(traceback.format_exc())
        return False


def _ref_public():
    ref = _state.get("reference")
    if not ref:
        return None
    thumb = "data:{};base64,{}".format(ref["image"]["media_type"], ref["image"]["data"]) if ref.get("image") else ""
    return {"name": ref.get("name"), "summary": ref.get("summary"), "thumb": thumb}


class CommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        try:
            cmd = args.command
            on_exec = CommandExecuteHandler()
            cmd.execute.add(on_exec)
            _handlers.append(on_exec)
        except Exception:
            _log(traceback.format_exc())


class CommandExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        show_palette()


def show_palette():
    pal = _palette()
    if not pal:
        html = os.path.join(ADDIN_DIR, "palette", "index.html").replace("\\", "/")
        pal = _ui.palettes.add(PALETTE_ID, "Idea to 3D", html, True, True, True, 420, 760, True)
        pal.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
        on_html = PaletteHTMLHandler()
        pal.incomingFromHTML.add(on_html)
        _handlers.append(on_html)
    pal.isVisible = True


# --------------------------------------------------------------------------
# Add-in lifecycle
# --------------------------------------------------------------------------

def run(context):
    global _app, _ui, _event, _mcp_event, _settings
    try:
        _app = adsk.core.Application.get()
        _ui = _app.userInterface
        _settings = settings_store.load()
        try:
            from .core import wheels
            wheels.activate_pending(installer.LIB_DIR)  # finish an install that needed a restart
        except Exception:
            _log(traceback.format_exc())

        _event = _app.registerCustomEvent(EVENT_ID)
        on_worker = WorkerEventHandler()
        _event.add(on_worker)
        _handlers.append(on_worker)

        _mcp_event = _app.registerCustomEvent(MCP_EVENT_ID)
        on_mcp = McpCallHandler()
        _mcp_event.add(on_mcp)
        _handlers.append(on_mcp)
        _start_mcp()

        cmd_def = _ui.commandDefinitions.itemById(CMD_ID)
        if not cmd_def:
            cmd_def = _ui.commandDefinitions.addButtonDefinition(
                CMD_ID, "Idea to 3D",
                "Describe a product, add photos or a reference model, and get a parametric, print-ready part.",
                os.path.join(ADDIN_DIR, "resources", "IdeaTo3D"))
        on_created = CommandCreatedHandler()
        cmd_def.commandCreated.add(on_created)
        _handlers.append(on_created)

        for panel_id in PANEL_IDS:
            panel = _ui.allToolbarPanels.itemById(panel_id)
            if panel and not panel.controls.itemById(CMD_ID):
                ctrl = panel.controls.addCommand(cmd_def)
                if panel_id == "SolidCreatePanel":
                    ctrl.isPromoted = False
                else:
                    ctrl.isPromoted = True
    except Exception:
        if _ui:
            _ui.messageBox("Idea to 3D failed to start:\n{}".format(traceback.format_exc()))


def stop(context):
    try:
        _state["job"] += 1
        pal = _palette()
        if pal:
            pal.deleteMe()
        for panel_id in PANEL_IDS:
            panel = _ui.allToolbarPanels.itemById(panel_id)
            ctrl = panel.controls.itemById(CMD_ID) if panel else None
            if ctrl:
                ctrl.deleteMe()
        cmd_def = _ui.commandDefinitions.itemById(CMD_ID)
        if cmd_def:
            cmd_def.deleteMe()
        _stop_mcp()
        if _event:
            _app.unregisterCustomEvent(EVENT_ID)
        if _mcp_event:
            _app.unregisterCustomEvent(MCP_EVENT_ID)
        _handlers.clear()
    except Exception:
        if _ui:
            _ui.messageBox("Idea to 3D failed to stop:\n{}".format(traceback.format_exc()))
