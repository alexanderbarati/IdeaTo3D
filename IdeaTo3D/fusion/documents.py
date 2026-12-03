"""Part documents and assemblies: save each part as its own Fusion design, then
insert the saved parts (and purchased STEP parts) into a new assembly document
and join them where they were placed."""

import math
import os
import time

import adsk.core
import adsk.fusion


def _app():
    return adsk.core.Application.get()


def _wait(seconds, until):
    """Let Fusion process events (uploads) until until() is truthy or time runs out."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            value = until()
        except Exception:
            value = None
        if value:
            return value
        adsk.doEvents()
        time.sleep(0.2)
    return None


# ------------------------------------------------------------------ folders
def project_folder(path):
    """Return (creating as needed) a folder in the active Fusion project, e.g. "IdeaTo3D/Table lamp"."""
    app = _app()
    project = app.data.activeProject
    if project is None:
        raise RuntimeError("No active Fusion project. Open the Data Panel and pick a project once.")
    folder = project.rootFolder
    for part in [p.strip() for p in (path or "IdeaTo3D").replace("\\", "/").split("/") if p.strip()]:
        sub = folder.dataFolders.itemByName(part)
        if sub is None:
            sub = folder.dataFolders.add(part)
        folder = sub
    return folder


def find_file(folder, name):
    files = folder.dataFiles
    best = None
    for i in range(files.count):
        f = files.item(i)
        if f.name == name and f.fileExtension == "f3d":
            if best is None or f.versionNumber > best.versionNumber:
                best = f
    return best


# ---------------------------------------------------------------- documents
def new_design_document(name=""):
    app = _app()
    doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
    design.designType = adsk.fusion.DesignTypes.ParametricDesignType
    try:
        doc.activate()
    except Exception:
        pass
    return doc, design


def save_document(doc, name, folder, description=""):
    """Save to the cloud folder and wait until the upload has a data file (needed to insert it)."""
    existing = find_file(folder, name)
    if existing is not None and doc.dataFile is None:
        # Keep names unique so the assembly references the right version.
        name = "{} ({})".format(name, time.strftime("%H%M%S"))
    if doc.dataFile is not None and doc.dataFile.parentFolder.id == folder.id:
        if not doc.save(description or "Updated by Idea to 3D"):
            raise RuntimeError("Fusion could not save {}.".format(name))
    elif not doc.saveAs(name, folder, description, ""):
        raise RuntimeError("Fusion could not save {}.".format(name))
    data_file = _wait(180, lambda: doc.dataFile)
    if data_file is None:
        raise RuntimeError("Saved {}, but the upload did not finish within 3 minutes. Check your connection.".format(name))
    return data_file


# ---------------------------------------------------------------- placement
def matrix(x=0.0, y=0.0, z=0.0, rx=0.0, ry=0.0, rz=0.0):
    """Placement in mm and degrees (rotations applied X, then Y, then Z, then the move)."""
    m = adsk.core.Matrix3D.create()
    origin = adsk.core.Point3D.create(0, 0, 0)
    for angle, axis in ((rx, (1, 0, 0)), (ry, (0, 1, 0)), (rz, (0, 0, 1))):
        if angle:
            r = adsk.core.Matrix3D.create()
            r.setToRotation(math.radians(float(angle)), adsk.core.Vector3D.create(*axis), origin)
            m.transformBy(r)
    t = adsk.core.Matrix3D.create()
    t.translation = adsk.core.Vector3D.create(float(x) / 10.0, float(y) / 10.0, float(z) / 10.0)  # mm -> cm
    m.transformBy(t)
    return m


def _placement(spec):
    return matrix(*(spec.get(k, 0) or 0 for k in ("x", "y", "z", "rx", "ry", "rz")))


def insert_part(root, data_file, spec):
    def attempt():
        return root.occurrences.addByInsert(data_file, _placement(spec), True)
    occ = _wait(120, attempt)
    if occ is None:
        raise RuntimeError("Fusion could not insert {} (is the upload finished?).".format(data_file.name))
    return occ


def import_step(design, path, spec):
    app = _app()
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        raise RuntimeError("STEP file not found: {}".format(path))
    root = design.rootComponent
    before = root.occurrences.count
    opts = app.importManager.createSTEPImportOptions(path)
    try:
        result = app.importManager.importToTarget2(opts, root)
        occ = result.item(0) if result and result.count else None
    except Exception:
        app.importManager.importToTarget(opts, root)
        occ = None
    if occ is None:
        occ = root.occurrences.item(root.occurrences.count - 1) if root.occurrences.count > before else None
    if occ is None:
        raise RuntimeError("Fusion imported nothing from {}.".format(path))
    try:
        occ.transform2 = _placement(spec)
    except Exception:
        occ.transform = _placement(spec)
    if spec.get("name"):
        try:
            occ.component.name = spec["name"]
        except Exception:
            pass
    return occ


def rigid_join(design, occ_a, occ_b, name=""):
    """As-built rigid joint: keeps both parts exactly where they were placed."""
    joints = design.rootComponent.asBuiltJoints
    inp = joints.createInput(occ_a, occ_b, None)
    inp.setAsRigidJointMotion()
    joint = joints.add(inp)
    if name:
        try:
            joint.name = name
        except Exception:
            pass
    return joint
