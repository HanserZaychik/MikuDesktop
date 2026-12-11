"""Bake the ten painted page-turn poses and their garment mattes into Qt-ready exposures."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_STORED

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "art-source/focus-page-turn"
DEST = ROOT / "assets/focus-study"
TRACK = ("rest","edge","reach","lift","rise","cross","pass","lay","unpin","returning","lower","edge","rest")
# Fingertip, palm and wrist in the 768 x 512 intermediate registration.
GRIP = {
    "rest": ((666, 404), (650, 370), (630, 340)),
    "edge": ((592, 400), (615, 365), (634, 330)),
    "reach": ((573, 319), (603, 292), (626, 260)),
    "lift": ((581, 278), (616, 255), (641, 225)),
    "rise": ((494, 258), (535, 239), (584, 246)),
    "cross": ((387, 250), (431, 225), (484, 242)),
    "pass": ((292, 284), (327, 257), (399, 255)),
    "lay": ((277, 307), (326, 277), (394, 273)),
    "unpin": ((366, 354), (400, 324), (454, 316)),
    "returning": ((454, 357), (482, 325), (538, 305)),
    "lower": ((463, 367), (503, 330), (555, 315)),
}
BOOK_EDGE = {
    # Left-to-right boundary where the blank paper or its advancing edge meets the clothes.
    "rest": ((383,356),(412,341),(459,338),(494,342),(521,360),(573,375),(610,379),(638,391),(685,411),(701,401),(725,400),(754,385)),
    "lift": ((383,355),(421,343),(471,332),(516,314),(556,294),(580,275),(591,277),(591,333),(615,335),(649,341),(663,353),(683,345),(712,342),(739,319)),
    "cross": ((281,347),(300,339),(325,310),(355,281),(386,247),(389,251),(382,355),(421,341),(451,341),(464,351),(491,354),(511,342),(539,343),(579,339),(609,335),(644,335)),
    "lay": ((247,352),(261,325),(278,307),(291,310),(313,318),(344,338),(365,359),(380,381),(381,358),(409,344),(441,339),(470,335),(497,349),(531,340),(554,340),(580,338),(609,341),(669,339)),
    "returning": ((382,356),(412,344),(435,340),(457,337),(484,335),(508,339),(530,345),(547,355),(578,369),(610,378),(646,377),(662,370),(685,385),(719,372)),
}
HANDS = {
    "rest":[(618,341),(646,328),(680,349),(696,366),(704,390),(695,406),(680,415),(664,413),(653,405),(642,413),(629,404),(621,381),(611,358)],
    "lift":[(620,221),(639,211),(654,222),(654,241),(636,273),(615,286),(592,287),(575,280),(574,270),(582,245),(598,232)],
    "cross":[(382,226),(398,207),(416,196),(427,197),(444,208),(458,219),(484,227),(490,256),(467,262),(436,255),(407,255),(386,255),(378,246)],
    "lay":[(279,282),(291,261),(307,249),(324,247),(349,261),(378,261),(392,264),(405,280),(405,291),(374,297),(333,299),(321,306),(301,305),(282,316),(272,311)],
    "returning":[(441,336),(444,313),(464,299),(489,293),(523,285),(540,291),(547,305),(536,319),(512,333),(485,341),(471,356),(460,363),(448,362),(444,354),(437,351)],
}
HANDS.update({
    "edge":[(571,384),(575,359),(597,341),(622,322),(648,321),(655,334),(654,359),(641,373),(624,391),(614,398),(608,395),(602,404),(589,406),(584,398),(578,395),(571,392)],
    "reach":[(570,305),(578,278),(591,261),(609,252),(628,253),(639,264),(638,288),(632,307),(616,323),(600,329),(578,327),(565,325)],
    "rise":[(484,258),(486,234),(493,220),(512,208),(527,207),(545,217),(563,230),(582,233),(592,242),(591,265),(561,265),(543,269),(510,265),(494,267)],
    "pass":[(288,275),(300,250),(320,234),(336,231),(360,244),(394,245),(408,256),(417,272),(402,280),(376,280),(350,281),(328,273),(310,281),(299,290),(291,287)],
    "unpin":[(355,347),(366,318),(385,300),(420,296),(439,283),(457,282),(482,302),(484,312),(462,321),(438,328),(409,337),(387,355),(373,361),(364,359),(353,354)],
    "lower":[(447,353),(455,324),(477,311),(504,304),(530,298),(541,300),(559,310),(558,321),(544,332),(510,346),(488,362),(482,359),(471,371),(457,371),(457,359),(449,360)],
})
BOOK_EDGE.update({
    "edge": ((383,356),(415,342),(457,337),(499,344),(519,355),(551,366),(579,370),(615,390),(652,366),(673,379),(700,403),(733,398),(758,383)),
    "reach": ((383,356),(421,343),(464,341),(494,339),(531,333),(571,315),(575,320),(582,334),(610,341),(638,346),(662,370),(687,358),(717,355),(742,331)),
    "rise": ((382,359),(396,339),(424,307),(455,284),(492,256),(502,267),(501,314),(487,341),(519,339),(545,348),(572,357),(608,354),(641,340),(677,338),(706,324)),
    "pass": ((250,351),(268,313),(290,284),(298,285),(329,312),(360,352),(375,382),(381,358),(406,347),(445,339),(493,350),(531,344),(566,341),(614,341),(657,340)),
    "unpin": ((382,358),(406,345),(444,340),(467,337),(487,344),(517,357),(550,362),(585,372),(624,371),(655,361),(688,354)),
    "lower": ((382,357),(422,342),(452,340),(477,338),(506,343),(542,350),(568,360),(595,371),(630,379),(660,371),(687,382),(718,372)),
})
LEFT_HAND = ((92,387),(109,363),(143,342),(166,325),(184,326),(202,337),(198,352),
             (191,372),(172,388),(155,397),(149,395),(151,385),(123,406),(103,406),(91,403))
LEFT_PAPER = ((0,468),(74,407),(94,389),(127,370),(167,359),(201,361),(224,360),(248,352))


def fabric(key):
    img=Image.new("L",(768,512),255)
    draw=ImageDraw.Draw(img)
    edge=list(LEFT_PAPER)
    if key not in ("lay","pass"):
        edge.extend(((279,346),(296,339)) if key=="cross" else ((278,345),(305,339),(339,338),(367,348)))
    draw.polygon([*edge,*BOOK_EDGE[key],(768,440),(768,512),(0,512)],fill=0)
    draw.polygon(LEFT_HAND,fill=0)
    draw.polygon(HANDS[key],fill=0)
    draw.polygon([(341,25),(424,25),(424,55),(386,93),(341,54)],fill=0)
    return img.filter(ImageFilter.GaussianBlur(.65))


def padded(image):
    im=image.resize((512,342),Image.Resampling.LANCZOS)
    data=np.zeros((512,512,4),dtype=np.float32)
    data[85:427]=np.asarray(im.convert("RGBA"),dtype=np.float32)
    data[:,:,:3]*=data[:,:,3:4]/255.
    return data


def source(key,rest):
    if key=="rest":
        return rest
    drawing=Image.open(ART/(key+".png")).convert("RGBA").resize((768,512),Image.Resampling.LANCZOS)
    # Lock the binding, bookmark, collar and resting hand to the original registration.
    edit=Image.new("L",(768,512),0)
    ImageDraw.Draw(edit).polygon(((0,457),(67,431),(169,422),(225,397),(254,327),(283,286),
       (334,244),(365,219),(366,193),(448,191),(477,105),(768,108),(768,467),(0,467)),fill=255)
    return Image.composite(drawing,rest,edit.filter(ImageFilter.GaussianBlur(3)))


def matte_image(key):
    return padded(fabric(key).convert("RGBA"))


def materialize(pack,i,rgba,matte):
    rgba=rgba[85:427].copy()
    rgba[:,:,:3]*=255./np.maximum(1.,rgba[:,:,3:4])
    image=Image.fromarray(np.uint8((rgba+.5).clip(0,255)))
    out=BytesIO();image.save(out,"WEBP",quality=95,method=3)
    pack.writestr(f"{i:02d}.webp",out.getvalue())
    mask=Image.fromarray(np.uint8(matte[85:427,:,0].clip(0,255))).filter(ImageFilter.GaussianBlur(.24))
    out=BytesIO();mask.save(out,"PNG",optimize=True)
    pack.writestr(f"cloth-{i:02d}.png",out.getvalue())


def drawing_map(donor, other, amount):
    """Follow one painted grip between exposures without deforming her fingers.

    Paper and fabric change silhouettes when they fold in front of the hand. Only
    the small wrist motion between those drawings is continuous. Fade translation
    by distance to the wrist so the stationary flower sash, book and sleeve root
    stay put and the moving fingertips retain their shape.
    """
    yy,xx=np.indices((512,512),dtype=np.float32)
    grid=np.stack([xx,yy],axis=2)
    grip=np.asarray(GRIP[donor],dtype=np.float32)*(2/3)+[0.,85.]
    other_grip=np.asarray(GRIP[other],dtype=np.float32)*(2/3)+[0.,85.]
    travel=amount*(other_grip-grip).mean(axis=0)
    length=float(np.linalg.norm(travel))
    if length:
        travel *= 10.*np.tanh(length/10.)/length
    a,b=grip[0]+travel,grip[2]+travel
    edge=b-a
    along=np.clip(((grid-a)*edge).sum(axis=2)/max(float(edge@edge),1.),0.,1.)
    distance=np.linalg.norm(grid-(a+along[:,:,None]*edge),axis=2)
    u=np.clip((distance-17.)/55.,0.,1.)
    follow=1.-u*u*(3.-2.*u)
    return np.asarray(grid-travel*follow[:,:,None],dtype=np.float32)


def main():
    cv.setNumThreads(1)
    rest=Image.open(DEST/"reader.webp").convert("RGBA").resize((768,512),Image.Resampling.LANCZOS)
    drawings={name:padded(source(name,rest)) for name in set(TRACK)}
    mattes={name:matte_image(name) for name in set(TRACK)}
    clock=(0,3,8,12,19,27,33,39,45,51,54,60,64)
    with ZipFile(DEST/"page-turn.zip","w",compression=ZIP_STORED) as pack:
        materialize(pack,0,drawings["rest"],mattes["rest"])
        for n,(a,b) in enumerate(zip(TRACK,TRACK[1:])):
            for frame in range(clock[n]+1,clock[n+1]):
                t=(frame-clock[n])/(clock[n+1]-clock[n])
                donor=a if t<.5 else b
                other,amount=(b,t) if donor==a else (a,1.-t)
                uv=drawing_map(donor,other,amount)
                rgba=cv.remap(drawings[donor],uv,None,cv.INTER_LINEAR)
                mask=cv.remap(mattes[donor],uv,None,cv.INTER_LINEAR)
                materialize(pack,frame,rgba,mask)
            materialize(pack,clock[n+1],drawings[b],mattes[b])


if __name__=="__main__":
    main()
