"""Tint the watercolor inside a skirt fold with pigment from its outer dress."""
from functools import lru_cache

from PySide6.QtGui import QImage


# Sampled midtones from the embroidered lower panels of the six wardrobe paintings.
_SILK = {
    "new_year": (234, 102, 90),
    "lantern_festival": (234, 186, 150),
    "dragon_boat": (162, 186, 174),
    "mid_autumn": (162, 150, 198),
    "halloween": (102, 66, 90),
    "christmas": (78, 102, 78),
}


@lru_cache(maxsize=6)
def _fold_wash(silk):
    strengths = []
    for light in range(256):
        # Leave the pale rolled edge as drawn. Increase pigment gradually in
        # the crease, retaining the contrast of the watercolor pencil lines.
        depth = max(0., min(1., (245 - light) / 72.))
        strengths.append(.49 * depth * depth * (3 - 2 * depth))
    return tuple(bytes(round(original * (1 - weight * (1 - pigment / 255.)))
                       for weight in strengths for original in range(256))
                 for pigment in silk)


def tint_lining(image, festival_key):
    """Return a dyed lining, preserving its silhouette and paper highlights."""
    silk = _SILK.get(festival_key)
    if silk is None or image.isNull():
        return image
    out = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = out.bits()
    red, green, blue = _fold_wash(silk)
    for i in range(0, len(pixels), 4):
        if not pixels[i+3]:
            continue
        r, g, b = pixels[i], pixels[i+1], pixels[i+2]
        # One 256-entry row for the luminance of this point on the fabric.
        row = (54*r + 183*g + 19*b + 128) & 0xff00
        if row < 245*256:
            pixels[i] = red[row+r]
            pixels[i+1] = green[row+g]
            pixels[i+2] = blue[row+b]
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
