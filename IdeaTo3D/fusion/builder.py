"""Executes a feature plan as real, editable Fusion features.

Every plan parameter becomes a Fusion user parameter, every dimension is a
Fusion expression (so the timeline stays linked to the parameters), sketches
get driving dimensions where possible, and all features are named after the
plan so the timeline reads like a designer built it.
"""

import re

import adsk.core
import adsk.fusion

_ZERO_RE = re.compile(r"^\s*[-+]?0*(\.0*)?\s*(mm|cm|in|m)?\s*$")


def _vi(expr):
    return adsk.core.ValueInput.createByString(str(expr))


class PlanBuilder:
    def __init__(self, plan, log=None):
        self.app = adsk.core.Application.get()
        self.design = adsk.fusion.Design.cast(self.app.activeProduct)
        if not self.design:
            raise RuntimeError("Open a Fusion design (Design workspace) first.")
        if self.design.designType != adsk.fusion.DesignTypes.ParametricDesignType:
            self.design.designType = adsk.fusion.DesignTypes.ParametricDesignType
        self.um = self.design.unitsManager
        self.plan = plan
        self.log = log or (lambda msg: None)
        self.features = {}      # plan id -> Fusion feature
        self.body_names = {}    # plan id -> body name
        self.main_body = None
        self.results = []       # [{id, name, type, status, message}]
        self.comp = None
        self.occurrence = None

    # ------------------------------------------------------------------ api
    def build(self, into_root=False):
        """Build the plan. into_root=True builds straight into the root component
        (a part document); otherwise into a new sub-component. Returns the
        occurrence, or None for into_root."""
        root = self.design.rootComponent
        timeline = self.design.timeline
        start = timeline.count
        self._parameters()

        if into_root:
            occ = None
            self.comp = root
        else:
            occ = root.occurrences.addNewComponent(adsk.core.Matrix3D.create())
            self.occurrence = occ
            self.comp = occ.component
            self.comp.name = self.plan.get("name") or "AI Part"
            try:
                occ.activate()
            except Exception:
                pass

        for f in self.plan.get("features", []):
            entry = {"id": f.get("id"), "name": f.get("name"), "type": f.get("type"), "status": "ok", "message": ""}
            try:
                handler = getattr(self, "_f_" + f["type"])
                feat = handler(f)
                if feat is not None:
                    self.features[f["id"]] = feat
                    try:
                        feat.name = f.get("name") or f["id"]
                    except Exception:
                        pass
            except Exception as exc:  # keep building; report the failure
                entry["status"] = "error"
                entry["message"] = str(exc).strip().splitlines()[-1] if str(exc).strip() else repr(exc)
                self.log("Feature {} failed: {}".format(f.get("id"), exc))
            self.results.append(entry)

        try:
            self.design.activateRootComponent()
        except Exception:
            pass
        try:
            end = timeline.count - 1
            if end > start:
                group = timeline.timelineGroups.add(start, end)
                group.name = "AI: " + (self.plan.get("name") or self.comp.name)
        except Exception:
            pass
        return occ

    # ----------------------------------------------------------- parameters
    def _parameters(self):
        ups = self.design.userParameters
        for p in self.plan.get("parameters", []):
            name, expr, unit = p["name"], p["expression"], p.get("unit", "mm")
            existing = ups.itemByName(name)
            if existing:
                existing.expression = expr
                existing.comment = p.get("comment", "")
            else:
                ups.add(name, _vi(expr), unit, p.get("comment", ""))

    def _cm(self, expr):
        """Evaluate an expression via Fusion (handles parameters).

        evaluateExpression returns Fusion's internal unit (cm); "mm" only sets
        the unit used for bare numbers in the expression.
        """
        return self.um.evaluateExpression(str(expr), "mm")

    def _mm(self, expr):
        return self._cm(expr) * 10.0

    # --------------------------------------------------------------- bodies
    def _body(self, target):
        name = self.body_names.get(target) if target else self.main_body
        if not name:
            name = self.main_body
        body = self.comp.bRepBodies.itemByName(name) if name else None
        if body is None and self.comp.bRepBodies.count:
            body = self.comp.bRepBodies.item(0)
        if body is None:
            raise RuntimeError("No body to modify yet.")
        return body

    def _register_bodies(self, f, feat):
        if f.get("operation") != "new_body":
            return
        try:
            body = feat.bodies.item(0)
        except Exception:
            return
        if body is None:
            return
        try:
            body.name = f.get("name") or f["id"]
        except Exception:
            pass
        self.body_names[f["id"]] = body.name
        if self.main_body is None:
            self.main_body = body.name

    def _operation(self, op):
        ops = adsk.fusion.FeatureOperations
        return {
            "new_body": ops.NewBodyFeatureOperation,
            "join": ops.JoinFeatureOperation,
            "cut": ops.CutFeatureOperation,
            "intersect": ops.IntersectFeatureOperation,
        }[op]

    # -------------------------------------------------------------- sketches
    def _plane(self, spec, label):
        plane_name = spec.get("plane", "XY")
        base = {
            "XY": self.comp.xYConstructionPlane,
            "XZ": self.comp.xZConstructionPlane,
            "YZ": self.comp.yZConstructionPlane,
        }[plane_name]
        offset = spec.get("offset", "0 mm")
        if _ZERO_RE.match(str(offset)):
            return base, 0.0
        pin = self.comp.constructionPlanes.createInput()
        pin.setByOffset(base, _vi(offset))
        plane = self.comp.constructionPlanes.add(pin)
        try:
            plane.name = label + " plane"
        except Exception:
            pass
        return plane, self._cm(offset)

    @staticmethod
    def _model_point(plane, u, v, n):
        if plane == "XY":
            return adsk.core.Point3D.create(u, v, n)
        if plane == "XZ":
            return adsk.core.Point3D.create(u, n, v)
        return adsk.core.Point3D.create(n, u, v)  # YZ

    def _to_sketch(self, sketch, plane, u_expr, v_expr, n_cm):
        mp = self._model_point(plane, self._cm(u_expr), self._cm(v_expr), n_cm)
        sp = sketch.modelToSketchSpace(mp)
        return adsk.core.Point3D.create(sp.x, sp.y, 0)

    def _axis_map(self, sketch, plane):
        """For sketch x and y, return which plane axis (0=u, 1=v) they follow."""
        world_axes = {"XY": ("x", "y"), "XZ": ("x", "z"), "YZ": ("y", "z")}[plane]
        res = []
        for vec in (sketch.xDirection, sketch.yDirection):
            comps = {"x": abs(vec.x), "y": abs(vec.y), "z": abs(vec.z)}
            res.append(0 if comps[world_axes[0]] >= comps[world_axes[1]] else 1)
        return res

    def _set_dim(self, dim, expr, value_mm):
        if dim is None:
            return
        try:
            dim.parameter.expression = str(expr) if value_mm >= 0 else "-({})".format(expr)
        except Exception as exc:
            self.log("Could not link dimension to '{}': {}".format(expr, exc))

    def _position_point(self, sketch, plane, sk_point, u_expr, v_expr):
        """Dimension a sketch point from the sketch origin with expressions."""
        dims = sketch.sketchDimensions
        exprs = (u_expr, v_expr)
        axis_of = self._axis_map(sketch, plane)
        orient = (adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation,
                  adsk.fusion.DimensionOrientations.VerticalDimensionOrientation)
        geo = sk_point.geometry
        for i in range(2):
            expr = exprs[axis_of[i]]
            val = self._mm(expr)
            if abs(val) < 1e-6:
                continue
            text = adsk.core.Point3D.create(geo.x / 2 + (0.3 if i else 0), geo.y / 2 + (0 if i else -0.3), 0)
            try:
                d = dims.addDistanceDimension(sketch.originPoint, sk_point, orient[i], text)
                self._set_dim(d, expr, val)
            except Exception as exc:
                self.log("Position dimension skipped: {}".format(exc))

    def _draw_shapes(self, sketch, plane, n_cm, shapes):
        lines = sketch.sketchCurves.sketchLines
        circles = sketch.sketchCurves.sketchCircles
        dims = sketch.sketchDimensions
        aligned = adsk.fusion.DimensionOrientations.AlignedDimensionOrientation
        for s in shapes:
            kind = s["kind"]
            if kind == "rectangle":
                u0 = "({}) - ({}) / 2".format(s["cx"], s["width"])
                v0 = "({}) - ({}) / 2".format(s["cy"], s["height"])
                u1 = "({}) + ({}) / 2".format(s["cx"], s["width"])
                v1 = "({}) + ({}) / 2".format(s["cy"], s["height"])
                p0 = self._to_sketch(sketch, plane, u0, v0, n_cm)
                p1 = self._to_sketch(sketch, plane, u1, v1, n_cm)
                rect = lines.addTwoPointRectangle(p0, p1)
                # Width/height dimensions linked to expressions.
                done = set()
                axis_of = self._axis_map(sketch, plane)
                for i in range(rect.count):
                    ln = rect.item(i)
                    a, b = ln.startSketchPoint.geometry, ln.endSketchPoint.geometry
                    along_x = abs(a.x - b.x) > abs(a.y - b.y)
                    plane_axis = axis_of[0] if along_x else axis_of[1]
                    if plane_axis in done:
                        continue
                    done.add(plane_axis)
                    expr = s["width"] if plane_axis == 0 else s["height"]
                    mid = adsk.core.Point3D.create((a.x + b.x) / 2 + 0.2, (a.y + b.y) / 2 + 0.2, 0)
                    try:
                        d = dims.addDistanceDimension(ln.startSketchPoint, ln.endSketchPoint, aligned, mid)
                        self._set_dim(d, expr, self._mm(expr))
                    except Exception as exc:
                        self.log("Rectangle dimension skipped: {}".format(exc))
                # Locate the rectangle: dimension the corner that started at p0.
                corner = None
                for i in range(rect.count):
                    sp = rect.item(i).startSketchPoint
                    if sp.geometry.distanceTo(p0) < 1e-6:
                        corner = sp
                        break
                if corner is not None:
                    self._position_point(sketch, plane, corner, u0, v0)
            elif kind == "circle":
                c = self._to_sketch(sketch, plane, s["cx"], s["cy"], n_cm)
                circle = circles.addByCenterRadius(c, self._cm(s["diameter"]) / 2.0)
                try:
                    tp = adsk.core.Point3D.create(c.x + self._cm(s["diameter"]), c.y, 0)
                    d = dims.addDiameterDimension(circle, tp)
                    self._set_dim(d, s["diameter"], self._mm(s["diameter"]))
                except Exception as exc:
                    self.log("Diameter dimension skipped: {}".format(exc))
                self._position_point(sketch, plane, circle.centerSketchPoint, s["cx"], s["cy"])
            elif kind == "polygon":
                pts = [self._to_sketch(sketch, plane, p["x"], p["y"], n_cm) for p in s["points"]]
                self._polyline(lines, pts)

    @staticmethod
    def _polyline(lines, pts):
        if len(pts) < 3:
            raise RuntimeError("Polygon needs at least 3 points.")
        first = lines.addByTwoPoints(pts[0], pts[1])
        prev = first
        for p in pts[2:]:
            prev = lines.addByTwoPoints(prev.endSketchPoint, p)
        lines.addByTwoPoints(prev.endSketchPoint, first.startSketchPoint)

    def _profiles(self, sketch, mode):
        profs = [sketch.profiles.item(i) for i in range(sketch.profiles.count)]
        if not profs:
            raise RuntimeError("The sketch has no closed profile.")
        if mode in ("largest", "smallest"):
            profs.sort(key=lambda p: p.areaProperties().area)
            return profs[-1] if mode == "largest" else profs[0]
        coll = adsk.core.ObjectCollection.create()
        for p in profs:
            coll.add(p)
        return coll

    # -------------------------------------------------------------- features
    def _f_extrude(self, f):
        spec = f["sketch"]
        plane, n_cm = self._plane(spec, f.get("name") or f["id"])
        sketch = self.comp.sketches.add(plane)
        sketch.name = (f.get("name") or f["id"]) + " sketch"
        sketch.isComputeDeferred = True
        try:
            # Shapes are drawn in the sketch plane, so the normal coordinate
            # is the plane offset.
            self._draw_shapes(sketch, spec["plane"], n_cm, f["shapes"])
        finally:
            sketch.isComputeDeferred = False
        profile = self._profiles(sketch, f.get("profile", "all"))
        extrudes = self.comp.features.extrudeFeatures
        inp = extrudes.createInput(profile, self._operation(f["operation"]))
        direction = f.get("direction", "positive")
        if direction == "symmetric":
            inp.setSymmetricExtent(_vi(f["distance"]), True)
        else:
            extent = adsk.fusion.DistanceExtentDefinition.create(_vi(f["distance"]))
            d = (adsk.fusion.ExtentDirections.NegativeExtentDirection if direction == "negative"
                 else adsk.fusion.ExtentDirections.PositiveExtentDirection)
            inp.setOneSideExtent(extent, d)
        if f["operation"] != "new_body":
            inp.participantBodies = [self._body(f.get("target"))]
        feat = extrudes.add(inp)
        self._register_bodies(f, feat)
        return feat

    def _f_revolve(self, f):
        sketch = self.comp.sketches.add(self.comp.xZConstructionPlane)
        sketch.name = (f.get("name") or f["id"]) + " profile"
        sketch.isComputeDeferred = True
        try:
            pts = [self._to_sketch(sketch, "XZ", p["x"], p["y"], 0.0) for p in f["profile_points"]]
            self._polyline(sketch.sketchCurves.sketchLines, pts)
        finally:
            sketch.isComputeDeferred = False
        profile = self._profiles(sketch, "all")
        revolves = self.comp.features.revolveFeatures
        inp = revolves.createInput(profile, self.comp.zConstructionAxis, self._operation(f["operation"]))
        inp.setAngleExtent(False, _vi(f.get("angle") or "360 deg"))
        if f["operation"] != "new_body":
            inp.participantBodies = [self._body(f.get("target"))]
        feat = revolves.add(inp)
        self._register_bodies(f, feat)
        return feat

    def _edges(self, selector, body):
        mode = selector.get("mode", "all")
        coll = adsk.core.ObjectCollection.create()
        seen = set()

        def add(edge):
            key = edge.tempId
            if key not in seen:
                seen.add(key)
                coll.add(edge)

        if mode.startswith("feature_"):
            feat = self.features.get(selector.get("feature"))
            if feat is None:
                raise RuntimeError("Edge selector references unknown feature '{}'.".format(selector.get("feature")))
            faces = []
            part = mode.split("_", 1)[1]
            for attr in {"end": ["endFaces"], "start": ["startFaces"], "side": ["sideFaces"],
                         "all": ["faces"]}[part]:
                try:
                    col = getattr(feat, attr)
                    faces.extend(col.item(i) for i in range(col.count))
                except Exception:
                    pass
            if not faces:
                try:
                    faces = [feat.faces.item(i) for i in range(feat.faces.count)]
                except Exception:
                    pass
            for face in faces:
                for i in range(face.edges.count):
                    add(face.edges.item(i))
        else:
            bb = body.boundingBox
            zmax, zmin = bb.maxPoint.z, bb.minPoint.z
            tol = 1e-4
            for i in range(body.edges.count):
                e = body.edges.item(i)
                ebb = e.boundingBox
                if mode == "all":
                    add(e)
                elif mode == "top" and abs(ebb.maxPoint.z - zmax) < tol and abs(ebb.minPoint.z - zmax) < tol:
                    add(e)
                elif mode == "bottom" and abs(ebb.maxPoint.z - zmin) < tol and abs(ebb.minPoint.z - zmin) < tol:
                    add(e)
                elif mode == "vertical":
                    if e.geometry.curveType == adsk.core.Curve3DTypes.Line3DCurveType:
                        a, b = e.startVertex.geometry, e.endVertex.geometry
                        if abs(a.x - b.x) < tol and abs(a.y - b.y) < tol and abs(a.z - b.z) > tol:
                            add(e)
        if coll.count == 0:
            raise RuntimeError("No edges matched selector '{}'.".format(mode))
        return coll

    def _f_fillet(self, f):
        body = self._body(f.get("target"))
        edges = self._edges(f["edges"], body)
        fillets = self.comp.features.filletFeatures
        inp = fillets.createInput()
        try:
            inp.edgeSetInputs.addConstantRadiusEdgeSet(edges, _vi(f["radius"]), True)
        except AttributeError:
            inp.addConstantRadiusEdgeSet(edges, _vi(f["radius"]), True)
        try:
            inp.isRollingBallCorner = True
        except Exception:
            pass
        return fillets.add(inp)

    def _f_chamfer(self, f):
        body = self._body(f.get("target"))
        edges = self._edges(f["edges"], body)
        chamfers = self.comp.features.chamferFeatures
        try:
            inp = chamfers.createInput2()
            inp.chamferEdgeSets.addEqualDistanceChamferEdgeSet(edges, _vi(f["distance"]), True)
        except AttributeError:
            inp = chamfers.createInput(edges, True)
            inp.setToEqualDistance(_vi(f["distance"]))
        return chamfers.add(inp)

    _DIRS = {
        "top": (0, 0, 1), "bottom": (0, 0, -1),
        "front": (0, -1, 0), "back": (0, 1, 0),
        "left": (-1, 0, 0), "right": (1, 0, 0),
    }

    def _extreme_face(self, body, direction):
        d = self._DIRS[direction]
        best, best_val = None, None
        for i in range(body.faces.count):
            face = body.faces.item(i)
            if face.geometry.surfaceType != adsk.core.SurfaceTypes.PlaneSurfaceType:
                continue
            ok, normal = face.evaluator.getNormalAtPoint(face.pointOnFace)
            if not ok or normal.x * d[0] + normal.y * d[1] + normal.z * d[2] < 0.999:
                continue
            c = face.centroid
            val = c.x * d[0] + c.y * d[1] + c.z * d[2]
            if best is None or val > best_val + 1e-6 or (abs(val - best_val) < 1e-6 and face.area > best.area):
                best, best_val = face, val
        if best is None:
            raise RuntimeError("No flat {} face found to open.".format(direction))
        return best

    def _f_shell(self, f):
        body = self._body(f.get("target"))
        coll = adsk.core.ObjectCollection.create()
        for direction in f.get("open_faces") or []:
            coll.add(self._extreme_face(body, direction))
        if coll.count == 0:
            coll.add(body)
        shells = self.comp.features.shellFeatures
        inp = shells.createInput(coll, False)
        inp.insideThickness = _vi(f["thickness"])
        return shells.add(inp)

    def _entities(self, ids):
        coll = adsk.core.ObjectCollection.create()
        for fid in ids:
            feat = self.features.get(fid)
            if feat is None:
                raise RuntimeError("Unknown feature '{}' in pattern/mirror.".format(fid))
            coll.add(feat)
        return coll

    def _f_rectangular_pattern(self, f):
        pats = self.comp.features.rectangularPatternFeatures
        inp = pats.createInput(self._entities(f["features"]), self.comp.xConstructionAxis,
                               _vi(f["x_count"]), _vi(f["x_spacing"]),
                               adsk.fusion.PatternDistanceType.SpacingPatternDistanceType)
        if str(f.get("y_count", "1")).strip() not in ("1", "1.0", ""):
            inp.setDirectionTwo(self.comp.yConstructionAxis, _vi(f["y_count"]), _vi(f["y_spacing"]))
        return pats.add(inp)

    def _f_circular_pattern(self, f):
        pats = self.comp.features.circularPatternFeatures
        inp = pats.createInput(self._entities(f["features"]), self.comp.zConstructionAxis)
        inp.quantity = _vi(f["count"])
        inp.totalAngle = _vi(f.get("angle") or "360 deg")
        inp.isSymmetric = False
        return pats.add(inp)

    def _f_mirror(self, f):
        plane = {"XY": self.comp.xYConstructionPlane, "XZ": self.comp.xZConstructionPlane,
                 "YZ": self.comp.yZConstructionPlane}[f["plane"]]
        mirrors = self.comp.features.mirrorFeatures
        inp = mirrors.createInput(self._entities(f["features"]), plane)
        return mirrors.add(inp)
