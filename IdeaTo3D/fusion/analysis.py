"""Printability analysis of the geometry inside Fusion, one part (solid body) at a time."""

import adsk.core
import adsk.fusion

from ..core import dfm


def _solid_visible(body):
    try:
        return body.isSolid and body.isVisible
    except Exception:
        return False


def bodies_of_occurrence(occurrence):
    """Visible solid bodies of an occurrence and its sub-occurrences."""
    if occurrence is None or not occurrence.isValid:
        return []
    found = [(occurrence.component.name, b) for b in occurrence.bRepBodies if _solid_visible(b)]
    for sub in occurrence.childOccurrences:
        found += bodies_of_occurrence(sub)
    return found


def bodies_of_design(design):
    """Every visible solid body in the design (root bodies + all occurrences)."""
    root = design.rootComponent
    found = [(root.name, b) for b in root.bRepBodies if _solid_visible(b)]
    for occ in root.allOccurrences:
        try:
            if not occ.isLightBulbOn or not occ.isVisible:
                continue
        except Exception:
            pass
        found += [(_label(occ), b) for b in occ.bRepBodies if _solid_visible(b)]
    return found


def _label(occ):
    """Component name, or the reference/purchased ancestor it sits in (e.g. a STEP sub-assembly)."""
    try:
        for seg in occ.fullPathName.split("+"):
            name = seg.rsplit(":", 1)[0]
            if dfm.is_reference_name(name):
                return name
    except Exception:
        pass
    return occ.component.name


def bodies_of_selection(ui):
    found = []
    sels = ui.activeSelections
    for i in range(sels.count):
        ent = sels.item(i).entity
        body = adsk.fusion.BRepBody.cast(ent)
        if body is None:
            face = adsk.fusion.BRepFace.cast(ent)
            body = face.body if face else None
        if body is not None and body.isSolid:
            found.append((body.parentComponent.name, body))
            continue
        occ = adsk.fusion.Occurrence.cast(ent)
        if occ is not None:
            found += bodies_of_occurrence(occ)
    return found


def _mesh_mm(body):
    calc = body.meshManager.createMeshCalculator()
    calc.setQuality(adsk.fusion.TriangleMeshQualityOptions.NormalQualityTriangleMesh)
    mesh = calc.calculate()
    return [v * 10.0 for v in mesh.nodeCoordinatesAsDouble], list(mesh.nodeIndices)  # cm -> mm


def analyze_bodies(named_bodies, profile):
    """named_bodies: [(component_name, BRepBody)]. Returns dfm.parts_report(...)."""
    parts, seen = [], set()
    for comp, body in named_bodies:
        try:
            key = body.entityToken
        except Exception:
            key = id(body)
        if key in seen:
            continue
        seen.add(key)
        name = body.name if comp in ("", body.name) else "{} / {}".format(comp, body.name)
        if dfm.is_reference_name(body.name) or dfm.is_reference_name(comp):
            parts.append({"name": name, "component": comp, "reference": True})
            continue
        coords, indices = _mesh_mm(body)
        parts.append({"name": name, "component": comp, "coords": coords, "indices": indices})
    return dfm.parts_report(parts, profile)


def analyze(occurrence, profile):
    """Per-part report for the generated occurrence."""
    return analyze_bodies(bodies_of_occurrence(occurrence), profile)
