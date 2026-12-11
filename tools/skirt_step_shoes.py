"""Draw registered, painted shoe turns with the ball of each foot held in place."""
from functools import lru_cache
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage

YAW_STEPS = 33
HEEL_STEPS = 9
TILE_W, TILE_H = 176, 188
BALL_X, BALL_Y = 100, 172
BALLS = ((230., 484.), (282., 484.))


@lru_cache(maxsize=2)
def _sheet(directory, side):
    image = QImage(str(directory/"idle-painted"/"skirt_turn"/"footwork"/(side+".png")))
    if image.size().toTuple() != (TILE_W*YAW_STEPS, TILE_H*HEEL_STEPS):
        raise ValueError(f"Invalid registered pivot shoe: {side}")
    return image


def draw_shoe(p, rig, left, yaw, heel, dx=0., dy=0.):
    """Yaw goes from front to screen-right; heel lifts the heel above the toe."""
    side = "left" if left else "right"
    column = round(max(0.,min(1.,yaw))*(YAW_STEPS-1))
    row = round(max(0.,min(1.,heel))*(HEEL_STEPS-1))
    if row == column == 0:
        part = side+"_foot"
        p.drawImage(rig.box(part).translated(dx,dy),rig.parts[part])
        return
    x,y = BALLS[not left]
    target = QRectF(x+dx-BALL_X/2, y+dy-BALL_Y/2, TILE_W/2,TILE_H/2)
    src = QRectF(column*TILE_W,row*TILE_H,TILE_W,TILE_H)
    p.drawImage(target,_sheet(rig.directory,side),src)
