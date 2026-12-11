"""Expose the six painted shoe views per foot on a fixed point under the ball."""
from dataclasses import dataclass
from pathlib import Path
import sys

import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
# Build dependencies are Pillow and SciPy. The live Qt painter reads only the
# finished atlas; both use the same tile layout.
W,H = 176,188
NW,NH = 33,9
BALL_X,BALL_Y = 100,172
GROUND = BALL_Y+8.
Y,X = np.indices((H,W),dtype=np.float32)

# Positions in the original 512-square drawing cells. The ankle knot and the
# center of the daisy define the form of the instep as seen from this camera.
# The ball is inside the sole directly under the heads of the metatarsals.
# Each record: ankle, daisy, ball x, and bottom of sole.
POINTS = {
    "left": (
        (((269,220),(289,347),267,430),((233,224),(334,347),315,430),((214,223),(348,345),328,429)),
        (((275,244),(301,377),279,458),((245,246),(343,380),323,457),((225,246),(353,379),334,456))),
    "right": (
        (((233,202),(242,345),232,430),((179,204),(295,347),277,430),((155,204),(307,345),288,429)),
        (((233,225),(255,375),244,458),((181,226),(294,377),276,456),((159,227),(316,377),298,456))),
}


@dataclass
class View:
    color: np.ndarray
    y: np.ndarray
    x: np.ndarray


def trimmed_alpha(im):
    data = np.array(im.convert("RGBA"))
    # Remove the nearly transparent RGB wash from the generator. Preserve
    # antialias coverage of the ink instead of thresholding the whole shoe.
    data[...,3] = np.clip((data[...,3].astype(float)-14.)*255./238.,0,255).astype(np.uint8)
    return Image.fromarray(data)


def calibrated(tile, markers):
    values = np.asarray(tile.convert("RGBA"),dtype=np.float32)
    values[:,:,:3] *= values[:,:,3:4]/255.
    left,center,right = [],[],[]
    ys = np.arange(H)
    manual_x = np.interp(ys,[p[1] for p in markers],[p[0] for p in markers])
    for y,ink in enumerate(values[:,:,3]):
        occupied = np.flatnonzero(ink>60)
        if len(occupied):
            lo,hi = occupied[0]-.4, occupied[-1]+.4
            left.append(lo);right.append(hi)
            center.append(np.clip(manual_x[y],lo+.2,hi-.2))
        else:
            left.append(np.nan);right.append(np.nan);center.append(np.nan)
    edges=np.array([left,center,right])
    mask=np.isfinite(edges[0])
    for trace in edges:
        trace[:] = np.interp(ys,ys[mask],trace[mask])
    y_marks=np.array([np.flatnonzero(mask)[0],markers[1][1],markers[2][1],np.flatnonzero(mask)[-1]],float)
    return View(values,y_marks,edges)


def original(side):
    tex=Image.open(ROOT/"assets/miku-rig-atlas.png").convert("RGBA")
    if side=="left":
        key=(591,525,722,799);corner=(208,407);ball=(230,484);marks=((64,0),(67,137),(81,214),(67,273))
    else:
        key=(1050,525,1180,800);corner=(262,407);ball=(282,484);marks=((65,0),(63,137),(48,214),(60,274))
    src=tex.crop(key)
    w,h = src.size
    sx,sy = 86./w,164./h
    ox,oy = BALL_X+2*(corner[0]-ball[0]),BALL_Y+2*(corner[1]-ball[1])
    stage=Image.new("RGBA",(W,H))
    stage.paste(src.resize((86,164),Image.Resampling.LANCZOS),(int(ox),int(oy)))
    return calibrated(stage,[(ox+x*sx,oy+y*sy) for x,y in marks])


def registration(sheet,side,row,col):
    cropped=trimmed_alpha(sheet.crop((512*col,512*row,512*(col+1),512*(row+1))))
    ankle,daisy,ball,bottom=POINTS[side][row][col]
    # The front-to-side projection reveals the block heel and the arch. The
    # ball stays put at all angles, while the calf shifts smoothly behind it.
    sx=(.213,.177,.167)[col]*2
    sy=.200*2
    target_y=GROUND
    ox,oy = BALL_X-ball*sx,target_y-bottom*sy
    tile=cropped.transform((W,H),Image.Transform.AFFINE,(1/sx,0,-ox/sx,0,1/sy,-oy/sy),
                           Image.Resampling.BICUBIC)
    upper=((ankle[0]+8 if side=="left" else ankle[0]),24)
    pos=[(ox+x*sx,oy+y*sy) for x,y in (upper,ankle,daisy,(ball,bottom))]
    return calibrated(tile,pos)


def expose(views,weights):
    # Locate homologous rows by calf/ankle/flower/sole. Within each row the
    # two paint edges and the instep give a monotone mapping; folds cannot
    # pair with a separate foot or push the heel through the toe.
    v=np.arange(H)
    y_marks=sum(m*source.y for source,m in zip(views,weights))
    y_maps=[np.interp(v,y_marks,source.y) for source in views]
    controls=[np.array([np.interp(y,v,edge) for edge in source.x]) for source,y in zip(views,y_maps)]
    dest=sum(m*edge for m,edge in zip(weights,controls))
    lo,mid,hi=dest[:,:,None]
    on_left=X<mid
    unit=np.where(on_left,(X-mid)/np.maximum(mid-lo,.5),(X-mid)/np.maximum(hi-mid,.5))
    # Extend the warp beyond the first/last ink row so transparent coverage
    # stays transparent instead of smearing the cut top or sole down the tile.
    # Use one ink exposure: translucent overlaps duplicate the five daisy
    # petals and the sole edge. All views still contribute to continuously
    # shaping the calf, pivot and outline above.
    i=int(np.argmax(weights))
    source=views[i]
    ys=y_maps[i]+np.minimum(v-y_marks[0],0)+np.maximum(v-y_marks[-1],0)
    yl=np.broadcast_to(ys[:,None],(H,W))
    l,m,h=controls[i][:,:,None]
    xx=m+unit*np.where(on_left,m-l,h-m)
    result=np.stack([map_coordinates(source.color[:,:,ch],(yl,xx),order=1,mode="constant")
                     for ch in range(4)],axis=-1)
    result[:,:,:3]*=255./np.maximum(1.,result[:,:,3:4])
    return Image.fromarray(np.uint8(np.clip(result+.5,0,255)))


def build(side):
    source=ROOT/"art-source"/"skirt-step"/("shoe-turn-study.png" if side=="left" else "shoe-inside-study.png")
    sheet=Image.open(source)
    views=[[registration(sheet,side,row,col) for col in range(3)] for row in range(2)]
    # At zero yaw the real standing shoe is the flat key. The nearly frontal
    # raised heel supplies the closest drawn view for relevé straight ahead.
    views[0].insert(0,original(side))
    views[1].insert(0,views[1][0])
    cuts=(0.,.20,.64,1.)
    atlas=Image.new("RGBA",(NW*W,NH*H))
    for c in range(NW):
        yaw=c/(NW-1)
        i=min(2,max(0,np.searchsorted(cuts,yaw,side="right")-1))
        t=(yaw-cuts[i])/(cuts[i+1]-cuts[i])
        for r in range(NH):
            heel=r/(NH-1)
            weights=((1-t)*(1-heel),t*(1-heel),(1-t)*heel,t*heel)
            keys=(views[0][i],views[0][i+1],views[1][i],views[1][i+1])
            atlas.paste(expose(keys,weights),(c*W,r*H))
    out=ROOT/"assets"/"idle-painted"/"skirt_turn"/"footwork"
    out.mkdir(exist_ok=True)
    stage=out/(side+".building")
    atlas.save(stage,format="PNG",compress_level=4)
    stage.replace(out/(side+".png"))


if __name__=="__main__":
    for side in ("left","right"):
        build(side)
