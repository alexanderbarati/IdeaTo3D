"""Design-for-manufacturing checks for 3D printing.

Two layers:

* ``check_plan`` runs on the feature plan before anything is built: structure,
  references, parameter math, wall thickness, hole sizes, fillets on the bed,
  horizontal holes, build volume.
* ``mesh_report`` runs on the triangulated result from Fusion: overhang area,
  bed contact, build volume, and the best of the six axis-aligned orientations.

No Fusion imports here, so everything is unit-testable.
"""

import math
import re

from . import expressions as ex
from .schema import FEATURE_TYPES

PRINTERS = {
    "bambu_x1": {"label": "Bambu Lab X1 / P1 / A1", "volume": [256, 256, 256]},
    "prusa_mk4": {"label": "Prusa MK4", "volume": [250, 210, 220]},
    "prusa_xl": {"label": "Prusa XL", "volume": [360, 360, 360]},
    "ender3": {"label": "Creality Ender 3", "volume": [220, 220, 250]},
    "voron_350": {"label": "Voron 2.4 350", "volume": [350, 350, 340]},
    "resin_mid": {"label": "Resin (Saturn class)", "volume": [218, 123, 260]},
}

MATERIALS = {
    "PLA": {"clearance": 0.2, "notes": "Stiff, easy. Avoid parts above ~55 °C."},
    "PETG": {"clearance": 0.25, "notes": "Tougher, slightly stringy. Good for functional parts."},
    "ABS": {"clearance": 0.25, "notes": "Warps; add generous bottom chamfers and avoid large flat spans."},
    "ASA": {"clearance": 0.25, "notes": "Like ABS but UV stable."},
    "TPU": {"clearance": 0.35, "notes": "Flexible; avoid bridges and thin unsupported walls."},
    "Nylon": {"clearance": 0.3, "notes": "Strong, hygroscopic, warps."},
    "Resin": {"clearance": 0.1, "notes": "Hollow large parts with drain holes; avoid sealed cavities."},
}


def default_profile():
    return {
        "process": "FDM",
        "printer": "bambu_x1",
        "build_volume": list(PRINTERS["bambu_x1"]["volume"]),
        "material": "PLA",
        "nozzle": 0.4,
        "layer_height": 0.2,
        "max_overhang_deg": 45.0,
        "max_bridge_mm": 10.0,
    }


def normalize_profile(profile):
    p = default_profile()
    p.update({k: v for k, v in (profile or {}).items() if v not in (None, "")})
    for key in ("nozzle", "layer_height", "max_overhang_deg", "max_bridge_mm"):
        p[key] = float(p[key])
    if p.get("printer") in PRINTERS and not (profile or {}).get("build_volume"):
        p["build_volume"] = list(PRINTERS[p["printer"]]["volume"])
    p["build_volume"] = [float(v) for v in p["build_volume"]]
    if p["process"] == "SLA":
        p["min_wall"] = 0.8
        p["min_feature"] = 0.4
        p["min_hole"] = 0.8
    else:
        line = p["nozzle"] * 1.125
        p["min_wall"] = round(max(0.8, 3 * line * 0.9), 2)  # ~3 perimeters
        p["min_feature"] = round(2 * p["nozzle"], 2)
        p["min_hole"] = 2.0
    p["clearance"] = MATERIALS.get(p["material"], MATERIALS["PLA"])["clearance"]
    return p


def _check(rule, status, detail, feature=None):
    c = {"rule": rule, "status": status, "detail": detail}
    if feature:
        c["feature"] = feature
    return c


_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def validate_structure(plan):
    """Hard errors that would stop the builder. Returns a list of strings."""
    errors = []
    if not isinstance(plan, dict):
        return ["Plan is not an object."]
    feats = plan.get("features") or []
    if not feats:
        errors.append("Plan has no features.")
    names = set()
    for p in plan.get("parameters") or []:
        n = p.get("name", "")
        if not _NAME_RE.match(n):
            errors.append("Parameter name '{}' is not a valid identifier.".format(n))
        if n in names:
            errors.append("Parameter '{}' is defined twice.".format(n))
        names.add(n)
    seen = set()
    for i, f in enumerate(feats):
        fid = f.get("id") or "#{}".format(i + 1)
        if f.get("type") not in FEATURE_TYPES:
            errors.append("Feature '{}' has unknown type '{}'.".format(fid, f.get("type")))
        if fid in seen:
            errors.append("Feature id '{}' is used twice.".format(fid))
        refs = list(f.get("features") or [])
        if f.get("target"):
            refs.append(f["target"])
        edges = f.get("edges") or {}
        if edges.get("mode", "").startswith("feature_"):
            refs.append(edges.get("feature", ""))
        for r in refs:
            if r not in seen:
                errors.append("Feature '{}' references '{}', which is not defined before it.".format(fid, r))
        if f.get("type") == "extrude" and not f.get("shapes"):
            errors.append("Extrude '{}' has no shapes.".format(fid))
        if f.get("type") == "revolve" and len(f.get("profile_points") or []) < 3:
            errors.append("Revolve '{}' needs at least 3 profile points.".format(fid))
        seen.add(fid)
    if feats and not (feats[0].get("type") in ("extrude", "revolve") and feats[0].get("operation") == "new_body"):
        errors.append("The first feature must be an extrude or revolve that creates a new body.")
    return errors


def _ev(expr, values):
    try:
        return ex.evaluate(expr, values)
    except ex.ExpressionError:
        return None


def check_plan(plan, profile=None):
    """Static printability checks on the plan. Returns a list of check dicts."""
    prof = normalize_profile(profile)
    checks = []
    for err in validate_structure(plan):
        checks.append(_check("Plan structure", "fail", err))

    values, perr = ex.evaluate_parameters(plan.get("parameters") or [])
    for e in perr:
        checks.append(_check("Parameter math", "fail", e))
    if not perr:
        checks.append(_check("Parameter math", "pass", "All {} parameters evaluate.".format(len(values))))

    # Every expression used by features must evaluate.
    bad_expr = []
    for f in plan.get("features") or []:
        for expr in _feature_expressions(f):
            if _ev(expr, values) is None:
                bad_expr.append("{}: '{}'".format(f.get("id"), expr))
    if bad_expr:
        checks.append(_check("Feature expressions", "fail", "Cannot evaluate " + "; ".join(bad_expr[:6])))

    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    thin, small_holes, horiz_holes = [], [], []
    for f in plan.get("features") or []:
        t = f.get("type")
        fid = f.get("id")
        if t == "extrude":
            d = _ev(f.get("distance", "0"), values)
            if d is not None and d <= 0:
                checks.append(_check("Extrude distance", "fail", "Extrude '{}' has distance {:.2f} mm; it must be positive.".format(fid, d), fid))
            plane = f.get("sketch", {}).get("plane", "XY")
            off = _ev(f.get("sketch", {}).get("offset", "0"), values) or 0.0
            for s in f.get("shapes") or []:
                dims = _shape_dims(s, values)
                if dims is None:
                    continue
                cmin = min(dims["size"])
                if f.get("operation") in ("new_body", "join") and cmin < prof["min_feature"]:
                    thin.append("{} ({:.2f} mm)".format(fid, cmin))
                if f.get("operation") == "cut" and s.get("kind") == "circle":
                    if cmin < prof["min_hole"]:
                        small_holes.append("{} (Ø{:.2f} mm)".format(fid, cmin))
                    if plane != "XY" and cmin > 7.0:
                        horiz_holes.append("{} (Ø{:.1f} mm)".format(fid, cmin))
                if f.get("operation") in ("new_body", "join") and d:
                    _grow_bbox(lo, hi, plane, off, d, f.get("direction"), dims)
        elif t == "shell":
            th = _ev(f.get("thickness", "0"), values)
            if th is not None:
                status = "fail" if th < prof["min_wall"] else "pass"
                checks.append(_check(
                    "Wall thickness", status,
                    "Shell '{}' is {:.2f} mm; minimum for {} with a {} mm nozzle is {:.2f} mm.".format(
                        fid, th, prof["process"], prof["nozzle"], prof["min_wall"]),
                    fid))
        elif t == "fillet":
            r = _ev(f.get("radius", "0"), values)
            if r is not None and r <= 0:
                checks.append(_check("Fillet radius", "fail", "Fillet '{}' radius must be positive.".format(fid), fid))
            if (f.get("edges") or {}).get("mode") == "bottom" and prof["process"] == "FDM":
                checks.append(_check(
                    "Bed edges", "warn",
                    "Fillet '{}' rounds edges on the build plate, which creates an overhang and lifts corners. Use a 0.4–1 mm chamfer on bottom edges instead.".format(fid),
                    fid))
        elif t == "revolve":
            for pt in f.get("profile_points") or []:
                x = _ev(pt.get("x", "0"), values)
                if x is not None and x < -1e-6:
                    checks.append(_check("Revolve profile", "fail", "Revolve '{}' has a point left of the axis (x = {:.2f}).".format(fid, x), fid))
                    break

    if thin:
        checks.append(_check("Minimum feature size", "warn",
                             "Features thinner than {:.2f} mm may not print: {}.".format(prof["min_feature"], ", ".join(thin))))
    else:
        checks.append(_check("Minimum feature size", "pass", "No additive feature below {:.2f} mm.".format(prof["min_feature"])))
    if small_holes:
        checks.append(_check("Small holes", "warn",
                             "Holes below Ø{:.1f} mm print undersized or close up; drill them after printing or enlarge: {}.".format(prof["min_hole"], ", ".join(small_holes))))
    if horiz_holes:
        checks.append(_check("Horizontal holes", "warn",
                             "Horizontal holes above ~7 mm sag at the top without support; consider a teardrop or diamond top: {}.".format(", ".join(horiz_holes))))

    if all(math.isfinite(v) for v in lo + hi):
        size = [hi[i] - lo[i] for i in range(3)]
        vol = prof["build_volume"]
        fits = all(size[i] <= vol[i] + 1e-6 for i in range(3))
        checks.append(_check(
            "Build volume", "pass" if fits else "fail",
            "Approx. size {:.0f} × {:.0f} × {:.0f} mm vs printer {:.0f} × {:.0f} × {:.0f} mm.".format(*(size + vol))))
        if lo[2] < -0.01:
            checks.append(_check("Flat base", "warn",
                                 "Geometry goes below Z = 0 ({:.2f} mm). The bed should be at Z = 0.".format(lo[2])))
    return checks


def _feature_expressions(f):
    keys = ("distance", "angle", "radius", "thickness", "x_count", "x_spacing", "y_count", "y_spacing", "count")
    out = [f[k] for k in keys if isinstance(f.get(k), str)]
    if f.get("type") == "extrude":
        out.append(f.get("sketch", {}).get("offset", "0"))
        for s in f.get("shapes") or []:
            for k in ("cx", "cy", "width", "height", "diameter"):
                if k in s:
                    out.append(s[k])
            for pt in s.get("points") or []:
                out.extend([pt["x"], pt["y"]])
    for pt in f.get("profile_points") or []:
        out.extend([pt["x"], pt["y"]])
    return out


def _shape_dims(s, values):
    k = s.get("kind")
    if k == "rectangle":
        v = [_ev(s.get(n, "0"), values) for n in ("cx", "cy", "width", "height")]
        if None in v:
            return None
        cx, cy, w, h = v
        return {"min": (cx - w / 2, cy - h / 2), "max": (cx + w / 2, cy + h / 2), "size": (abs(w), abs(h))}
    if k == "circle":
        v = [_ev(s.get(n, "0"), values) for n in ("cx", "cy", "diameter")]
        if None in v:
            return None
        cx, cy, d = v
        return {"min": (cx - d / 2, cy - d / 2), "max": (cx + d / 2, cy + d / 2), "size": (abs(d), abs(d))}
    if k == "polygon":
        pts = [(_ev(p["x"], values), _ev(p["y"], values)) for p in s.get("points") or []]
        if not pts or any(None in p for p in pts):
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return {"min": (min(xs), min(ys)), "max": (max(xs), max(ys)), "size": (max(xs) - min(xs), max(ys) - min(ys))}
    return None


_PLANE_AXES = {"XY": (0, 1, 2), "XZ": (0, 2, 1), "YZ": (1, 2, 0)}


def _grow_bbox(lo, hi, plane, offset, dist, direction, dims):
    u, v, n = _PLANE_AXES.get(plane, (0, 1, 2))
    if direction == "symmetric":
        n0, n1 = offset - dist / 2, offset + dist / 2
    elif direction == "negative":
        n0, n1 = offset - dist, offset
    else:
        n0, n1 = offset, offset + dist
    for axis, a, b in ((u, dims["min"][0], dims["max"][0]), (v, dims["min"][1], dims["max"][1]), (n, n0, n1)):
        lo[axis] = min(lo[axis], a, b)
        hi[axis] = max(hi[axis], a, b)


# --------------------------------------------------------------------------
# Mesh analysis (geometry produced by Fusion)
# --------------------------------------------------------------------------

ORIENTATIONS = {
    "as modeled": lambda x, y, z: (x, y, z),
    "upside down": lambda x, y, z: (x, -y, -z),
    "on front (-Y down)": lambda x, y, z: (x, -z, y),
    "on back (+Y down)": lambda x, y, z: (x, z, -y),
    "on left (-X down)": lambda x, y, z: (-z, y, x),
    "on right (+X down)": lambda x, y, z: (z, y, -x),
}


def _triangles(coords, indices):
    pts = [(coords[i], coords[i + 1], coords[i + 2]) for i in range(0, len(coords), 3)]
    tris = [(pts[indices[i]], pts[indices[i + 1]], pts[indices[i + 2]]) for i in range(0, len(indices), 3)]
    # Make sure normals point outward: flip winding if signed volume < 0.
    vol = 0.0
    for a, b, c in tris:
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]))
    if vol < 0:
        tris = [(a, c, b) for a, b, c in tris]
    return tris, abs(vol) / 6.0


def _orientation_stats(tris, rot, max_overhang_deg, bed_tol=0.05):
    rtris = [tuple(rot(*p) for p in t) for t in tris]
    zmin = min(p[2] for t in rtris for p in t)
    limit = math.sin(math.radians(max_overhang_deg))
    overhang = bed = total = 0.0
    worst = 0.0
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for a, b, c in rtris:
        for p in (a, b, c):
            for i in range(3):
                lo[i] = min(lo[i], p[i])
                hi[i] = max(hi[i], p[i])
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length == 0:
            continue
        area = length / 2.0
        total += area
        nz /= length
        on_bed = max(a[2], b[2], c[2]) - zmin < bed_tol
        if nz < -0.999 and on_bed:
            bed += area
            continue
        if nz < 0 and not on_bed:
            angle = math.degrees(math.asin(min(1.0, -nz)))  # 0 = vertical wall, 90 = ceiling
            if -nz > limit + 1e-9:
                overhang += area
                worst = max(worst, angle)
    size = [hi[i] - lo[i] for i in range(3)]
    return {"overhang_area": overhang, "bed_area": bed, "surface_area": total, "worst_overhang_deg": worst, "size": size}


def mesh_report(coords_mm, indices, profile=None):
    """Analyse a triangle mesh (flat xyz list in mm + flat index list)."""
    prof = normalize_profile(profile)
    tris, volume = _triangles(coords_mm, indices)
    if not tris:
        return {"checks": [_check("Geometry", "fail", "No geometry was produced.")], "stats": {}}
    results = {name: _orientation_stats(tris, rot, prof["max_overhang_deg"]) for name, rot in ORIENTATIONS.items()}
    cur = results["as modeled"]

    def score(r):
        fits = all(r["size"][i] <= prof["build_volume"][i] for i in range(3))
        return (0 if fits else 1, r["overhang_area"] - 0.25 * r["bed_area"])

    best_name = min(results, key=lambda n: score(results[n]))
    checks = []
    vol = prof["build_volume"]
    fits = all(cur["size"][i] <= vol[i] + 1e-6 for i in range(3))
    checks.append(_check("Build volume", "pass" if fits else "fail",
                         "Part is {:.1f} × {:.1f} × {:.1f} mm; printer fits {:.0f} × {:.0f} × {:.0f} mm.".format(*(cur["size"] + vol))))
    pct = 100.0 * cur["overhang_area"] / cur["surface_area"] if cur["surface_area"] else 0.0
    if cur["overhang_area"] < 1.0:
        checks.append(_check("Overhangs", "pass", "No surface steeper than {:.0f}° from vertical.".format(prof["max_overhang_deg"])))
    else:
        checks.append(_check("Overhangs", "warn" if pct < 8 else "fail",
                             "{:.0f} mm² ({:.1f}% of surface) overhangs more than {:.0f}°, worst {:.0f}°. Needs supports, chamfers or a different orientation.".format(
                                 cur["overhang_area"], pct, prof["max_overhang_deg"], cur["worst_overhang_deg"])))
    if cur["bed_area"] < 25.0:
        checks.append(_check("Bed contact", "fail" if cur["bed_area"] < 1 else "warn",
                             "Only {:.0f} mm² touches the bed. Add a flat base or use a brim.".format(cur["bed_area"])))
    else:
        checks.append(_check("Bed contact", "pass", "{:.0f} mm² flat contact with the bed.".format(cur["bed_area"])))
    b = results[best_name]
    if best_name != "as modeled" and score(b)[0] < score(cur)[0]:
        checks.append(_check("Orientation", "warn",
                             "It only fits the printer when printed {} ({:.0f} × {:.0f} × {:.0f} mm).".format(best_name, *b["size"])))
    elif best_name != "as modeled" and b["overhang_area"] < cur["overhang_area"] - 1.0 and score(b) < score(cur):
        checks.append(_check("Orientation", "warn",
                             "Printing it {} reduces overhangs from {:.0f} to {:.0f} mm² (bed contact {:.0f} mm²).".format(
                                 best_name, cur["overhang_area"], b["overhang_area"], b["bed_area"])))
    else:
        checks.append(_check("Orientation", "pass", "The modeled orientation is the best of the six flat orientations."))
    stats = {
        "volume_mm3": volume,
        "size_mm": cur["size"],
        "surface_mm2": cur["surface_area"],
        "overhang_mm2": cur["overhang_area"],
        "bed_mm2": cur["bed_area"],
        "best_orientation": best_name,
    }
    return {"checks": checks, "stats": stats}


def score_checks(checks):
    """0-100 printability score from a list of checks."""
    s = 100
    for c in checks:
        if c["status"] == "fail":
            s -= 25
        elif c["status"] == "warn":
            s -= 8
    return max(0, s)


DENSITY = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "Nylon": 1.14, "Resin": 1.15}
_RANK = {"pass": 0, "warn": 1, "fail": 2}


def is_reference_name(name):
    """Bodies named "REF ...", "REF_...", "ref-...", "Purchased - ..." or containing "reference" are not printed."""
    n = (name or "").strip()
    low = n.lower()
    return bool(re.match(r"(?i)ref(?:$|[\s_\-:.(\[])", n)) or "reference" in low or low.startswith("purchased")


def parts_report(parts, profile=None):
    """Check every printable part on its own.

    parts: [{"name", "coords" (flat xyz mm), "indices", "reference"?: bool, "component"?: str}]
    Returns {"parts": [...], "checks": [one summary per part], "stats": {...}, "score": int}.
    """
    prof = normalize_profile(profile)
    density = DENSITY.get(prof["material"], 1.2)
    out, summary = [], []
    total_mass = total_vol = 0.0
    for p in parts:
        name = p.get("name") or "Body"
        entry = {"name": name, "component": p.get("component", "")}
        if p.get("reference") or is_reference_name(name):
            entry.update({"reference": True, "status": "skip", "score": None, "checks": [],
                          "stats": {}, "detail": "Reference body, not printed."})
            out.append(entry)
            continue
        rep = mesh_report(p.get("coords") or [], p.get("indices") or [], prof)
        stats = rep["stats"]
        if stats:
            stats["mass_g"] = stats["volume_mm3"] / 1000.0 * density
            total_mass += stats["mass_g"]
            total_vol += stats["volume_mm3"]
        worst = max((c["status"] for c in rep["checks"]), key=lambda s: _RANK.get(s, 0), default="pass")
        problems = [c for c in rep["checks"] if c["status"] != "pass"]
        if problems:
            detail = "; ".join("{}: {}".format(c["rule"], c["detail"]) for c in problems)
        else:
            size = stats.get("size_mm") or [0, 0, 0]
            detail = "Prints as is ({:.0f} × {:.0f} × {:.0f} mm).".format(*size)
        entry.update({"reference": False, "status": worst, "score": score_checks(rep["checks"]),
                      "checks": rep["checks"], "stats": stats, "detail": detail})
        out.append(entry)
        summary.append(_check("Part: " + name, worst, detail))
    printable = [e for e in out if not e["reference"]]
    if not printable:
        summary.append(_check("Geometry", "fail", "No printable solid body was found."))
    scores = [e["score"] for e in printable]
    stats = {"parts": len(printable), "reference_parts": len(out) - len(printable),
             "volume_mm3": total_vol, "mass_g": total_mass}
    return {"parts": out, "checks": summary, "stats": stats, "score": min(scores) if scores else 0}
