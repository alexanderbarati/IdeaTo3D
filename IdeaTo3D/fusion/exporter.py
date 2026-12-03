"""Export the generated part for printing."""

import os
import re

import adsk.core
import adsk.fusion


def _safe(name):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "part").strip("_") or "part"


def ask_path(fmt, name):
    ui = adsk.core.Application.get().userInterface
    dlg = ui.createFileDialog()
    dlg.title = "Export {}".format(fmt.upper())
    dlg.filter = {"stl": "STL (*.stl)", "3mf": "3MF (*.3mf)", "step": "STEP (*.step)"}[fmt]
    dlg.initialFilename = _safe(name) + "." + fmt
    if dlg.showSave() != adsk.core.DialogResults.DialogOK:
        return None
    return dlg.filename


def export(occurrence, fmt, path):
    """occurrence may also be a component (e.g. the root of a part document)."""
    design = adsk.fusion.Design.cast(adsk.core.Application.get().activeProduct)
    em = design.exportManager
    if fmt == "stl":
        opts = em.createSTLExportOptions(occurrence, path)
        opts.meshRefinement = adsk.fusion.MeshRefinementSettings.MeshRefinementHigh
        opts.isBinaryFormat = True
        try:
            opts.sendToPrintUtility = False
        except Exception:
            pass
    elif fmt == "3mf":
        opts = em.createC3MFExportOptions(occurrence, path)
        try:
            opts.meshRefinement = adsk.fusion.MeshRefinementSettings.MeshRefinementHigh
        except Exception:
            pass
    elif fmt == "step":
        opts = em.createSTEPExportOptions(path, getattr(occurrence, "component", occurrence))
    else:
        raise ValueError("Unknown format " + fmt)
    if not em.execute(opts):
        raise RuntimeError("Fusion could not export the file.")
    return os.path.abspath(path)
