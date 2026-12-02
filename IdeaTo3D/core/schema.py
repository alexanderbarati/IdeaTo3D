"""JSON schema for the "feature plan" that Claude returns.

A feature plan is a small, declarative description of a parametric part:
named user parameters plus an ordered list of modeling features (extrude,
revolve, fillet, chamfer, shell, patterns, mirror). The Fusion builder turns
each feature into a real, editable timeline feature, and every dimension is an
expression that can reference the user parameters.

This module has no Fusion dependency so it can be unit-tested anywhere.
"""

EXPR = {
    "type": "string",
    "description": "Fusion expression with units or parameter names, e.g. '40 mm', 'wall * 2', 'base_h - 1 mm', '30 deg', '6'.",
}

ID = {
    "type": "string",
    "description": "Unique snake_case id of a feature, e.g. 'base', 'pocket', 'screw_hole'.",
}

PLANES = ["XY", "XZ", "YZ"]
OPERATIONS = ["new_body", "join", "cut", "intersect"]
FACE_DIRECTIONS = ["top", "bottom", "front", "back", "left", "right"]
EDGE_MODES = [
    "all",
    "top",
    "bottom",
    "vertical",
    "feature_end",
    "feature_start",
    "feature_side",
    "feature_all",
]

SKETCH = {
    "type": "object",
    "description": "Sketch placement. Coordinates of shapes are model coordinates on that plane: XY -> (X, Y), XZ -> (X, Z), YZ -> (Y, Z). The offset moves the plane along its normal (+Z for XY, +Y for XZ, +X for YZ).",
    "properties": {
        "plane": {"type": "string", "enum": PLANES},
        "offset": EXPR,
    },
    "required": ["plane", "offset"],
    "additionalProperties": False,
}

POINT = {
    "type": "object",
    "properties": {"x": EXPR, "y": EXPR},
    "required": ["x", "y"],
    "additionalProperties": False,
}

SHAPE_RECT = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["rectangle"]},
        "cx": EXPR,
        "cy": EXPR,
        "width": EXPR,
        "height": EXPR,
    },
    "required": ["kind", "cx", "cy", "width", "height"],
    "additionalProperties": False,
}

SHAPE_CIRCLE = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["circle"]},
        "cx": EXPR,
        "cy": EXPR,
        "diameter": EXPR,
    },
    "required": ["kind", "cx", "cy", "diameter"],
    "additionalProperties": False,
}

SHAPE_POLYGON = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["polygon"]},
        "points": {"type": "array", "items": POINT},
    },
    "required": ["kind", "points"],
    "additionalProperties": False,
}

SHAPE = {"anyOf": [SHAPE_RECT, SHAPE_CIRCLE, SHAPE_POLYGON]}

EDGE_SELECTOR = {
    "type": "object",
    "description": "Which edges of the target body to use. 'top'/'bottom' = edges lying at the body's highest/lowest Z. 'vertical' = straight edges parallel to Z. 'feature_*' = edges of the end/start/side faces created by the feature named in 'feature'.",
    "properties": {
        "mode": {"type": "string", "enum": EDGE_MODES},
        "feature": {"type": "string", "description": "Feature id for feature_* modes, otherwise empty string."},
    },
    "required": ["mode", "feature"],
    "additionalProperties": False,
}

COMMON = {
    "id": ID,
    "name": {"type": "string", "description": "Human readable timeline name, e.g. 'Base plate'."},
    "purpose": {"type": "string", "description": "One short sentence: why this feature exists (design intent)."},
}


def _feature(type_name, props, required):
    properties = dict(COMMON)
    properties["type"] = {"type": "string", "enum": [type_name]}
    properties.update(props)
    return {
        "type": "object",
        "properties": properties,
        "required": ["id", "type", "name", "purpose"] + required,
        "additionalProperties": False,
    }


TARGET = {"type": "string", "description": "Id of the feature that created the body to modify; empty string = the main (first) body."}

F_EXTRUDE = _feature(
    "extrude",
    {
        "sketch": SKETCH,
        "shapes": {"type": "array", "items": SHAPE},
        "profile": {"type": "string", "enum": ["all", "largest", "smallest"]},
        "distance": EXPR,
        "direction": {"type": "string", "enum": ["positive", "negative", "symmetric"]},
        "operation": {"type": "string", "enum": OPERATIONS},
        "target": TARGET,
    },
    ["sketch", "shapes", "profile", "distance", "direction", "operation", "target"],
)

F_REVOLVE = _feature(
    "revolve",
    {
        "profile_points": {
            "type": "array",
            "description": "Closed profile in the XZ plane as (x = radius from Z axis, y = Z height). All x >= 0.",
            "items": POINT,
        },
        "angle": EXPR,
        "operation": {"type": "string", "enum": OPERATIONS},
        "target": TARGET,
    },
    ["profile_points", "angle", "operation", "target"],
)

F_FILLET = _feature(
    "fillet",
    {"radius": EXPR, "edges": EDGE_SELECTOR, "target": TARGET},
    ["radius", "edges", "target"],
)

F_CHAMFER = _feature(
    "chamfer",
    {"distance": EXPR, "edges": EDGE_SELECTOR, "target": TARGET},
    ["distance", "edges", "target"],
)

F_SHELL = _feature(
    "shell",
    {
        "thickness": EXPR,
        "open_faces": {"type": "array", "items": {"type": "string", "enum": FACE_DIRECTIONS}},
        "target": TARGET,
    },
    ["thickness", "open_faces", "target"],
)

F_RECT_PATTERN = _feature(
    "rectangular_pattern",
    {
        "features": {"type": "array", "items": ID},
        "x_count": EXPR,
        "x_spacing": EXPR,
        "y_count": EXPR,
        "y_spacing": EXPR,
    },
    ["features", "x_count", "x_spacing", "y_count", "y_spacing"],
)

F_CIRC_PATTERN = _feature(
    "circular_pattern",
    {
        "features": {"type": "array", "items": ID},
        "count": EXPR,
        "angle": EXPR,
    },
    ["features", "count", "angle"],
)

F_MIRROR = _feature(
    "mirror",
    {
        "features": {"type": "array", "items": ID},
        "plane": {"type": "string", "enum": PLANES},
    },
    ["features", "plane"],
)

FEATURE_TYPES = [
    "extrude",
    "revolve",
    "fillet",
    "chamfer",
    "shell",
    "rectangular_pattern",
    "circular_pattern",
    "mirror",
]

PARAMETER = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "snake_case identifier, letters/digits/underscore, starts with a letter."},
        "expression": EXPR,
        "unit": {"type": "string", "enum": ["mm", "deg", ""]},
        "comment": {"type": "string"},
    },
    "required": ["name", "expression", "unit", "comment"],
    "additionalProperties": False,
}

CHECK = {
    "type": "object",
    "properties": {
        "rule": {"type": "string"},
        "status": {"type": "string", "enum": ["pass", "warn", "fail"]},
        "detail": {"type": "string"},
    },
    "required": ["rule", "status", "detail"],
    "additionalProperties": False,
}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Short PascalCase or Title Case part name."},
        "summary": {"type": "string"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "parameters": {"type": "array", "items": PARAMETER},
        "features": {
            "type": "array",
            "items": {
                "anyOf": [
                    F_EXTRUDE,
                    F_REVOLVE,
                    F_FILLET,
                    F_CHAMFER,
                    F_SHELL,
                    F_RECT_PATTERN,
                    F_CIRC_PATTERN,
                    F_MIRROR,
                ]
            },
        },
        "print_orientation": {"type": "string", "description": "How the part sits on the bed and why."},
        "print_settings": {
            "type": "object",
            "properties": {
                "layer_height_mm": {"type": "number"},
                "infill_percent": {"type": "number"},
                "walls": {"type": "integer"},
                "supports": {"type": "string", "enum": ["none", "build_plate_only", "everywhere"]},
                "notes": {"type": "string"},
            },
            "required": ["layer_height_mm", "infill_percent", "walls", "supports", "notes"],
            "additionalProperties": False,
        },
        "self_review": {
            "type": "array",
            "description": "Design-for-printing checks you did on your own plan.",
            "items": CHECK,
        },
    },
    "required": [
        "name",
        "summary",
        "assumptions",
        "parameters",
        "features",
        "print_orientation",
        "print_settings",
        "self_review",
    ],
    "additionalProperties": False,
}
