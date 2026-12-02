"""Use an existing model (selected in Fusion, or imported from a file) as a reference."""

import base64
import os
import tempfile

import adsk.core
import adsk.fusion


def _design():
    design = adsk.fusion.Design.cast(adsk.core.Application.get().activeProduct)
    if not design:
        raise RuntimeError("Open a Fusion design first.")
    return design


def _capture_viewport():
    app = adsk.core.Application.get()
    path = os.path.join(tempfile.gettempdir(), "idea_to_3d_reference.png")
    try:
        app.activeViewport.fit()
    except Exception:
        pass
    if not app.activeViewport.saveAsImageFile(path, 1200, 900):
        return None
    with open(path, "rb") as fh:
        data = base64.standard_b64encode(fh.read()).decode("ascii")
    return {"media_type": "image/png", "data": data}


def _describe_brep(bodies):
    lines = []
    for b in bodies:
        bb = b.boundingBox
        size = [(bb.maxPoint.x - bb.minPoint.x) * 10, (bb.maxPoint.y - bb.minPoint.y) * 10, (bb.maxPoint.z - bb.minPoint.z) * 10]
        planar = cyl = other = 0
        for i in range(b.faces.count):
            st = b.faces.item(i).geometry.surfaceType
            if st == adsk.core.SurfaceTypes.PlaneSurfaceType:
                planar += 1
            elif st == adsk.core.SurfaceTypes.CylinderSurfaceType:
                cyl += 1
            else:
                other += 1
        lines.append(
            "- Body '{}': bounding box {:.1f} x {:.1f} x {:.1f} mm (X x Y x Z), min corner ({:.1f}, {:.1f}, {:.1f}) mm, "
            "volume {:.0f} mm^3, {} faces ({} planar, {} cylindrical, {} other).".format(
                b.name, size[0], size[1], size[2], bb.minPoint.x * 10, bb.minPoint.y * 10, bb.minPoint.z * 10,
                b.volume * 1000, b.faces.count, planar, cyl, other))
        # Hole sizes help Claude match mating features.
        holes = sorted({round(b.faces.item(i).geometry.radius * 20, 2) for i in range(b.faces.count)
                        if b.faces.item(i).geometry.surfaceType == adsk.core.SurfaceTypes.CylinderSurfaceType})
        if holes:
            lines.append("  Cylindrical diameters (mm): " + ", ".join("{:g}".format(h) for h in holes[:20]))
    return lines


def _describe_mesh(meshes):
    lines = []
    for m in meshes:
        bb = m.boundingBox
        size = [(bb.maxPoint.x - bb.minPoint.x) * 10, (bb.maxPoint.y - bb.minPoint.y) * 10, (bb.maxPoint.z - bb.minPoint.z) * 10]
        lines.append("- Mesh '{}': bounding box {:.1f} x {:.1f} x {:.1f} mm, {} triangles.".format(
            m.name, size[0], size[1], size[2], m.mesh.triangleCount))
    return lines


def from_selection():
    ui = adsk.core.Application.get().userInterface
    sel = ui.activeSelections
    bodies, meshes = [], []
    for i in range(sel.count):
        e = sel.item(i).entity
        if isinstance(e, adsk.fusion.BRepBody):
            bodies.append(e)
        elif isinstance(e, adsk.fusion.MeshBody):
            meshes.append(e)
        elif isinstance(e, adsk.fusion.Occurrence):
            bodies.extend(e.bRepBodies.item(j) for j in range(e.bRepBodies.count))
            meshes.extend(e.component.meshBodies.item(j) for j in range(e.component.meshBodies.count))
    if not bodies and not meshes:
        raise RuntimeError("Select a body, mesh or component in the canvas first.")
    lines = _describe_brep(bodies) + _describe_mesh(meshes)
    name = (bodies or meshes)[0].name
    return {"name": name, "summary": "\n".join(lines), "image": _capture_viewport()}


def import_file():
    app = adsk.core.Application.get()
    ui = app.userInterface
    design = _design()
    dlg = ui.createFileDialog()
    dlg.title = "Import reference model"
    dlg.filter = "3D models (*.step;*.stp;*.iges;*.igs;*.f3d;*.stl;*.obj;*.3mf);;All files (*.*)"
    if dlg.showOpen() != adsk.core.DialogResults.DialogOK:
        return None
    path = dlg.filename
    ext = os.path.splitext(path)[1].lower()
    root = design.rootComponent
    if ext in (".stl", ".obj", ".3mf"):
        added = root.meshBodies.add(path, adsk.fusion.MeshUnits.MillimeterMeshUnit)
        meshes = [added.item(i) for i in range(added.count)]
        lines = _describe_mesh(meshes)
    else:
        im = app.importManager
        if ext in (".step", ".stp"):
            opts = im.createSTEPImportOptions(path)
        elif ext in (".iges", ".igs"):
            opts = im.createIGESImportOptions(path)
        elif ext == ".f3d":
            opts = im.createFusionArchiveImportOptions(path)
        else:
            raise RuntimeError("Unsupported file type: " + ext)
        before = root.occurrences.count
        im.importToTarget(opts, root)
        bodies = []
        for i in range(before, root.occurrences.count):
            occ = root.occurrences.item(i)
            bodies.extend(occ.bRepBodies.item(j) for j in range(occ.bRepBodies.count))
        lines = _describe_brep(bodies)
    return {"name": os.path.basename(path), "summary": "Imported from {}:\n{}".format(os.path.basename(path), "\n".join(lines)),
            "image": _capture_viewport()}
