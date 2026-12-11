"""Build the four articulated daytime performances from their registered artwork."""
import argparse
import os
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from idle_choreography import SCENES
from tools import build_petal_catch, build_pinwheel_cels, build_rhythm_cels, build_skirt_turn


def main():
    assets = ROOT/"assets"
    idle = assets/"idle-painted"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory",type=Path,default=idle)
    parser.add_argument("--neutral",type=Path,default=idle/"originals/neutral.png")
    parser.add_argument("actions",nargs="*",metavar="ACTION",help=", ".join(SCENES))
    # Older local build commands may still supply optical-flow parameters.
    parser.add_argument("--jobs",type=int,help=argparse.SUPPRESS)
    parser.add_argument("--raft-cache",type=Path,help=argparse.SUPPRESS)
    args = parser.parse_args()
    for name in args.actions:
        if name not in SCENES:
            parser.error(f"Unknown daytime action {name}")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    app = QApplication.instance() or QApplication([])
    for name in args.actions or SCENES:
        output = args.directory/name
        output.mkdir(parents=True,exist_ok=True)
        if name == "skirt_turn":
            build_skirt_turn.bake(args.neutral,args.directory)
        elif name == "catch_petal":
            build_petal_catch.build(output,False)
        elif name == "tap_rhythm":
            build_rhythm_cels.build(output)
        else:
            build_pinwheel_cels.build(assets,None,None,output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
