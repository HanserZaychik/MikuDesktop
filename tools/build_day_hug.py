"""Bake registered daytime hug drawings. Developer dependencies: Pillow, NumPy, SciPy, OpenCV."""
import json
import os
import sys
import zlib
from io import BytesIO
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image
from scipy.interpolate import RBFInterpolator
from scipy.ndimage import distance_transform_edt


ASSETS = Path(__file__).resolve().parents[1] / "assets"
FOLDER = ASSETS / "day-hug"
# Local window of the 512-unit rig; two texels per design unit.
RECT = (110, 185, 292, 205)
DENSITY = 2
STEPS = 20
PAIR_STEPS = {"lift-hold": 48, "hold-nuzzle": 56}
W, H = RECT[2] * DENSITY, RECT[3] * DENSITY
Y, X = np.indices((H, W), dtype=np.float32)
GRID = np.stack((X, Y), axis=-1)
# Bow tips and the button at the chest in the original 512-unit painting.
# The feet drop as their weight transfers, while this bow stays at the neck.
PLUSH_BOW = {
    "pickup": ((248.25,309.5),(257.,312.25),(265.25,310.75)),
    "lift": ((247.75,283.5),(256.5,286.5),(265.25,285.)),
    "hold": ((247.5,283.5),(256.5,286.5),(265.5,284.75)),
    "nuzzle": ((262.5,274.75),(270.75,280.75),(279.5,282.75)),
}


def plate(image, rect, mode="RGBA"):
    canvas = Image.new(mode, (W, H))
    x, y, w, h = rect
    shape = (round(w*DENSITY), round(h*DENSITY))
    canvas.paste(image.convert(mode).resize(shape, Image.Resampling.LANCZOS),
                 (round((x-RECT[0])*DENSITY), round((y-RECT[1])*DENSITY)))
    return np.asarray(canvas)


def costume():
    atlas = Image.open(ASSETS / "sleep-sleeves.png").convert("RGBA")
    body = atlas.crop((0, 0, 1154, 1071))
    garment = plate(body, (110, 199, 292, 267))[..., 3] / 255.
    original = Image.new("RGBA", (1154, 1071))
    for side, x in enumerate((34, 709)):
        arm = atlas.crop((side*411, 1071, (side+1)*411, 1584))
        original.alpha_composite(arm, (x, 167))
    return garment, plate(original, (110, 199, 292, 267))


def remap(image, coordinates):
    return cv2.remap(image, coordinates.astype(np.float32), None, cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)


def landmarks(row):
    return {key: (np.array(point) - RECT[:2]) * DENSITY for key, point in row["anchors"].items()}


def _artist_rows():
    return json.loads((FOLDER / "registration.json").read_text("utf-8-sig"))["frames"]


def render_sources():
    garment, idle = costume()
    rows = _artist_rows()
    idle_anchors = dict(rows[0]["anchors"])
    for key, left in (("shoulder", (209, 235)), ("wrist", (154, 281)),
                      ("palm", (143, 286)), ("hem", (143, 368))):
        idle_anchors[key+"_l"] = left
        idle_anchors[key+"_r"] = (512-left[0], left[1])
    endpoints = [("idle", idle, np.zeros((H, W), np.float32), landmarks({"anchors":idle_anchors}))]
    for row in rows:
        art = plate(Image.open(FOLDER / row["file"]), row["rect"])
        mask = plate(Image.open(FOLDER / row["toy_mask"]), row["rect"], "L").astype(np.float32)/255
        anchors = landmarks(row)
        if row["name"] in PLUSH_BOW:
            for key,point in zip(("bow_l","bow_center","bow_r"),PLUSH_BOW[row["name"]]):
                anchors[key] = (np.array(point)-RECT[:2])*DENSITY
        endpoints.append((row["name"], art, mask, anchors))
    return garment, endpoints


def control_names(a, b, sleeves_only=False):
    keys = ["shoulder_l", "shoulder_r", "hem_l", "hem_r", "wrist_l", "wrist_r"]
    for side in ("l", "r"):
        wrist, palm = "wrist_"+side, "palm_"+side
        # An open palm actually turns over here. Forcing the cuff and fingers
        # through one another would fold the two-dimensional warp inside out.
        if np.dot(a[3][palm]-a[3][wrist], b[3][palm]-b[3][wrist]) > 0:
            keys.append(palm)
    if not sleeves_only and a[0] not in ("idle", "rest", "turn", "gather"):
        keys += ["ear_l", "ear_r", "ear_root_l", "ear_root_r"]
    if not sleeves_only and a[0] not in ("idle", "rest", "turn", "gather", "ears"):
        keys += ["eye_l", "eye_r"]
    if not sleeves_only and a[0] in ("pickup", "lift", "hold"):
        keys += ["foot_l", "foot_r"]
    return keys


def control_points(anchors, keys):
    border = [(0, 0), (W/2, 0), (W-1, 0), (W-1, H-1), (W/2, H-1), (0, H-1)]
    return np.array([anchors[k] for k in keys] + border)


def joint_slope(older, newer):
    # Average the directions, limited by the shorter travel. A nearly still
    # shoulder or eye cannot overshoot because its next movement is larger.
    one,two = np.linalg.norm(older),np.linalg.norm(newer)
    if min(one,two) < 1.e-6:
        return np.zeros_like(older)
    return (older/one+newer/two)*one*two/(one+two)


def joint_curve(points,t):
    before,a,b,after = points
    m = joint_slope(a-before,b-a)
    n = joint_slope(b-a,after-b)
    return (1.-t)*a+t*b + t*(1.-t)*((1.-t)*(m-(b-a))+t*((b-a)-n))


def cuddle_anchors(neighbors,t):
    # Each adjoining interval evaluates the same tangent at the settled
    # hug, so the hands and toy keep turning through that exact drawing.
    result = {key:joint_curve([n[key] for n in neighbors],t) for key in neighbors[1]}
    for side in ("l","r"):
        wrist,palm = "wrist_"+side,"palm_"+side
        vectors = np.array([r[palm]-r[wrist] for r in neighbors])
        # Angle and reach interpolate separately; turning the wrist through
        # a right angle must not collapse the fingers into the sleeve.
        theta = joint_curve(np.unwrap(np.arctan2(vectors[:,1],vectors[:,0])),t)
        length = np.exp(joint_curve(np.log(np.linalg.norm(vectors,axis=1)),t))
        result[palm] = result[wrist] + length*np.array([np.cos(theta),np.sin(theta)])
    return result


def geometry(source, target):
    # Evaluate a smoothly regularized thin-plate warp on a small grid. The
    # embroidered eyes, ear tips, wrists and flower seams keep correspondence.
    ny, nx = H//7+1, W//7+1
    gy, gx = np.meshgrid(np.linspace(0,H-1,ny), np.linspace(0,W-1,nx), indexing="ij")
    uniform = np.stack((gx,gy), axis=-1).reshape(-1,2)
    delta = RBFInterpolator(target, source-target, smoothing=22.)(uniform)
    delta = cv2.resize(delta.reshape(ny,nx,2).astype(np.float32), (W,H), interpolation=cv2.INTER_CUBIC)
    return GRID + delta


def optical_input(rgba):
    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY).astype(np.float32)
    a = rgba[...,3] / 255.
    return np.uint8(gray*a+92*(1-a))


def surface(rgba):
    inside = rgba[..., 3] > 127
    # Extrapolate real paint just beyond the edge, so transparent PNG pixels
    # can never introduce a white/black rim when the silhouette turns over.
    y, x = distance_transform_edt(~inside, return_distances=False, return_indices=True)
    rgb = rgba[y, x, :3].astype(np.float32)
    rgb[inside] = rgba[inside, :3]
    distance = (distance_transform_edt(inside) - distance_transform_edt(~inside)).astype(np.float32)
    # The painter exported some fully covered paper fibers at alpha 249–254.
    # Only the contour's first texel is subpixel edge coverage; overriding
    # the interior distance would punch holes through opaque moving sleeves.
    partial = (np.abs(distance)<1.1) & (rgba[...,3] > 0) & (rgba[...,3] < 255)
    distance[partial] = rgba[...,3][partial]/255. - .5
    return np.dstack((rgb, distance)).astype(np.float32)


def paint_at_turn(first,second,t):
    """Change paint along a moving fold; the two sets of ink never overlap."""
    distance = first[...,3]*(1-t)+second[...,3]*t
    # Where a cuff becomes newly visible take the pigment from its interior.
    # Else let a narrow rolling edge exchange the two opaque drawings.
    roll = .14+.69*(Y/H)+.08*np.sin(6.*X/W)-.19*np.clip((second[...,3]-first[...,3])/9.,-1,1)
    ink = np.clip(.5+(t-roll)*52,0,1)[...,None]
    rgb = first[...,:3]*(1-ink)+second[...,:3]*ink
    return np.dstack((rgb,255*np.clip(distance+.5,0,1)))


def pocket_plush(a,b,t):
    """Raise one painted plush from behind the joined hands and sleeves."""
    old = np.array([a[3]["ear_l"],a[3]["ear_r"]])
    new = np.array([b[3]["ear_l"],b[3]["ear_r"]])
    desired = (1.-t)*old+t*new
    axis = desired[1]-desired[0]
    source = new[1]-new[0]
    angle = np.arctan2(axis[1],axis[0])-np.arctan2(source[1],source[0])
    scale = np.linalg.norm(axis)/np.linalg.norm(source)
    co,si = np.cos(angle)*scale,np.sin(angle)*scale
    matrix = np.array([[co,-si],[si,co]])
    offset = desired.mean(axis=0)-matrix @ new.mean(axis=0)
    transform = np.column_stack((matrix,offset))
    alpha = b[2]*b[1][...,3]/255.
    painted = np.dstack((b[1][...,:3]*alpha[...,None],alpha))
    moving = cv2.warpAffine(painted,transform,(W,H),flags=cv2.INTER_LINEAR)
    center = (1-t)*.5*(a[3]["palm_l"]+a[3]["palm_r"])+t*.5*(b[3]["palm_l"]+b[3]["palm_r"])
    cut = center[1]-4.*DENSITY - np.minimum(9.,((X-center[0])/(15.*DENSITY))**2)*DENSITY
    # At the final feet-first pickup the pocket has unfolded completely.
    if b[0]=="pickup":
        cut += t*15*DENSITY
    moving *= np.clip(cut-Y+.5,0,1)[...,None]
    return moving


def align_palms(images,t):
    # Align both painted silhouettes row by row before exchanging their ink.
    # A thumb leaving the sole can expose a deep concavity. Extrapolating
    # its nearest outline color would smear the sole's dark edge onto skin.
    if t<=1.e-8 or t>=1.-1.e-8:
        return images[int(t>=.5)]
    edges = []
    for art in images:
        mask = art[...,3] > .32
        rows = np.flatnonzero(mask.any(axis=1))
        edges.append((rows, mask[rows].argmax(axis=1), W-1-mask[rows,::-1].argmax(axis=1)))
    top,bottom = ((1-t)*edges[0][0][k]+t*edges[1][0][k] for k in (0,-1))
    height = (Y[:,0]-top)/max(1.,bottom-top)
    scans = []
    for rows,left,right in edges:
        sy = rows[0]+height*(rows[-1]-rows[0])
        scans.append((sy, np.interp(sy,rows,left), np.interp(sy,rows,right)))
    left = (1.-t)*scans[0][1]+t*scans[1][1]
    right = (1.-t)*scans[0][2]+t*scans[1][2]
    u = (X-left[:,None])/np.maximum(1.,right-left)[:,None]
    aligned = []
    for img, (y,x0,x1) in zip(images,scans):
        coords = np.dstack((x0[:,None]+u*(x1-x0)[:,None],np.broadcast_to(y[:,None],Y.shape)))
        aligned.append(remap(img,coords))
    first,last = aligned
    guard = ((X>=left[:,None]-1.5)&(X<=right[:,None]+1.5)&(Y>=top-1.5)&(Y<=bottom+1.5))
    alpha = (first[...,3:4]*(1.-t)+last[...,3:4]*t)*guard[...,None]
    # The wrist crease travels with the new pose while its outer fingers
    # remain one solid connected contour.
    blend = np.clip(.5+6.*(t-(.25+.5*height[:,None,None])),0.,1.)
    first_filled = first+last*(1.-first[...,3:4])
    last_filled = last+first*(1.-last[...,3:4])
    color = first_filled[...,:3]*(1.-blend)+last_filled[...,:3]*blend
    color *= alpha/np.maximum(1.e-6,first_filled[...,3:4])
    return np.concatenate((color,alpha),axis=2)


@lru_cache(maxsize=1)
def cradle_sources(folder):
    rows = json.loads((folder/"registration.json").read_text("utf-8-sig"))["cradle_hands"]
    sources = {}
    for side in ("l", "r"):
        row = rows[side]
        path = folder/row["file"]
        with Image.open(path) as image:
            if (image.size != tuple(row["size"]) or image.mode != "RGBA"
                    or image.getchannel("A").getbbox() is None):
                raise ValueError(f"Invalid registered cradle hand: {path}")
            sources[side] = (np.array(image), np.array(row["wrist"]), np.array(row["palm"]))
    return sources


def cradle_hand_study(anchors,drawings):
    # The painted half-grip has the left fingertips on the plush's flank
    # while the right palm still supports the sole. Its own crease and thumb
    # are visible at the point where the original endpoints differ most.
    studies = {}
    for side,(art,wrist,palm) in cradle_sources(FOLDER).items():
        alpha = art[...,3:4].astype(np.float32)/255.
        painted = np.concatenate((art[...,:3]*alpha,alpha),axis=2)
        pivot = anchors["wrist_"+side]
        original = np.array(palm)-wrist
        aimed = anchors["palm_"+side]-pivot
        angle = np.arctan2(aimed[1],aimed[0])-np.arctan2(original[1],original[0])
        area = .5*(drawings[0][side][...,3].sum()+drawings[1][side][...,3].sum())
        scale = np.sqrt(area/alpha.sum())
        if scale < 1.:
            painted = cv2.GaussianBlur(painted,(0,0),.48*np.sqrt(1./scale**2-1.))
        co,si = np.cos(angle)*scale,np.sin(angle)*scale
        matrix = np.array([[co,-si],[si,co]])
        transform = np.column_stack((matrix,pivot-matrix @ wrist))
        studies[side] = cv2.warpAffine(painted,transform,(W,H),flags=cv2.INTER_LINEAR)
    return studies


def mapped_hands(a,b,drawings,anchors,t):
    """Turn the palm around the wrist; transport both contours to one hand."""
    result = np.zeros((H,W,4),np.float32)
    for side in ("l","r"):
        wrists = np.array([r["wrist_"+side] for r in (a,b)])
        vectors = np.array([r["palm_"+side] for r in (a,b)]) - wrists
        angles = np.arctan2(vectors[:,1],vectors[:,0])
        lengths = np.linalg.norm(vectors,axis=1)
        pivot = anchors["wrist_"+side]
        vector = anchors["palm_"+side]-pivot
        ink = []
        for i in (0,1):
            angle = np.arctan2(vector[1],vector[0])-angles[i]
            scale = np.linalg.norm(vector)/lengths[i]
            co,si = np.cos(angle)*scale,np.sin(angle)*scale
            matrix = np.array([[co,-si],[si,co]])
            transform = np.column_stack((matrix,pivot-matrix @ wrists[i]))
            art = cv2.warpAffine(drawings[i][side],transform,(W,H),flags=cv2.INTER_LINEAR)
            ink.append(art)
        hand = align_palms(ink,t)
        result += hand*(1.-result[...,3:4])
    return result


def registered_paint(first,second,t):
    """One moving contour; mix matching pigment only in its shared interior."""
    distance = (1.-t)*first[...,3]+t*second[...,3]
    # Prefer ink from the interior when a seam exposes a differently shaped
    # piece of fabric. Fully covered details change across the entire interval.
    # Let contrasting strokes exchange ink along a moving fold. This keeps
    # slim outlines legible even where the two drawings have different folds.
    progress = np.clip(.5+(t-(.22+.55*Y/H+.09*np.sin(6.*X/W)))*13.,0.,1.)
    wa = (1.-progress)*np.clip(first[...,3]+2.,.04,2.)
    wb = progress*np.clip(second[...,3]+2.,.04,2.)
    blend = (wb/(wa+wb))[...,None]
    rgb = first[...,:3]+blend*(second[...,:3]-first[...,:3])
    return np.dstack((rgb,255*np.clip(distance+.5,0,1)))


def change_grip(a,b,anchors,t):
    """Replace fabric uncovered by the moving hand with the other drawing."""
    names = ("ear_l","ear_r","ear_root_l","ear_root_r","eye_l","eye_r",
             "bow_l","bow_center","bow_r","foot_l","foot_r")
    first,last = (np.array([r[3][k] for k in names]) for r in (a,b))
    now = np.array([anchors[k] for k in names])
    donors = []
    for row,points in ((a,first),(b,last)):
        alpha = row[2]*row[1][...,3]/255.
        donor = np.dstack((row[1][...,:3]*alpha[...,None],alpha))
        donors.append(remap(donor,geometry(points,now)))
    one,two = donors
    # Fill hidden patches from the opposite drawing in both directions, so
    # the first in-between retains the first toy's face and embroidery.
    first_filled = one+two*(1.-one[...,3:4])
    last_filled = two+one*(1.-two[...,3:4])
    # The skirt changes as the stuffed feet take weight. Keep one clean line
    # at a time along its folds instead of showing both sets of embroidery.
    boundary = .14+.68*(Y/H)
    paint = np.clip(.5+(t-boundary)*12.,0.,1.)[...,None]
    filled = first_filled*(1.-paint)+last_filled*paint
    # The palms uncover the skirt, but never uncover the cap or ears. Give
    # those outer edges a single contour instead of the union of two tips.
    sdfs = []
    for donor in donors:
        mask = np.uint8(donor[...,3]>.5)
        sd = cv2.distanceTransform(mask,cv2.DIST_L2,5)-cv2.distanceTransform(1-mask,cv2.DIST_L2,5)
        edge = np.abs(sd)<1.1
        sd[edge] = donor[...,3][edge]-.5
        sdfs.append(sd)
    cap = np.clip((1.-t)*sdfs[0]+t*sdfs[1]+.5,0.,1.)
    eyes = .5*(anchors["eye_l"][1]+anchors["eye_r"][1])
    above = np.clip((eyes+8.*DENSITY-Y)/(7.*DENSITY),0.,1.)
    alpha = filled[...,3]*(1.-above)+above*cap
    filled *= (alpha/np.maximum(filled[...,3],1.e-6))[...,None]
    return filled


def cuff_lining(sleeves,hands,anchors):
    """Cover the narrow reveal behind the wrist using the cuff's own lining."""
    available = sleeves[...,3]>127
    skin = hands[...,3]>.50
    # Closing only the union fills the notch where the turning wrist uncovers
    # the cuff. Limit this underpaint to the two physical seam locations.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(25,25))
    joined = cv2.morphologyEx(np.uint8(available|skin),cv2.MORPH_CLOSE,kernel)
    seal = np.zeros_like(X)
    for side in ("l","r"):
        x,y = anchors["wrist_"+side]
        seal = np.maximum(seal,np.clip(2.-((X-x)/22.)**2-((Y-y)/24.)**2,0.,1.))
    coverage = cv2.GaussianBlur(joined.astype(np.float32),(0,0),.6)*seal
    # Sample just inside the fabric edge to extend the painted lining, where
    # a paper-thin outline alone would stretch into a dark bar.
    interior = cv2.erode(np.uint8(available),np.ones((3,3),np.uint8))>0
    sy,sx = distance_transform_edt(~interior,return_distances=False,return_indices=True)
    color = .78*sleeves[sy,sx,:3]+.22*np.array([205.,200.,197.])
    return np.dstack((color*coverage[...,None],coverage))


def shadowed(rgba, toy, garment):
    soft = cv2.GaussianBlur(np.clip(toy,0,1), (0,0), 3.4*DENSITY)
    soft = cv2.warpAffine(soft, np.float32([[1,0,1.4*DENSITY],[0,1,3.1*DENSITY]]), (W,H))
    shade = .26*soft*garment
    alpha = rgba[...,3]/255.
    visible = shade*(1-alpha)
    combined = alpha+visible
    rgb = rgba[...,:3]*alpha[...,None] + visible[...,None]*np.array([77,77,65])
    rgb /= np.maximum(combined[...,None], 1.e-7)
    return Image.fromarray(np.uint8(np.clip(np.dstack((rgb,combined*255))+.5, 0,255)))


def roll_the_cuffs(a,b,t):
    # A palm turns edge-on between these drawings. Keep the artist's whole
    # hand and sleeve together and change the drawing on the wrist accent.
    chosen = a if t < .50 else b
    output = np.zeros((H,W,4),np.uint8)
    for side in ("l","r"):
        pivot = chosen[3]["shoulder_"+side]
        wrist = chosen[3]["wrist_"+side] - pivot
        target = (1.-t)*a[3]["wrist_"+side]+t*b[3]["wrist_"+side]-pivot
        delta = np.arctan2(target[1],target[0])-np.arctan2(wrist[1],wrist[0])
        co,si = np.cos(delta),np.sin(delta)
        matrix = np.array([[co,-si],[si,co]])
        offset = pivot-matrix @ pivot
        piece = chosen[1].copy()
        if side == "l":
            piece[:,W//2:] = 0
        else:
            piece[:,:W//2] = 0
        # Filter premultiplied paint so the silhouette keeps its fine ink.
        alpha = piece[...,3:4]/255.
        premul = np.concatenate((piece[...,:3]*alpha,piece[...,3:4]),axis=-1)
        warped = cv2.warpAffine(premul,np.column_stack((matrix,offset)),(W,H),flags=cv2.INTER_LINEAR)
        warped[...,:3] *= 255./np.maximum(1.,warped[...,3:4])
        opaque = warped[...,3]>output[...,3]
        output[opaque] = np.uint8(np.clip(warped[opaque]+.5,0,255))
    return output


def exposures(a, b, garment, steps=STEPS, neighbors=None):
    cradling = a[0]=="lift" and b[0]=="hold"
    leaning = a[0]=="hold" and b[0]=="nuzzle"
    turning = a[0] in ("rest","turn") and b[0] in ("turn","gather")
    if turning:
        for step in range(steps+1):
            t = step/steps
            art = (a,b)[int(t)][1] if step in (0,steps) else roll_the_cuffs(a,b,t)
            yield shadowed(art,a[2],garment)
        return
    keys = control_names(a,b,sleeves_only=cradling or leaning)
    source, target = [control_points(row[3],keys) for row in (a,b)]
    mid = .5*(source+target)
    maps = (geometry(source,mid), geometry(target,mid))
    emerging = a[0] in ("gather","ears","reveal")
    hands_art = []
    paintings = []
    for row in (a,b):
        image = row[1].copy()
        if emerging or cradling or leaning:
            image[...,3] = np.uint8(image[...,3]*(1-row[2])+.5)
        if cradling:
            spec = next(x for x in _artist_rows() if x["name"]==row[0])
            hands = {side: plate(Image.open(FOLDER/(row[0]+"-hand-"+side+".png")),
                                 spec["rect"],"L").astype(np.float32)/255. for side in ("l","r")}
            painted = {}
            for side,mask in hands.items():
                alpha = row[1][...,3:4]*mask[...,None]/255.
                painted[side] = np.concatenate((row[1][...,:3]*alpha,alpha),axis=2)
            hands_art.append(painted)
            image[...,3] = np.uint8(image[...,3]*(1-np.maximum(hands["l"],hands["r"]))+.5)
        paintings.append(image)
    warped = [remap(im, m) for im,m in zip(paintings,maps)]
    if cradling:
        middle_hands = cuddle_anchors(neighbors,.5)
        study = cradle_hand_study(middle_hands,hands_art)
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    flow.setFinestScale(0)
    # Detail flow only takes up residual motion after the anatomical warp.
    # Capping it prevents an emerging ear from pulling the kimono with it.
    fields = [np.clip(flow.calc(optical_input(warped[i]), optical_input(warped[1-i]), None), -18, 18)
              for i in range(2)]
    surfaces = [surface(im) for im in paintings]
    for step in range(steps+1):
        t = step/steps
        if step in (0, steps):
            row = (a,b)[int(t)]
            yield shadowed(row[1],row[2],garment)
            continue
        anchors = cuddle_anchors(neighbors,t) if neighbors else None
        now = control_points(anchors,keys) if anchors else (1-t)*source+t*target
        uv = geometry(mid,now)
        if anchors:
            # Direct inverse maps reach the exact painted endpoint. Chaining
            # two approximate inverse splines used to snap on the final cel.
            coords = [geometry(points,now)-remap(field,uv)*weight for points,field,weight
                      in ((source,fields[0],t),(target,fields[1],1.-t))]
        else:
            coords = [remap(maps[i], uv-remap(fields[i], uv)*weight)
                      for i,weight in ((0,t),(1,1-t))]
        first, second = (remap(layer,m) for layer,m in zip(surfaces,coords))
        # Interpolate a signed silhouette once. Its opaque interior cannot
        # sprout a second translucent cuff or hand, even at mid-exposure.
        art = (registered_paint(first,second,t) if anchors
               else paint_at_turn(first,second,t))
        if emerging or cradling or leaning:
            if emerging:
                under = pocket_plush(a,b,t)
            elif cradling:
                if t <= .5:
                    under = mapped_hands(a[3],middle_hands,(hands_art[0],study),anchors,2*t)
                else:
                    under = mapped_hands(middle_hands,b[3],(study,hands_art[1]),anchors,2*t-1.)
                lining = cuff_lining(art,under,anchors)
                plush = change_grip(a,b,anchors,t)
                under += plush*(1.-under[...,3:4])
                under += lining*(1.-under[...,3:4])
            else:
                under = plush = change_grip(a,b,anchors,t)
            front = art[...,3:4]/255.
            combined = front+(1.-front)*under[...,3:4]
            color = art[...,:3]*front+(1.-front)*under[...,:3]
            color /= np.maximum(1.e-7,combined)
            art = np.concatenate((color,combined*255),axis=-1)
            shadow = under[...,3] if emerging else plush[...,3]
        else:
            shadow = (1-t)*remap(a[2],coords[0])+t*remap(b[2],coords[1])
        yield shadowed(art,shadow,garment)


def main():
    # Diagnose a partial asset checkout before publishing any generated files.
    if len(sys.argv) == 1 or "lift-hold" in sys.argv[1:]:
        cradle_sources(FOLDER)
    garment, images = render_sources()
    sleeve = Image.open(ASSETS/"sleep-sleeves.png").convert("RGBA").crop((34,167,445,680))
    patch = FOLDER / "left-sleeve.rgba.z"
    temporary = patch.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_bytes(zlib.compress(sleeve.tobytes(), 3))
    temporary.replace(patch)
    turn = next(row for row in images if row[0]=="turn")
    images = [row for row in images if row[0]!="turn"]
    manifest_path = FOLDER/"exposures.json"
    previous = json.loads(manifest_path.read_text("utf-8-sig")) if manifest_path.exists() else {}
    counts = dict(previous.get("pair_steps",{})) if len(sys.argv)>1 else {}
    tracks = dict(previous.get("anchor_tracks",{})) if len(sys.argv)>1 else {}
    for index,(a,b) in enumerate(zip(images,images[1:])):
        # Seek/decode one exposure at a time on the live UI thread. Each pair
        # starts and ends with the unmodified artist's drawing.
        path = FOLDER / (a[0]+"-"+b[0]+".zip")
        if len(sys.argv)>1 and path.stem not in sys.argv[1:]:
            continue
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        with ZipFile(temporary,"w") as out:
            def drawings():
                if a[0]=="rest":
                    yield from exposures(a,turn,garment,STEPS//2)
                    extras = exposures(turn,b,garment,STEPS//2)
                    next(extras)
                    yield from extras
                else:
                    neighbors = None
                    if path.stem in PAIR_STEPS:
                        neighbors = [images[min(k,len(images)-1)][3] for k in range(index-1,index+3)]
                    yield from exposures(a,b,garment,PAIR_STEPS.get(path.stem,STEPS),neighbors)
            for i,frame in enumerate(drawings()):
                stream = BytesIO()
                frame.save(stream, format="WEBP", lossless=True, method=2)
                out.writestr(f"{i:02d}.webp",stream.getvalue())
            expected = PAIR_STEPS.get(path.stem,STEPS)+1
            if len(out.namelist()) != expected:
                raise ValueError(f"{path.stem} needs {expected} exposures")
        temporary.replace(path)
        counts[path.stem] = PAIR_STEPS.get(path.stem,STEPS)
        if path.stem in PAIR_STEPS:
            near = [images[min(k,len(images)-1)][3] for k in range(index-1,index+3)]
            points = [cuddle_anchors(near,i/counts[path.stem]) for i in range(counts[path.stem]+1)]
            names = ("eye_l","eye_r","ear_l","ear_r","ear_root_l","ear_root_r")
            tracks[path.stem] = {key:[np.round(p[key]/DENSITY+RECT[:2],3).tolist() for p in points]
                                 for key in names}
        else:
            tracks.pop(path.stem,None)
        print(path.name, flush=True)
    # Never advertise exposures that a targeted build did not regenerate.
    # A fresh output directory may also be used to stage just one pair.
    counts = {k:v for k,v in counts.items() if v!=STEPS}
    manifest = FOLDER/f"exposures.{os.getpid()}.tmp"
    manifest.write_text(json.dumps({
        "rect": RECT, "density": DENSITY, "steps": STEPS, "pair_steps": counts, "anchor_tracks": tracks,
        "sequence": [row[0] for row in images],
    }, indent=2)+"\n", encoding="utf-8")
    manifest.replace(manifest_path)


if __name__ == "__main__":
    main()
