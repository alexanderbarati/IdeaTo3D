"""Printability analysis of the generated geometry inside Fusion."""

import adsk.core
import adsk.fusion

from ..core import dfm


def _bodies(occurrence):
    bodies = []
    for i in range(occurrence.bRepBodies.count):
        b = occurrence.bRepBodies.item(i)
        if b.isSolid and b.isVisible:
            bodies.append(b)
    return bodies


def analyze(occurrence, profile):
    """Return {"checks": [...], "stats": {...}} for the occurrence's bodies."""
    checks = []
    bodies = _bodies(occurrence) if occurrence and occurrence.isValid else []
    if not bodies:
        return {"checks": [{"rule": "Geometry", "status": "fail", "detail": "No solid body was created."}], "stats": {}}

    if len(bodies) > 1:
        checks.append({"rule": "Single body", "status": "warn",
                       "detail": "{} separate bodies. Join them or print them as separate parts.".format(len(bodies))})

    coords, indices = [], []
    for body in bodies:
        calc = body.meshManager.createMeshCalculator()
        calc.setQuality(adsk.fusion.TriangleMeshQualityOptions.NormalQualityTriangleMesh)
        mesh = calc.calculate()
        base = len(coords) // 3
        coords.extend(v * 10.0 for v in mesh.nodeCoordinatesAsDouble)  # cm -> mm
        indices.extend(base + i for i in mesh.nodeIndices)

    report = dfm.mesh_report(coords, indices, profile)
    report["checks"] = checks + report["checks"]
    prof = dfm.normalize_profile(profile)
    report["stats"]["mass_g"] = report["stats"].get("volume_mm3", 0) / 1000.0 * _density(prof["material"])
    return report


def _density(material):
    return {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "Nylon": 1.14, "Resin": 1.15}.get(material, 1.2)
