"""Idea to 3D: an AI design assistant add-in for Autodesk Fusion.

Describe a product, add photos or a reference model, and Claude produces a
parametric feature plan that this add-in builds as an editable Fusion
timeline, then checks it for 3D printability and exports STL/3MF/STEP.
"""

import importlib
import json
import os
import subprocess
import sys
import threading
import traceback

import adsk.core
import adsk.fusion

from .core import ai_client, dfm, settings as settings_store

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
CMD_ID = "IdeaTo3D_Open"
PALETTE_ID = "IdeaTo3D_Palette"
EVENT_ID = "IdeaTo3D_WorkerEvent"
PANEL_IDS = ["SolidScriptsAddinsPanel", "SolidCreatePanel"]

_app = None
_ui = None
_handlers = []
_event = None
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


def _python_exe():
    cands = []
    exe = sys.executable or ""
    if os.path.basename(exe).lower().startswith("python"):
        cands.append(exe)
    if os.name == "nt":
        cands += [os.path.join(sys.prefix, "python.exe"), os.path.join(sys.prefix, "Python", "python.exe")]
    else:
        cands += [os.path.join(sys.prefix, "bin", "python3"), os.path.join(sys.prefix, "bin", "python")]
    for c in cands:
        if os.path.isfile(c):
            return c
    raise RuntimeError("Could not find Fusion's Python executable (sys.prefix = {}).".format(sys.prefix))


def _install_deps():
    def worker():
        try:
            py = _python_exe()
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            os.makedirs(ai_client.LIB_DIR, exist_ok=True)
            subprocess.run([py, "-m", "ensurepip", "--upgrade"], capture_output=True, creationflags=flags)
            proc = subprocess.run(
                [py, "-m", "pip", "install", "--upgrade", "--target", ai_client.LIB_DIR, "anthropic"],
                capture_output=True, text=True, creationflags=flags)
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or proc.stdout or "pip failed")[-1500:])
            _fire("deps", 0, ok=True, message="Installed the Anthropic SDK into the add-in's lib folder.")
        except Exception as exc:
            _fire("deps", 0, ok=False, message=str(exc))

    _send("deps", {"busy": True, "message": "Installing… this can take a minute."})
    threading.Thread(target=worker, daemon=True).start()


# --------------------------------------------------------------------------
# Main-thread work: build, analyze, report
# --------------------------------------------------------------------------

def _build_and_report(plan, info=None):
    structure = dfm.validate_structure(plan)
    if structure and not plan.get("features"):
        _send("error", {"message": "The plan could not be built: " + "; ".join(structure)})
        return

    from .fusion import builder  # needs adsk; import lazily
    old = _occurrence()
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
    try:
        _app.activeViewport.fit()
    except Exception:
        pass
    _report(plan, b.results, info)


def _report(plan, feature_results=None, info=None):
    profile = _profile()
    static = dfm.check_plan(plan, profile)
    # Static build-volume/flat-base estimates are superseded by the real geometry.
    static = [c for c in static if c["rule"] not in ("Build volume",)]
    geo = {"checks": [], "stats": {}}
    occ = _occurrence()
    if occ is not None:
        try:
            from .fusion import analysis
            geo = analysis.analyze(occ, profile)
        except Exception as exc:
            _log(traceback.format_exc())
            geo["checks"].append({"rule": "Geometry analysis", "status": "warn", "detail": str(exc)})
    if feature_results is None:
        feature_results = (_state.get("report") or {}).get("features", [])
    failed = [f for f in feature_results if f["status"] == "error"]
    checks = []
    if failed:
        checks.append({"rule": "Timeline", "status": "fail",
                       "detail": "{} of {} features failed to build.".format(len(failed), len(feature_results))})
    elif feature_results:
        checks.append({"rule": "Timeline", "status": "pass",
                       "detail": "All {} features built and are editable in the timeline.".format(len(feature_results))})
    checks += geo["checks"] + [c for c in static if c["status"] != "pass" or c["rule"] in ("Parameter math", "Wall thickness")]
    report = {
        "plan": plan,
        "features": feature_results,
        "checks": checks,
        "score": dfm.score_checks(checks),
        "stats": geo.get("stats", {}),
        "parameters": _param_rows(plan),
        "info": info or (_state.get("report") or {}).get("info"),
    }
    _state["report"] = report
    _send("result", report)

    needs_fix = any(c["status"] == "fail" for c in checks)
    if needs_fix and _settings.get("auto_fix") and _state["fix_rounds"] < 2 and info is not None:
        _state["fix_rounds"] += 1
        _start_generation(_state.get("last_request", ""), None, "fix")


# --------------------------------------------------------------------------
# Event handlers
# --------------------------------------------------------------------------

class WorkerEventHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        try:
            data = json.loads(args.additionalInfo)
            kind = data.get("kind")
            if kind == "deps":
                importlib.invalidate_caches()
                _send("deps", {"busy": False, "ok": data.get("ok"), "message": data.get("message"),
                               "sdk": ai_client.sdk_available()})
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
                          "reference": _ref_public()}
            elif action == "save_settings":
                for k in ("model", "effort", "replace_previous", "auto_fix"):
                    if k in data:
                        _settings[k] = data[k]
                if data.get("api_key"):
                    _settings["api_key"] = data["api_key"].strip()
                if data.get("clear_key"):
                    _settings["api_key"] = ""
                if isinstance(data.get("profile"), dict):
                    _settings["profile"].update(data["profile"])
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
                if _state.get("plan"):
                    _report(_state["plan"])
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
    global _app, _ui, _event, _settings
    try:
        _app = adsk.core.Application.get()
        _ui = _app.userInterface
        _settings = settings_store.load()

        _event = _app.registerCustomEvent(EVENT_ID)
        on_worker = WorkerEventHandler()
        _event.add(on_worker)
        _handlers.append(on_worker)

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
        if _event:
            _app.unregisterCustomEvent(EVENT_ID)
        _handlers.clear()
    except Exception:
        if _ui:
            _ui.messageBox("Idea to 3D failed to stop:\n{}".format(traceback.format_exc()))
