"""Register the new calf/ankle paintings and bake the short dangling-foot cycle."""
from pathlib import Path
import numpy as np
from PIL import Image
import cv2 as cv

folder = Path(__file__).resolve().parents[1]/"assets"/"taskbar-seat"
source = Image.open(folder/"lower-leg-source.png").convert("RGBA")
w,h = source.size
W,H = 160,320


def tile(img,x,y,new_size):
    dest = Image.new("RGBA",(W,H))
    img=img.resize(new_size,Image.Resampling.LANCZOS)
    dest.paste(img,(round(W/2+x),round(y)))
    return dest


poses=[]
for j,i in ((0,0),(0,1),(1,0),(1,1)):
    piece = source.crop((i*w//2,j*h//2,(i+1)*w//2,(j+1)*h//2))
    pix = np.array(piece)
    pix[:,:,3] = np.uint8(np.clip((pix[:,:,3].astype(float)-42)*255/205,0,255))
    clean = Image.fromarray(pix)
    bbox = clean.getchannel("A").getbbox()
    clean = clean.crop(bbox)
    knee = np.where(np.array(clean)[15,:,3]>125)[0].mean()
    poses.append(tile(clean,-knee*.74,1,(round(clean.width*.74),round(clean.height*.505))))


def premul(img):
    pix = np.array(img,dtype=np.float32)
    pix[:,:,:3] *= pix[:,:,3:4]/255.
    return pix


def make_steps(im1, im2, count):
    a,b = premul(im1),premul(im2)
    pix = [cv.cvtColor((im[:,:,:3]+(1.-im[:,:,3:4]/255.)*155.).astype('uint8'),cv.COLOR_RGB2GRAY) for im in (a,b)]
    y,x=np.indices((H,W),dtype='float32')
    grid=np.dstack([x,y])
    solver=cv.DISOpticalFlow_create(cv.DISOPTICAL_FLOW_PRESET_MEDIUM)
    solver.setFinestScale(0)
    ab,ba=solver.calc(*pix,None),solver.calc(*pix[::-1],None)
    def sample(pic,flow,t):
        xy=grid-t*flow
        for _ in range(3):
            xy=grid-t*cv.remap(flow,xy,None,cv.INTER_LINEAR,borderMode=cv.BORDER_REPLICATE)
        return cv.remap(pic,xy,None,cv.INTER_LINEAR)
    out=[]
    for i in range(count):
        t=i/(count-1)
        q=t*t*(3.-2.*t)
        im=sample(a,ab,t)*(1.-q)+sample(b,ba,1.-t)*q
        im[:,:,:3] *= 255./np.maximum(1.,im[:,:,3:4])
        out.append(Image.fromarray(np.uint8(np.clip(im+.5,0,255))))
    return out


def save(name,frames):
    atlas=Image.new('RGBA',(8*W,((len(frames)+7)//8)*H))
    for n,frame in enumerate(frames):
        atlas.paste(frame,((n%8)*W,(n//8)*H))
    atlas.save(folder/(name+'.webp'),quality=94,method=5)


cv.setNumThreads(1)
cycle=[]
for a,b in ((3,2),(2,0),(0,1)):
    section=make_steps(poses[a],poses[b],13)
    cycle.extend(section if not cycle else section[1:])
save("dangling",cycle)
for side in ("left","right"):
    base=Image.open(folder/("entry-"+side+".png")).convert("RGBA")
    if side=="right":
        base=base.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    old=tile(base,-64.5,0,(129,312))
    save("sit-"+side,make_steps(old,poses[0],16))
