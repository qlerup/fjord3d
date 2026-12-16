"""Build the illustrative process comparisons with Pillow (no printer data)."""
from pathlib import Path
from math import hypot
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "static" / "process-previews"
BLUE, MINT, GOLD = "#589be3", "#48d8c0", "#ff9961"
NAMES = "height walls density width support gap brim order top bottom seam speed tower".split()


def panel(name, right, t):
    image = Image.new("RGB", (280, 256), "#101a29")
    d = ImageDraw.Draw(image)
    for x in range(20, 280, 24):
        for y in range(18, 230, 24):
            d.point((x, y), "#394b60")
    paths = []

    def add(points, width=9, color=BLUE, rate=1):
        paths.append((points, width, color, rate))

    def layer(i, x=44, end=236, h=12, color=BLUE, rate=1):
        y = 224 - h * (i + .5)
        points = [(x, y), (end, y)]
        add(points[::-1] if i % 2 else points, h-1, color, rate)

    def box(inset, color):
        a, b = 40+inset, 240-inset
        c, e = 68+inset, 218-inset
        add([(a,c),(b,c),(b,e),(a,e),(a,c)], 10, color)

    d.rounded_rectangle((20,225,260,233), 4, "#52677e")
    d.line((27,225,253,225), "#a6bad1", 2)
    if name == "height":
        for i in range(5 if right else 10):
            layer(i, h=24 if right else 12)
    elif name in ("walls", "order"):
        indices = [0] if name == "walls" and not right else [0,1,2]
        if name == "order" and not right:
            indices.reverse()
        for i in indices:
            box(i*12, MINT if i == 0 else BLUE)
    elif name in ("density", "width"):
        if name == "density":
            box(0, MINT)
        for i, y in enumerate(range(78,215, (15 if right else 40) if name == "density" else 23)):
            points = [(49,y),(231,y)]
            add(points[::-1] if i%2 else points, 18 if right and name == "width" else 8)
    elif name in ("support", "gap"):
        for i in range(9):
            layer(i,42,110)
            if (right or name == "gap") and i < (7 if name == "gap" and right else 9):
                layer(i,130,228,color=MINT)
        add([(42,110),(105,110),(165,125 if name == "support" and not right else 110),
             (228,150 if name == "support" and not right else 110)], 11, GOLD)
    elif name == "brim":
        for start,end in [(24 if right else 73,93),(187,256 if right else 207)]:
            add([(start,218),(end,218)],11,MINT)
        for i in range(8):
            layer(i,102,178)
    elif name in ("top","bottom"):
        for i in range(10):
            if (i if name == "bottom" else 9-i) < (3 if right else 1):
                layer(i,color=MINT)
            else:
                for x in (45,108,171,234):
                    layer(i,x,x+3)
    elif name == "seam":
        for i in range(10):
            points = [(211,218-12*i),(105-i*7,218-12*i)]
            if not right:
                points.reverse()
            add(points,11)
            x,y = points[0]
            add([(x,y),(x+1,y)],10,GOLD)
    elif name == "speed":
        for i in range(8):
            rate = 1.6-i*.15 if right else 1.6 if i<4 else .55
            layer(i,rate=rate,color=(72, round(96+70*rate),222))
    elif name == "tower":
        for i in range(10):
            if not right or i in (0,1,5,9):
                layer([0,1,5,9].index(i) if right else i, 35,88,color=MINT)
            layer(i,131,246,color=BLUE if i<5 else GOLD if i<9 else BLUE)

    # Move along actual line segments. Short lifts between separate paths leave no plastic.
    segments = []
    pos = paths[0][0][0]
    for points, width, color, rate in paths:
        if name == "tower" and abs(points[0][1]-pos[1]) > 12:
            # Move vertically in the gap between tower and model.
            for corner in [(109,pos[1]),(109,points[0][1])]:
                distance = hypot(corner[0]-pos[0],corner[1]-pos[1])
                segments.append((pos,corner,width,None,distance/2))
                pos = corner
        for index, point in enumerate(points):
            length = hypot(point[0]-pos[0],point[1]-pos[1])
            if length:
                segments.append((pos,point,width,color if index else None,length/(rate if index else 3)))
            pos = point
    duration = sum(s[-1] for s in segments)
    if name in ("height","walls","density"):
        duration = {"height":2060,"walls":2050,"density":2700}[name]
    elapsed = t*duration
    for (a,b),(x,y),w,color,seconds in segments:
        f = min(1,elapsed/seconds)
        u,v = a+(x-a)*f,b+(y-b)*f
        if color:
            d.line((a,b,u,v),color,w)
            for cx,cy in [(a,b),(u,v)]:
                r = w//2
                d.ellipse((cx-r,cy-r,cx+r,cy+r),color)
            if b == y and abs(u-a)>5:
                d.line((a,b-w//4,u,v-w//4),"#ffffff",1)
        elapsed -= seconds
        if elapsed <= 0:
            break
    # In plan views the tip tracks the centreline. In section it touches the bead.
    if name not in ("walls","order","density","width"):
        v -= w/2
    v -= min(18,max(0,elapsed/3))
    d.rounded_rectangle((u-19,v-55,u+19,v-29),4,"#9aaabd")
    for dy in (50,43,36):
        d.line((u-18,v-dy,u+18,v-dy),"#53667e",3)
    d.polygon([(u-18,v-22),(u+18,v-22),(u+5,v-1),(u-5,v-1)],"#d78b35")
    d.polygon([(u-12,v-22),(u,v-22),(u-2,v-2),(u-5,v-2)],"#ffe29a")
    d.rounded_rectangle((u-23,v-31,u+23,v-18),3,"#f0aa47")
    d.rectangle((u-13,v-30,u+5,v-19),"#ffda82")
    d.line((u-5,v-1,u+5,v-1),"#fff2bf",3)
    return image


def render(name):
    frames = []
    for i in range(64):
        frame = Image.new("RGB",(560,256))
        for side in range(2):
            frame.paste(panel(name,side,i/63),(280*side,0))
        ImageDraw.Draw(frame).line((280,14,280,240),"#334258",2)
        frames.append(frame)
    frames[0].save(OUT / (name+".webp"),save_all=True,append_images=frames[1:],
                   duration=[75]*63+[1100],loop=0,lossless=True,method=2)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name in NAMES:
        render(name)
