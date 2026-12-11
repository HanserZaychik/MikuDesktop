"""Bake the reversible skirt-step exposures. Run with the app's PySide6 Python."""
import argparse
import json
from pathlib import Path
import sys
from zipfile import ZIP_STORED, ZipFile

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from idle_choreography import Scene
from idle_exposures import STEPS, pairs_for
from rig import PuppetRenderer
from skirt_turn_art import KEYS, landmarks, render_cel


def encoded(image):
    data = QByteArray()
    stream = QBuffer(data)
    stream.open(QIODevice.WriteOnly)
    if not image.save(stream, "WEBP", 94):
        raise ValueError("Qt WebP writer could not encode skirt turn")
    stream.close()
    return bytes(data)


def bake(neutral, directory):
    app = QApplication.instance() or QApplication([])
    path = directory/"skirt_turn"
    rig = PuppetRenderer(ROOT/"assets")
    points = [landmarks(rig, index) for index in range(len(KEYS))]
    poses = [QImage(str(neutral))]
    if poses[0].size().toTuple() != (512, 512):
        raise ValueError("Unregistered neutral drawing")
    stage = path/"drawings.building"
    with ZipFile(stage, "w", ZIP_STORED) as book:
        for index in range(1, len(KEYS)):
            poses.append(render_cel(rig, index, index, 0.))
        for index, image in enumerate(poses):
            book.writestr(f"key-{index}.webp", encoded(image))
        for a, b in pairs_for(Scene.SKIRT):
            for step in range(1, STEPS):
                book.writestr(f"{a}-{b}/{step:02}.webp", encoded(render_cel(rig, a, b, step/STEPS)))
    # Windows can lock a playing book. Keep the active artwork and its
    # registrations together if the desktop pet holds the old ZIP open.
    stage.replace(path/"drawings.zip")
    for index, image in enumerate(poses[1:]):
        if not image.save(str(path/f"{index:02}.png")):
            raise ValueError("Could not write skirt key drawing")
    (path/"anchors.json").write_text(json.dumps(
        {f"{index:02}":marks for index, marks in enumerate(points[1:])}, indent=2), "utf-8")
    (path/"registration.json").write_text(json.dumps(
        {"points":[{"eye":marks["eye"]} for marks in points]}), "utf-8")
    print(f"Skirt step: {len(poses)} key drawings, {len(pairs_for(Scene.SKIRT))*(STEPS-1)} breakdowns")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT/"assets"/"idle-painted")
    parser.add_argument("--neutral", type=Path)
    args = parser.parse_args()
    bake(args.neutral or args.directory/"originals"/"neutral.png", args.directory)
