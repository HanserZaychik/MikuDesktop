"""Register the painted tapping finger to the original 411 × 513 sleeve tile."""
from pathlib import Path

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "idle-painted" / "tap_rhythm"


def main():
    original = Image.open(ROOT / "assets/sleep-sleeves.png").convert("RGBA").crop((0,1071,411,1584))
    study = Image.open(ROOT / "art-source/idle-rhythm/fingertip-study.png").convert("RGBA")
    # Register both ends of the cuff seam. Only the fingertip and the lining
    # previously concealed by the open palm come from this second drawing.
    aligned = study.transform(original.size, Image.Transform.AFFINE,
                              (2.63, .07, 12., -.16, 2.22, 108.), Image.Resampling.BICUBIC)
    yy, xx = np.indices((513,411))
    select = np.clip((181.-xx)/14,0,1)*np.clip((yy-108.)/18,0,1)*np.clip((268.-yy)/18,0,1)
    matte = Image.fromarray(np.uint8(select*255+.5))
    Image.composite(aligned,original,matte).save(OUT / "contact-sleeve.png")
    matte.save(OUT / "contact-region.png")


if __name__ == "__main__":
    main()
