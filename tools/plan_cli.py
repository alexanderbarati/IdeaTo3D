"""Generate and check a feature plan from the command line (no Fusion needed).

    pip install anthropic
    export ANTHROPIC_API_KEY=sk-ant-...
    python tools/plan_cli.py "a hex bit tray for 24 bits" --image photo.jpg --out plan.json

Prints the plan's static printability checks. Use --check plan.json to only
check an existing plan file.
"""

import argparse
import base64
import json
import mimetypes
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "IdeaTo3D"))

from core import ai_client, dfm  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("request", nargs="?", default="", help="What to design")
    ap.add_argument("--image", action="append", default=[], help="Photo or sketch (repeatable)")
    ap.add_argument("--material", default="PLA")
    ap.add_argument("--printer", default="bambu_x1", choices=sorted(dfm.PRINTERS))
    ap.add_argument("--model", default=ai_client.DEFAULT_MODEL)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--out", help="Write the plan JSON here")
    ap.add_argument("--check", help="Only check an existing plan JSON file")
    args = ap.parse_args()

    profile = dfm.normalize_profile({"material": args.material, "printer": args.printer})
    if args.check:
        with open(args.check, encoding="utf-8") as fh:
            plan = json.load(fh)
    else:
        images = []
        for path in args.image:
            mt = mimetypes.guess_type(path)[0] or "image/jpeg"
            with open(path, "rb") as fh:
                images.append({"media_type": mt, "data": base64.standard_b64encode(fh.read()).decode()})

        def progress(stage, detail):
            print("\r[{}] {}".format(stage, detail.replace("\n", " ")[:90]).ljust(110), end="", file=sys.stderr)

        plan, info = ai_client.generate_plan(os.environ.get("ANTHROPIC_API_KEY", ""), args.request, profile,
                                             images=images, model=args.model, effort=args.effort, on_progress=progress)
        print("\n{} · {} in / {} out tokens".format(info["model"], info["input_tokens"], info["output_tokens"]), file=sys.stderr)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(plan, fh, indent=2)
        else:
            print(json.dumps(plan, indent=2))

    print("\n{} — {} parameters, {} features".format(plan.get("name"), len(plan.get("parameters", [])), len(plan.get("features", []))), file=sys.stderr)
    icon = {"pass": "✓", "warn": "!", "fail": "✗"}
    for c in dfm.check_plan(plan, profile):
        print("  {} {}: {}".format(icon[c["status"]], c["rule"], c["detail"]), file=sys.stderr)


if __name__ == "__main__":
    main()
