"""Build the Claude Desktop extension (.mcpb) that connects Claude to the add-in.

The extension is a zip with a manifest and the zero-dependency Node bridge
(mcp/bridge.js). Claude Desktop runs Node extensions with its own built-in
Node, so the user needs nothing else installed.
"""

import json
import os
import zipfile

from .mcp_server import tool_definitions

ADDIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE_JS = os.path.join(ADDIN_DIR, "mcp", "bridge.js")
BRIDGE_PY = os.path.join(ADDIN_DIR, "mcp", "bridge.py")
ICON = os.path.join(ADDIN_DIR, "resources", "IdeaTo3D", "64x64.png")


def manifest(version):
    return {
        "manifest_version": "0.2",
        "name": "idea-to-3d-fusion",
        "display_name": "Idea to 3D for Autodesk Fusion",
        "version": version,
        "description": "Design parametric, print-ready parts in Autodesk Fusion from Claude.",
        "long_description": "Connects Claude to the Idea to 3D add-in running in Autodesk Fusion. Claude can build "
                            "parametric parts as editable timeline features, change parameters, run 3D-printing "
                            "checks, look at the model and export STL/3MF/STEP. Fusion must be open with the "
                            "add-in running.",
        "author": {"name": "alexanderbarati"},
        "repository": {"type": "git", "url": "https://github.com/alexanderbarati/IdeaTo3D"},
        "license": "MIT",
        "icon": "icon.png",
        "server": {
            "type": "node",
            "entry_point": "server/index.js",
            "mcp_config": {"command": "node", "args": ["${__dirname}/server/index.js"]},
        },
        "tools": [{"name": t["name"], "description": t["description"]} for t in tool_definitions()],
        "compatibility": {"platforms": ["darwin", "win32"], "runtimes": {"node": ">=18.0.0"}},
    }


def build_mcpb(dest_path, version):
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest(version), indent=2))
        zf.write(BRIDGE_JS, "server/index.js")
        if os.path.isfile(ICON):
            zf.write(ICON, "icon.png")
    return dest_path
