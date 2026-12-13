"""非 WinRT 环境的标准断面扫描图复读。仅返回带框待核参考值。"""
from pathlib import Path
import math
import re


def _render(path, region):
    import numpy as np
    import pymupdf
    with pymupdf.open(path) as doc:
        page = doc[0]
        w,h = page.rect.width,page.rect.height
        if w>2200 or h>1600 or w<=0 or h<=0:
            raise ValueError("超出标准断面图尺寸")
        box = [v*s for v,s in zip(region,(w,h,w,h))]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(4,4), clip=pymupdf.Rect(box),
                              colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width), (pix.x,pix.y)


def _read(images, recognizer):
    import cv2 as cv
    batch = []
    for image in images:
        x,y,w,h = cv.boundingRect((image<165).astype("uint8"))
        if w<3 or h<5:
            return []
        pad = 2 if h<26 else 7
        clip = cv.copyMakeBorder(image[y:y+h,x:x+w],pad,pad,7,7,cv.BORDER_CONSTANT,value=255)
        batch.append(cv.cvtColor(clip,cv.COLOR_GRAY2BGR))
    preds,_ = recognizer(batch)
    if len(preds)!=len(images):
        return []
    return [text.replace(" ","") for text,_ in preds]


def _source(path, origin, box, raw):
    name = Path(path).name
    return dict(file=name,rel=name,page=1,engine="rapid_onnx_grid",status="pending",raw=raw,
                bbox=[(v+n)/4 for v,n in zip(box,origin*2)])


def wall(path,recognizer):
    import cv2 as cv
    import numpy as np
    im,origin = _render(path,(.5,0,1,.4))
    mask = cv.threshold(im,185,255,cv.THRESH_BINARY_INV)[1]
    lines = np.zeros_like(mask)
    for size in ((im.shape[1]//5,1),(1,im.shape[0]//6)):
        lines |= cv.morphologyEx(mask,cv.MORPH_OPEN,cv.getStructuringElement(cv.MORPH_RECT,size))
    free = 255-cv.dilate(lines,np.ones((5,5),np.uint8))
    rows = {}
    for x,y,w,h,a in sorted(cv.connectedComponentsWithStats(free,connectivity=4)[2][1:].tolist()):
        if w>85 and 38<h<105 and a>.95*w*h:
            rows.setdefault(y,[]).append((x,y,w,h))
    grid = [rows[y] for y in sorted(rows) if len(rows[y])>=5]
    if len(grid)!=8 or len({len(row) for row in grid})!=1:
        return {}
    if any(abs(a[0]-b[0])>3 for row in grid for a,b in zip(row,grid[0])):
        return {}
    selected = [grid[i] for i in (0,1,2,3,7)]
    cuts = [im[y:y+h,x:x+w] for row in selected for x,y,w,h in row]
    cols = len(grid[0])
    unit = cuts[-cols]
    glyphs = cv.connectedComponentsWithStats((unit<165).astype("uint8"))[2][1:]
    supers = [(x,y,w,h) for x,y,w,h,a in glyphs.tolist()
              if x>unit.shape[1]*.5 and y<unit.shape[0]*.2 and h<unit.shape[0]*.48 and a>15]
    if len(supers)!=1:
        return {}
    x,y,w,h = supers[0]
    texts = _read(cuts+[unit[y:y+h,x:x+w]],recognizer)
    if not texts or texts[-1]!="3":
        return {}
    values = [texts[i:i+cols] for i in range(0,len(cuts),cols)]
    if [r[0].lower() for r in values[:4]]!=["墙高h","后趾高h1","前趾高h2","底宽b"]:
        return {}
    if not re.fullmatch(r"体积m[~³3]?/m",values[4][0]):
        return {}
    out = {}
    for i in range(1,cols):
        raw = [row[i] for row in values]
        if not all(re.fullmatch(r"\d{1,2}\.\d{1,3}",v) for v in raw):
            return {}
        height,h1,h2,b,volume = map(float,raw)
        if (not (.8<=height<=8 and .2<=h1<=2.5 and .2<=h2<=2.5 and .4<=b<=6 and .5<=volume<=25)
            or height in out or (out and (height>=min(out) or volume>=out[min(out)]["body_m3_per_m"]))):
            return {}
        x,y,w,_ = grid[0][i]
        _,bottom,_,h = grid[-1][i]
        out[height] = dict(_source(path,origin,(x,y,x+w,bottom+h),raw),height_m=height,
                           excav_m3_per_m=round(b*(h1+h2)/2,3),body_m3_per_m=volume,
                           b_m=b,h1_m=h1,h2_m=h2,unit_reading=[values[4][0],texts[-1]])
    return out


def ditch(path,recognizer):
    import cv2 as cv
    im,origin = _render(path,(.27,.17,.72,.49))
    stats = cv.connectedComponentsWithStats((im<165).astype("uint8"))[2][1:]
    bands = {}
    for x,y,w,h,a in sorted(stats.tolist(),key=lambda c:c[1]):
        if not (24<h<50 and 4<w<37 and a>20):
            continue
        band = next((j for j in bands if abs(j-y)<5),y)
        bands.setdefault(band,[]).append((x,y,w,h))
    boxes = []
    for line in bands.values():
        groups = []
        for x,y,w,h in sorted(line):
            if not groups or x-groups[-1][2]>10:
                groups.append([x,y,x+w,y+h])
            else:
                prev = groups[-1]
                prev[1:] = min(y,prev[1]),x+w,max(y+h,prev[3])
        boxes.extend(groups)
    if not 5<=len(boxes)<=45:
        return None
    labels = _read([im[y:Y,x:X] for x,y,X,Y in boxes],recognizer)
    dims = [(b[0],b[1],int(text)) for b,text in zip(boxes,labels) if re.fullmatch(r"\d{2,4}",text)]
    if len(dims)!=5 or not any("砂浆" in s for s in labels) or not any("M10" in s for s in labels):
        return None
    left,bot,right,depth,lining = dims
    if (left[2]!=right[2] or abs(left[1]-right[1])>6 or abs(left[1]-bot[1])>6
        or not depth[0]<lining[0]<left[0]<bot[0]<right[0] or not right[1]+40<depth[1]<lining[1]
        or not (50<=left[2]<=400 and 200<=bot[2]<=1200 and 250<=depth[2]<=1200 and 30<=lining[2]<=200)):
        return None
    s,b,_,d,t = (v/1000 for x,y,v in dims)
    return dict(_source(path,origin,(0,0,im.shape[1],im.shape[0]),labels),
                top_m=round(b+2*s,3),bot_m=b,depth_m=d,lining_m=t,
                excav_m3_per_m=round((b+s)*d,3),body_m3_per_m=round((b+2*math.hypot(s,d))*t,3))
