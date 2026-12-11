"""Register the artist's three swing drawings and their alternate facial cels."""
import json
import math
from pathlib import Path
import sys
from zipfile import ZIP_STORED, ZipFile

import numpy as np
from PIL import Image
from scipy.interpolate import PchipInterpolator, RBFInterpolator
from scipy.spatial import Delaunay

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "build-lib"))
import cv2
from painted_landmarks import HEIGHT, MARKS, ORIGINS, WIDTH
from painted_inbetweens import BETWEEN

PROJECT = HERE.parents[1]
if not (PROJECT/"assets/swing").is_dir():
    PROJECT = PROJECT/"outputs/MikuDesktop"
OUT = PROJECT/"assets/swing"
COUNT = 192
CANVAS = (WIDTH, HEIGHT)
GY, GX = np.mgrid[0:HEIGHT, 0:WIDTH].astype("float32")
GRID = np.stack((GX, GY), axis=-1)
COARSE = GRID[::4, ::4].copy()
COARSE[-1, :, 1] = HEIGHT-1
COARSE[:, -1, 0] = WIDTH-1
NAMES = tuple(MARKS)
POINTS = np.asarray([MARKS[key] for key in NAMES], dtype=np.float32).transpose((1, 0, 2))
CORNERS = np.array([(0,0),(WIDTH-1,0),(0,HEIGHT-1),(WIDTH-1,HEIGHT-1),(0,350),(WIDTH-1,350),(360,0),(360,HEIGHT-1)], np.float32)
POINTS = np.concatenate((POINTS, np.tile(CORNERS,(3,1,1))), axis=1)


def sample(image, field):
    return cv2.remap(image, field, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def landmark_map(dst, src):
    grid = COARSE.reshape(-1,2)
    mesh = Delaunay(dst)
    simplex = mesh.find_simplex(grid).clip(0)
    affine = mesh.transform[simplex]
    bary = np.einsum("nij,nj->ni", affine[:,:2], grid-affine[:,2])
    bary = np.c_[bary,1.-bary.sum(axis=1)]
    field = np.einsum("ni,nij->nj",bary,src[mesh.simplices[simplex]]).astype("float32")
    field = field.reshape(COARSE.shape)
    # Sample at the absolute grid nodes (cv2.resize would shift all points by half a cell).
    return cv2.remap(field, GX/4., GY/4., cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def source_keys(name):
    sheet = np.asarray(Image.open(OUT/name).convert("RGBA"))
    keys=[]
    for x in ORIGINS:
        part=sheet[:,x:x+WIDTH].copy()
        # Alpha below 3% is stray matte fog outside the fine colored ink.
        alpha=np.clip((part[:,:,3].astype(np.float32)-8.)*255/247.,0,255)
        part[:,:,:3] = np.rint(part[:,:,:3]*(alpha[:,:,None]/255.))
        part[:,:,3] = np.rint(alpha)
        keys.append(part)
    return keys


def extra_keys():
    sheet=np.asarray(Image.open(OUT/"inbetween-keys-source.png").convert("RGBA"))
    images=[]
    coords=[]
    for i,center in enumerate((505,1418)):
        src=cv2.warpAffine(sheet,np.array([[.86,0.,362.-center*.86],[0.,.86,5.]],np.float32),CANVAS)
        alpha=np.clip((src[:,:,3].astype(np.float32)-8.)*255/247.,0,255)
        src[:,:,:3]=np.rint(src[:,:,:3]*(alpha[:,:,None]/255.))
        src[:,:,3]=np.rint(alpha)
        images.append(src)
        old=POINTS[i]
        ids=np.asarray([NAMES.index(n) for n in BETWEEN[i]])
        old_marks=np.concatenate((old[ids],CORNERS))
        measured=np.concatenate((np.asarray(list(BETWEEN[i].values()),np.float32),CORNERS))
        displacement=RBFInterpolator(old_marks,(measured-old_marks),smoothing=20.)(old)
        all_marks=(old+displacement).astype(np.float32)
        all_marks[ids]=measured[:-len(CORNERS)]
        all_marks[-len(CORNERS):]=CORNERS
        coords.append(all_marks)
    return images,coords


def cel_overlay(index, full):
    # The image generator preserved the frame yet shifted the closed-eye
    # face a few pixels. Align its cheeks, hair and jaw on the open drawing.
    dx,dy = [(1.,-1.),(6.,2.),(-19.,1.)][index]
    return cv2.warpAffine(full,np.array([[1.,0.,-dx],[0.,1.,-dy]],np.float32),CANVAS)


def feature_mask(marks, name):
    pts=dict(zip(NAMES,marks))
    result=np.zeros((HEIGHT,WIDTH),np.uint8)
    if name=="eyes":
        for side in ("left","right"):
            corners=np.array([pts[side+"-eye-"+s] for s in ("outer","top","inner","bottom")])
            a,b=corners.min(axis=0),corners.max(axis=0)
            center=(a+b)*.5
            cv2.ellipse(result,tuple(np.rint(center).astype(int)),(round((b[0]-a[0])*.5+10),round((b[1]-a[1])*.5+9)),0,0,360,255,-1,cv2.LINE_AA)
    elif name=="mouth":
        mid=pts["mouth-bottom"]*.50+.25*(pts["mouth-left"]+pts["mouth-right"])
        radii=(max(23,round((pts["mouth-right"][0]-pts["mouth-left"][0])*.66)),19)
        cv2.ellipse(result,tuple(np.rint(mid).astype(int)),radii,0,0,360,255,-1,cv2.LINE_AA)
    else:
        # Cover brows and both eye whites as well as the small puckered lip.
        corners=np.array([pts["left-eye-outer"],pts["right-eye-outer"],pts["chin"]])
        a,b=corners.min(axis=0),corners.max(axis=0)
        center=(a+b)*.5
        cv2.ellipse(result,tuple(np.rint(center).astype(int)),(round((b[0]-a[0])*.5+13),round((b[1]-a[1])*.5+20)),0,0,360,255,-1,cv2.LINE_AA)
    return cv2.GaussianBlur(result,(0,0),1.65)


def fabric_mask(i, rgb):
    # Trace the seated sleeve/skirt silhouette. Exclude wrists, fingers, exposed
    # lower legs, ropes, the wooden board and the green soles from the dye pass.
    polys=[
        [(249,371),(279,355),(302,340),(343,344),(373,362),(404,344),(446,340),(477,354),(502,377),(546,398),(549,452),(575,473),(538,538),(513,558),(485,592),(433,628),(276,640),(218,611),(247,546),(176,500),(169,471),(201,448),(203,408)],
        [(224,353),(248,352),(292,325),(330,310),(363,329),(398,309),(439,326),(483,351),(535,388),(544,452),(595,487),(647,571),(600,620),(589,660),(527,665),(482,609),(252,610),(207,663),(119,661),(105,619),(91,586),(136,500),(185,452),(185,390)],
        [(189,350),(214,350),(278,311),(313,303),(348,316),(381,299),(420,310),(477,350),(516,371),(540,421),(617,480),(646,527),(650,577),(591,636),(566,660),(463,669),(277,666),(202,676),(132,659),(80,645),(53,587),(44,557),(59,507),(146,434),(151,392)]]
    mask=np.zeros((HEIGHT,WIDTH),np.uint8)
    cv2.fillPoly(mask,[np.array(polys[i])],255,cv2.LINE_AA)
    p=dict(zip(NAMES,POINTS[i]))
    for side in ("left","right"):
        wrist=np.rint(p[side+"-grip"]).astype(int)
        cv2.ellipse(mask,tuple(wrist),(25,27),0,0,360,0,-1,cv2.LINE_AA)
        cv2.line(mask,tuple(wrist),tuple(p[side+"-knot"].astype(int)),0,11,cv2.LINE_AA)
    board=[[(185,577),(565,578),(565,606),(185,606)],[(164,578),(555,578),(556,605),(165,605)],[(132,575),(562,575),(551,626),(148,626)]][i]
    cv2.fillPoly(mask,[np.array(board)],0,cv2.LINE_AA)
    if i:
        legs=[None,[(316,552),(336,544),(362,552),(370,545),(404,549),(398,615),(414,649),(403,703),(311,706),(308,647),(323,615)],[(298,454),(326,440),(350,456),(369,438),(400,452),(413,527),(410,642),(292,644),(283,526)]][i]
        cv2.fillPoly(mask,[np.array(legs)],0,cv2.LINE_AA)
    # Long mint hair may cross the embroidered hems along the sides.
    c=rgb[:,:,:3].astype(np.int16)
    mask[(c[:,:,1]-c[:,:,0]>8)&(c[:,:,2]-c[:,:,0]>5)]=0
    return cv2.GaussianBlur(mask,(0,0),1.5)


def classify(name):
    if name.startswith("hair-"): return -.48
    if name.startswith("underskirt") or "sleeve-tip" in name: return -.28
    if "tassel" in name: return -.20
    if any(k in name for k in ("toe","shoe","ankle","leg-","knees-gap")): return .085
    if any(k in name for k in ("eye","iris","mouth","bang","chin","nose","tuft","headphone","cheek","temple")): return -.08
    return 0.


def straight(data):
    a=data[:,:,3].astype(np.float32)
    data=data.copy()
    data[:,:,:3]=np.clip(np.rint(data[:,:,:3]*255./np.maximum(1.,a[:,:,None])),0,255).astype(np.uint8)
    data[a<2]=0
    return data


def encode(array, quality):
    bgr = cv2.cvtColor(array, cv2.COLOR_RGBA2BGRA) if array.ndim==3 else array
    ok, data = cv2.imencode(".webp", bgr, [cv2.IMWRITE_WEBP_QUALITY,quality])
    if not ok: raise RuntimeError("Could not encode a swing cel")
    return data.tobytes()


def ink_composite(left,right,amount):
    if amount<.002: return left
    if amount>.998: return right
    # A silhouette is a single cel edge. Interpolate distance to that edge,
    # rather than creating two half-transparent hems, hair tips or shoe toes.
    def distance(alpha):
        inside=(alpha>127).astype(np.uint8)
        return cv2.distanceTransform(inside,cv2.DIST_L2,3)-cv2.distanceTransform(1-inside,cv2.DIST_L2,3)
    a0,a1=left[:,:,3],right[:,:,3]
    d0,d1=distance(a0),distance(a1)
    coverage=np.clip(.5+(d0*(1.-amount)+d1*amount)*.65,0.,1.)
    agreed=(a0>180)&(a1>180)
    coverage[agreed]=((1.-amount)*a0[agreed]+amount*a1[agreed])/255.
    ready0=left[:,:,:3]*(255./np.maximum(1.,a0[:,:,None]))
    ready1=right[:,:,:3]*(255./np.maximum(1.,a1[:,:,None]))
    # Keep one colored ink edge at a time in the small areas where the
    # drawings reveal different surfaces. Low-frequency shade remains smooth.
    w=np.clip((amount-.33)/.34,0.,1.)
    base0=cv2.GaussianBlur(ready0,(0,0),2.1)
    base1=cv2.GaussianBlur(ready1,(0,0),2.1)
    color=base0*(1.-amount)+base1*amount+(ready0-base0)*(1.-w)+(ready1-base1)*w
    only0=a1<64
    only1=a0<64
    color[only0]=ready0[only0]
    color[only1]=ready1[only1]
    block=np.zeros_like(left)
    block[:,:,:3]=np.clip(np.rint(color*coverage[:,:,None]),0,255)
    block[:,:,3]=np.rint(coverage*255)
    return block


def prepare():
    raw=source_keys("painted-keys-source.png")
    alternate=[cel_overlay(i,cel) for i,cel in enumerate(source_keys("expression-keys-source.png"))]
    pout=source_keys("pout-keys-source.png")
    for i,offset in enumerate([(0.,0.),(2.,0.),(3.,0.)]):
        pout[i]=cv2.warpAffine(pout[i],np.array([[1.,0.,-offset[0]],[0.,1.,-offset[1]]],np.float32),CANVAS)
    fabric=[fabric_mask(i,s) for i,s in enumerate(raw)]
    added,added_points=extra_keys()
    coords=np.asarray([POINTS[0],added_points[0],POINTS[1],added_points[1],POINTS[2]])
    def insert(existing):
        return [existing[0],sample(existing[0],landmark_map(added_points[0],POINTS[0])),
                existing[1],sample(existing[1],landmark_map(added_points[1],POINTS[1])),existing[2]]
    alternate=insert(alternate)
    pout=insert(pout)
    fabric=insert(fabric)
    raw=[raw[0],added[0],raw[1],added[1],raw[2]]
    # Both long ink lines on the plank are straight and the knots stay
    # attached. Articulation of an ankle or a hem must never bend the wood.
    fixed=[]
    for pts in coords:
        by=dict(zip(NAMES,pts))
        more=[]
        for row in ("board-top","board-tip"):
            left,right=by[row+"-left"],by[row+"-right"]
            for u in (.035,.075,.12,.175,.23,.29,.34,.365,.64,.665,.7,.76,.82,.88,.935,.97):
                more.append(left+(right-left)*u)
        for side in ("left","right"):
            knot=by[side+"-knot"]
            for dx in (-4.,4.):
                more.append(knot+[dx,23.])
                more.append(knot+[dx,43.])
        fixed.append(more)
    coords=np.concatenate((coords,np.asarray(fixed,np.float32)),axis=1)
    canonical=coords[2]
    maps=[landmark_map(canonical,points) for points in coords]
    painted=[sample(s,m) for s,m in zip(raw,maps)]
    grays=[]
    for cel in painted:
        # Transparent area is neutral for optical registration of the colored outlines.
        gray=cv2.cvtColor(cel[:,:,:3],cv2.COLOR_RGB2GRAY)
        grays.append((gray+(.89*(255-cel[:,:,3])).astype(np.uint8)).astype(np.uint8))
    dis=cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    dis.setFinestScale(0)
    flows={}
    for a,b in [(i,k) for i in range(5) for k in range(5) if abs(k-i)==1]:
        flow=dis.calc(grays[a],grays[b],None)
        limit=np.where(GY>525,3.5,14.)[:,:,None]
        flows[a,b]=np.clip(cv2.GaussianBlur(flow,(0,0),.9),-limit,limit).astype(np.float32)
    return raw,alternate,pout,coords,fabric,flows


def build(samples=None):
    cv2.setNumThreads(3)
    raw,alt,pout,coords,fabrics,flows=prepare()
    stations=np.array([-1.,-.55,0.,.55,1.])
    centered=coords.copy()
    centered[0]+=[-14.,0.]
    centered[4]+=[16.,0.]
    centered[:,len(NAMES):len(NAMES)+len(CORNERS)]=CORNERS
    spline=PchipInterpolator(stations,centered)
    delays=np.array([classify(name) for name in NAMES]+[0.]*(len(coords[0])-len(NAMES)),np.float32)[:,None]
    # Each painted contact stays stable while the loose tassels and hems catch up.
    meta=[]
    archive=OUT/"swing-cels.build"
    with ZipFile(archive,"w",compression=ZIP_STORED) as pack:
        for j in range(COUNT) if samples is None else samples:
            phase=math.tau*j/COUNT
            value=math.sin(phase)
            # Drive the material selection by the shared pose. Late marks
            # change where the material sits rather than blending extra hair.
            a=int(np.clip(np.searchsorted(stations,value)-1,0,len(stations)-2))
            b=a+1
            t=float(np.clip((value-stations[a])/(stations[b]-stations[a]),0,1))
            values=np.sin(phase+delays.ravel())
            pos=spline(values)[np.arange(len(values)),np.arange(len(values))].astype(np.float32)
            base=spline(value)
            shifts=pos-base
            limits=np.array([21. if n.startswith("hair-") else 9. if "toe" in n or "shoe" in n else 7. for n in NAMES]+[0.]*(len(base)-len(NAMES)))
            pos=(base+shifts*np.minimum(1.,limits/np.maximum(.001,np.linalg.norm(shifts,axis=1)))[:,None]).astype(np.float32)
            target=landmark_map(pos,coords[2])
            # Map directly to each original drawing. Re-triangulating through
            # a neutral frame would invert the folds behind the tucked shoes.
            sa=sample(landmark_map(pos,coords[a]),GRID-t*sample(flows[a,b],target))
            sb=sample(landmark_map(pos,coords[b]),GRID-(1.-t)*sample(flows[b,a],target))
            f=t*t*(3.-2.*t)
            def blend(values):
                return cv2.addWeighted(sample(values[a],sa),1-f,sample(values[b],sb),f,0)
            full=ink_composite(sample(raw[a],sa),sample(raw[b],sb),f)
            # As the rear drawing unfolds, the middle drawing's painted shoes
            # emerge across the lip. Give the revealed opaque material precedence.
            if a==0 and 0.<t<1.:
                mid=sample(raw[1],sb)
                feet=((sb[:,:,0]>318)&(sb[:,:,0]<411)&(sb[:,:,1]>604)&(sb[:,:,1]<636)&(mid[:,:,3]>225))
                reveal=np.clip((GY-(624.-22.*t))/12.,0.,1.)*np.clip((t-.05)/.32,0.,1.)*feet
                full=np.rint(full+(mid.astype(np.float32)-full)*reveal[:,:,None]).astype(np.uint8)
            item={}
            def save(key,pic,quality=88):
                ys,xs=np.where(pic[:,:,3]>2 if pic.ndim==3 else pic>2)
                x0,y0=max(0,xs.min()-1),max(0,ys.min()-1)
                x1,y1=min(WIDTH,xs.max()+2),min(HEIGHT,ys.max()+2)
                item[key]=[int(x0),int(y0),int(x1-x0),int(y1-y0)]
                content=pic[y0:y1,x0:x1]
                if content.ndim==3: content=straight(content)
                pack.writestr(f"{key}/{j:03d}.webp",encode(content,quality))
                if key=="body":
                    # Decode an appropriately sampled texture at everyday pet
                    # sizes, rather than opening a native 725px drawing each refresh.
                    premul=pic[y0:y1,x0:x1]
                    small=cv2.resize(premul,None,fx=.625,fy=.625,interpolation=cv2.INTER_AREA)
                    pack.writestr(f"body-small/{j:03d}.webp",encode(straight(small),quality))
            save("body",full,91)
            material=blend(fabrics)
            save("fabric",material,85)
            other=blend(alt)
            for tag in ("eyes","mouth"):
                mask=feature_mask(pos,tag)[:,:,None]/255.
                save(tag,np.rint(other*mask).astype(np.uint8),94)
            save("pout",np.rint(blend(pout)*(feature_mask(pos,"pout")[:,:,None]/255.)).astype(np.uint8),94)
            pt=dict(zip(NAMES,pos))
            for name in ("tuft-top","chin","left-grip","right-grip","left-knot","right-knot","left-temple","right-temple","mouth-bottom","left-toe","right-toe"):
                item[name]=[round(float(v),2) for v in pt[name]]
            meta.append(item)
            if samples is not None:
                Image.fromarray(straight(full)).save(HERE/f"registered-{j:03d}.png")
                alpha=np.minimum(1.,feature_mask(pos,"eyes")/255.+feature_mask(pos,"mouth")/255.)[:,:,None]
                Image.fromarray(straight(np.rint(other*alpha+full*(1-alpha)).astype(np.uint8))).save(HERE/f"expression-{j:03d}.png")
            if j%32==0: print(f"registered cel {j}/{COUNT}",flush=True)
        if samples is None:
            pack.writestr("registration.json",json.dumps(meta,separators=(",",":")))
    if samples is None: archive.replace(OUT/"swing-cels.zip")


if __name__=="__main__":
    build([0,8,16,24,32,48,104,112,120,128,136,144] if "--proof" in sys.argv else None)
