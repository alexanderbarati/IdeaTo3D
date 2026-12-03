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

import adsk.core
import adsk.fusion

from .core import ai_client, dfm, installer, updater, settings as settings_store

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
                          "maintenance": _maint["busy"]}
                due = time.time() - float(_settings.get("last_update_check") or 0) > 12 * 3600
                if _settings.get("check_updates", True) and due and (_settings.get("update_source") or {}).get("repo"):
                    _check_update(silent=True)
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
                for k in ("model", "effort", "replace_previous", "auto_fix", "check_updates"):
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
        try:
            from .core import wheels
            wheels.activate_pending(installer.LIB_DIR)  # finish an install that needed a restart
        except Exception:
            _log(traceback.format_exc())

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
