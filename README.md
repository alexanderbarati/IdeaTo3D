# Idea to 3D

An Autodesk Fusion add-in that turns an idea into a **parametric, print-ready part**.
Describe a product, drop in a photo or sketch, or point at a model you already have. Claude designs the part as a feature plan, and the add-in builds it as a normal Fusion timeline with named sketches, dimensions and user parameters. You can edit every feature afterwards. Then it checks the result against 3D-printing rules and exports STL, 3MF or STEP.

<p align="center">
  <img src="docs/design.png" width="24%" alt="Design tab">
  <img src="docs/part.png" width="24%" alt="Part tab with editable parameters">
  <img src="docs/print.png" width="24%" alt="Printability report">
  <img src="docs/settings.png" width="24%" alt="Settings">
</p>

## What it does

| | |
|---|---|
| **Inputs** | Text description, up to 4 photos or sketches (drag, browse or paste), and a reference model: the current selection in Fusion, or an imported STEP, IGES, F3D, STL, OBJ or 3MF file. Reference models are sent as a viewport capture plus measured sizes and hole diameters. |
| **Parametric output** | Every important dimension becomes a Fusion **user parameter** (`base_w`, `wall`, `clearance`, …). Extrudes, revolves, fillets, chamfers, shells, rectangular and circular patterns, and mirrors are real timeline features driven by those parameters. Sketches get driving dimensions, and everything is named and grouped in the timeline. |
| **Design rules** | The prompt has Claude apply product-design rules: uniform walls, ribs at 50–70 % of the wall, internal radii, fillets where hands touch, standard fasteners and fit clearances for mating parts. |
| **Print rules** | Minimum wall (about 3 perimeters) and minimum feature size from the nozzle, holes ≥ 2 mm, overhangs ≤ 45°, short bridges, a flat base at Z = 0, bottom chamfers instead of fillets, teardrop tops for horizontal holes, a fit in the build volume, and an orientation chosen for strength. |
| **Printability report** | A score from 0 to 100. It combines checks on the plan (structure, parameter math, wall thickness, hole sizes, fillets on the bed, build volume) with checks on the real geometry (overhang area, bed contact, size, best of 6 orientations, mass). |
| **Iterate** | Edit parameters directly in the palette, or ask for a change in plain words. **Fix issues with AI** sends the failed checks back to Claude, and you can turn on automatic fixing. |
| **Export** | STL (binary, high refinement), 3MF and STEP. |

## Install

1. **Get the code.** Clone or download [this repository](https://github.com/alexanderbarati/IdeaTo3D) (**Code → Download ZIP**). The add-in is the `IdeaTo3D/` folder inside it.
2. **Add it to Fusion.** Open **Utilities → Add-Ins → Scripts and Add-Ins** (Shift+S), go to the **Add-Ins** tab, click **+**, and choose the `IdeaTo3D` folder. Alternatively, copy the folder to:
   - Windows: `%APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\`
   - macOS: `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/`
3. **Run it.** Select **IdeaTo3D** and click **Run**. Tick **Run on Startup** if you want it every time. An **Idea to 3D** button appears under **Utilities → Add-Ins** and in the **Create** menu of the Design workspace.
4. **Install the Anthropic SDK** for Fusion's built-in Python. In the panel, open **Settings** (gear icon) and click **Install dependencies**. The add-in downloads the right wheels for your Python version and platform straight from PyPI and unpacks them into `IdeaTo3D/lib`. It does this inside Fusion, without pip or a separate Python process. A progress bar shows each package, and **Show details** lists what was installed. It takes a few seconds. pip is only used as a fallback, with timeouts.
5. **Add your API key.** Create a key at [console.anthropic.com](https://console.anthropic.com/), paste it into **Settings → API key**, and click **Save**. It is stored in `~/.idea_to_3d/settings.json`, readable only by your user. You can also set the `ANTHROPIC_API_KEY` environment variable before starting Fusion.

<details>
<summary>Manual dependency install (if the button fails)</summary>

Find Fusion's Python. In Fusion, open **File → View → Show Text Commands**, switch the input to **Py**, and run:

```python
import sys; print(sys.executable, sys.version)
```

Then, in a terminal, use any Python 3 with pip to download wheels that match Fusion's Python version and your platform into the add-in's `lib` folder. In this example Fusion runs Python 3.12 on an Apple Silicon Mac; use `macosx_10_12_x86_64` on an Intel Mac and `win_amd64` on Windows:

```bash
python3 -m pip install --target "<path to>/IdeaTo3D/lib" --only-binary=:all: \
  --python-version 3.12 --platform macosx_11_0_arm64 --platform any anthropic
```

Restart the add-in afterwards.
</details>

## Use it with your Claude subscription (no API key)

By default the add-in runs in **Claude app** mode. A small MCP server inside the add-in lets **Claude Desktop** or **Claude Code** design parts in Fusion on your normal Claude plan, so you don't need an API key or pay per request. The server listens on `127.0.0.1` only and requires a token from `~/.idea_to_3d/mcp.json`.

**Connect Claude Desktop (macOS or Windows)**
1. In Fusion, open the Idea to 3D panel and go to **Settings → Connect the Claude app**.
2. Click **Install in Claude Desktop**. Claude Desktop opens the extension (`IdeaTo3D-Fusion.mcpb`); click **Install**. If it doesn't open, double-click `~/.idea_to_3d/IdeaTo3D-Fusion.mcpb`.
3. In a Claude Desktop chat, open the tools menu and check that **Idea to 3D for Autodesk Fusion** is enabled.

Fusion must be open with the add-in running whenever you ask Claude to design something. When the panel shows **Connected**, you're set.

**Connect Claude Code.** Copy the command from the same Settings card and run it once in a terminal. It looks like this:

```bash
claude mcp add --transport http --scope user fusion http://127.0.0.1:7811/mcp --header "Authorization: Bearer <token>"
```

**Manual Claude Desktop setup.** This needs Python 3. Paste the snippet from **Settings → Manual setup** into **Claude Desktop → Settings → Developer → Edit Config** and restart Claude Desktop. The snippet runs `IdeaTo3D/mcp/bridge.py`.

**Designing.** Write your idea in the **Design** tab (photos optional) and click **Send to Claude**. Once per chat, tell Claude *"listen to Fusion"* (or pick the **Listen to Fusion** prompt from the MCP menu). Claude then keeps picking up what you send from the panel with `wait_for_request`: new designs, **Send change to Claude** from the Part tab and **Send fixes to Claude** from the Print tab. It builds the part, reads the print report, fixes failed checks by itself and marks the request done in the panel. You can also just ask Claude directly: *"Design a wall hook for headphones in Fusion"*. The Copy buttons are still there as a fallback and now copy through the add-in, which works on macOS.

**Per-part print checks.** Every solid body is checked as its own part (build volume, overhangs, bed contact, orientation, mass), and the Print tab shows one card per part. Bodies named `REF …` (or containing "reference") are treated as reference geometry and skipped. Choose **This part**, **All bodies** (everything visible in the design) or **Selection** to check other models too.

**Concept first, then Fusion (multi-part products).** Paste [docs/claude-project-instructions.md](docs/claude-project-instructions.md) into a Claude project's instructions. Claude then designs with you in chat first (three concepts as realistic 3D renders in an artifact, your feedback, a versioned design spec) and touches Fusion only after you say "go to Fusion". In Fusion it saves every printed part as its own design document with `create_part_document` (folder `IdeaTo3D/<project>` in your active Fusion project, STL copies in `~/Documents/IdeaTo3D/<project>`), fixes failed print checks, then `create_assembly` opens a new assembly, inserts the parts and purchased STEP parts at their positions, grounds the first and rigidly joins the rest. `get_design_rules` works even while Fusion is closed.

| Tool | What Claude can do |
|---|---|
| `get_design_rules` | Read the feature-plan format, design and printing rules, and your printer profile |
| `build_part` | Build a parametric feature plan as an editable Fusion timeline and get the printability report |
| `set_parameters` | Change user parameters (Fusion recomputes) |
| `get_current_part` / `check_printability` | Read the current plan, parameters and checks |
| `capture_view` | See the model (iso, front, top, right) |
| `get_reference_from_selection` | Use the body you selected in Fusion as a reference |
| `export_part` | Save STL, 3MF or STEP to `~/Documents/IdeaTo3D` |

To use the API instead, switch **Settings → AI engine** to **Anthropic API**. The **Install the Anthropic SDK** and **API key** steps above are only needed for API mode.

## Use

1. **Design tab.** Describe the part. Optionally add photos, or a reference model with **Use selection** or **Import file…**. Check the printer and material line, then click **Generate part** (or press Ctrl/⌘+Enter). The progress card shows Claude's reasoning summary while it designs.
2. **Part tab.** You get the part name, size, volume and estimated mass, the **parameters** (type a new expression such as `95 mm` or `base_w / 2` and press Enter to update the model live), and the **timeline** with each feature's design intent. Use **Change it** to describe a change; Claude keeps parameter names stable so your edits survive.
3. **Print tab.** This shows the printability score, each check, suggested slicer settings and orientation, Claude's self-review, **Fix issues with AI**, and the STL, 3MF and STEP export buttons.
4. **Settings.** Choose the model (Opus 5.5 by default; Sonnet 5.5 is faster and cheaper), the effort level, FDM or resin, printer, material, nozzle, layer height and maximum overhang, whether to replace the previous part, and whether to fix failed checks automatically.

Everything Claude builds lands in its own component, so it never touches your other geometry. The palette also opens in a normal browser in **demo mode** (open `IdeaTo3D/palette/index.html`), which is handy for UI work.

## Updating

Open **Settings → Updates**. The panel checks [github.com/alexanderbarati/IdeaTo3D](https://github.com/alexanderbarati/IdeaTo3D) when it opens (at most twice a day), and an **Update** badge appears in the header when a newer version exists.

- **Update now** downloads the branch from GitHub, backs up the current version to `~/.idea_to_3d/backups/`, installs the new files and keeps your installed dependencies (`lib/`). If `requirements.txt` changed, the dependencies are reinstalled automatically. A progress bar shows each step.
- **Install an update from a zip file…** does the same from a zip you downloaded (for example **Code → Download ZIP** on GitHub).
- **Restart Fusion** (or stop and run the add-in) afterwards to load the new version.
- **Update source** lets you change the repository and branch. If the repository is private, add a fine-grained GitHub token with read access to *Contents*; it is stored in `~/.idea_to_3d/settings.json`.

A new version is published by raising `version` in `IdeaTo3D/IdeaTo3D.manifest` and pushing to `main`.

## How it works

```
 palette (HTML/JS) ──fusionSendData──▶ IdeaTo3D.py ──thread──▶ core/ai_client.py ──▶ Claude API
        ▲                                   │                 (structured output = feature plan JSON)
        └──────sendInfoToHTML◀──────────────┤◀──custom event───────────┘
                                            ├─ fusion/builder.py   plan → parameters, sketches, features
                                            ├─ fusion/analysis.py  mesh → overhangs, bed contact, size
                                            ├─ core/dfm.py         static + geometric print checks
                                            ├─ fusion/exporter.py  STL / 3MF / STEP
                                            └─ core/installer.py, core/updater.py  deps + self-update
```

- **The feature plan** (`core/schema.py`) is a JSON schema enforced through Claude's structured outputs. Each request uses adaptive thinking at the chosen effort, and server-side refusal fallbacks are enabled.
- **The Claude call** runs on a worker thread, so Fusion stays responsive. Results come back to the main thread through a Fusion custom event, because Fusion's API may only be used from the main thread.
- **Expressions everywhere.** Feature distances, radii and counts use `ValueInput.createByString(expr)`, and sketch dimensions have their `parameter.expression` set, so the timeline stays linked to the user parameters.
- `core/` has no Fusion dependency and is unit-tested. `fusion/` needs `adsk`.

### Feature plan vocabulary

| Type | What it builds |
|---|---|
| `extrude` | Sketch on XY, XZ or YZ (with an offset) using rectangles, circles and polygons, then extrude positive, negative or symmetric as a new body, join, cut or intersect |
| `revolve` | Closed profile in XZ revolved around Z (round parts, knobs, pots) |
| `fillet` / `chamfer` | Edges chosen by `top`, `bottom`, `vertical`, `all`, or the end, start, side or all faces of a named feature |
| `shell` | Hollow a body, leaving chosen faces open (`top`, `bottom`, `front`, …) |
| `rectangular_pattern` / `circular_pattern` / `mirror` | Repeat earlier features |

## Development

```bash
pip install -r requirements-dev.txt
pytest -q                                                   # core logic tests, no Fusion needed
python tools/plan_cli.py --check tests/fixtures/phone_stand.json
ANTHROPIC_API_KEY=sk-ant-... python tools/plan_cli.py "a hex bit tray for 24 bits" --out plan.json
```

`tools/plan_cli.py` generates and checks plans without Fusion. Use it to iterate on the prompt (`core/prompts.py`) quickly.

## Status and limitations

This is an MVP.

- The core logic (schema, expressions, printability checks, Claude request) is covered by tests. The Fusion-side code is written against the Fusion Python API but has not yet been run inside Fusion, so expect some fixes on the first real runs. Please open an issue with the add-in log (**Text Commands** window) if a feature fails.
- Shapes are rectangles, circles and polygons. Polygon vertices are placed from their expressions but are not dimension-driven, so changing a parameter they use needs a regeneration (rectangles and circles stay fully linked).
- Fillets and chamfers select edges by position or by feature, so a very complex part may need a manual touch-up.
- Thin-wall detection on the final geometry (as opposed to on the plan) isn't implemented yet.
- Reference meshes are used as visual and dimensional guidance only. The tool does not reverse-engineer them into features.

## License

MIT
