"""Screenshot one state of the native UI, next to the current app's picture if you name one.

    python scripts/gpui_shot.py out.png 'click id:"nav-routes"' --ref 05_current_connections
    python scripts/gpui_shot.py out.png --size 900x600 'key ctrl-='

Builds first (seconds when little changed). Pictures go to scratch/ui_verify/. Steps are driver
commands: click/hover/find id:"..", key ctrl-a, type "..", resize 900 600, frame 2.
"""

import argparse

from PIL import Image

from verify_gpui_ui import OUT_DIR, REPO_ROOT, GpuiDriverSession, build_driver_binary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name")
    parser.add_argument("steps", nargs="*")
    parser.add_argument("--ref", help="picture in scratch/tauri_reference to place above the result")
    parser.add_argument("--size", default="1280x820")
    parser.add_argument("--fresh-profile", action="store_true")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    session = GpuiDriverSession(build_driver_binary(args.no_build), fresh_profile=args.fresh_profile, size=args.size)
    try:
        session.send("frame 2")
        for step in args.steps:
            print(step, session.send(step))
        path = session.screenshot(args.name)
    finally:
        session.close()
    if args.ref:
        ref = Image.open(REPO_ROOT / "scratch" / "tauri_reference" / f"{args.ref}.png").convert("RGB")
        shot = Image.open(path).convert("RGB")
        both = Image.new("RGB", (max(ref.width, shot.width), ref.height + shot.height + 6), "red")
        both.paste(ref, (0, 0))
        both.paste(shot, (0, ref.height + 6))
        both.save(path)
    print(path)


if __name__ == "__main__":
    main()
