"""Bake shared transparent animation frames for the native desktop overlays."""
import io
import math
import re
import struct
import wave
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BUILD.mkdir(exist_ok=True)
S = 3
SIZE = (324, 246)
EDGE = "#612c34"
font_path = next((p for p in ("C:/Windows/Fonts/consolab.ttf",
                 "/System/Library/Fonts/Monaco.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf") if Path(p).exists()), None)
FONT = ImageFont.truetype(font_path, 6*S) if font_path else ImageFont.load_default(size=6*S)


def points(*vertices):
    return [(round(x*S), round(y*S)) for x, y in vertices]


def shape(d, vertices, fill, outline=None, width=1.6):
    coords = points(*vertices)
    if fill:
        d.polygon(coords, fill)
    if outline:
        d.line(coords + ([coords[0]] if fill else []), outline,
               width=max(1, round(width*S)), joint="curve")


def curve(d, start, segments, fill, outline=None, width=1.6):
    vertices = [start]
    for x1, y1, x2, y2, x3, y3 in segments:
        x, y = vertices[-1]
        for i in range(1, 21):
            t = i/20
            u = 1-t
            vertices.append((u**3*x + 3*u*u*t*x1 + 3*u*t*t*x2 + t**3*x3,
                             u**3*y + 3*u*u*t*y1 + 3*u*t*t*y2 + t**3*y3))
    shape(d, vertices, fill, outline, width)


def oval(d, box, fill, outline=None, width=1):
    d.ellipse(tuple(round(x*S) for x in box), fill, outline, round(width*S))


def rounded(d, box, radius, fill, outline=None):
    d.rounded_rectangle(tuple(round(x*S) for x in box), radius*S, fill, outline, S)


def goat(mode):
    im = Image.new("RGBA", (SIZE[0]*S, SIZE[1]*S))
    d = ImageDraw.Draw(im)
    # Tail with an amber centre and a flame-shaped tip.
    curve(d,(193,157),[(226,162,222,141,235,130),(234,139,240,143,245,129),
          (256,155,241,172,209,172)],"#dd4c35",EDGE)
    curve(d,(219,161),[(232,156,232,147,235,145),(236,150,240,150,243,143),
          (243,156,234,163,219,161)],"#ffba48")
    curve(d,(111,175),[(110,145,124,119,150,119),(181,111,205,127,213,155),
          (218,173,208,186,192,188),(165,193,127,189,111,175)],"#cd4433",EDGE,2.4)
    curve(d,(127,172),[(125,146,136,135,156,134),(176,135,187,154,184,179),
          (162,186,141,183,127,172)],"#f18248")
    # Ribbed ibex-like horns sweep outward and back from the crown.
    for mirror in (False, True):
        trans = lambda x: 320-x if mirror else x
        start = (trans(131),77)
        segs = [(trans(a),b,trans(c),e,trans(f),g) for a,b,c,e,f,g in [
            (103,69,101,43,112,24),(118,14,126,9,131,8),(119,26,118,45,129,52),
            (136,58,143,60,146,66),(145,73,137,77,131,77)]]
        curve(d,start,segs,"#ffc774",EDGE,2)
        for x,y,xx,yy in [(109,39,119,43),(108,49,121,52),(113,61,126,59),(121,70,133,65)]:
            shape(d,[(trans(x),y),(trans(xx),yy)],None,"#b87849",1.3)
    for side in (-1,1):
        X = lambda x: 160+side*x
        curve(d,(X(32),79),[(X(50),65,X(62),64,X(75),62),
              (X(72),80,X(63),92,X(45),98),(X(37),97,X(33),89,X(32),79)],"#e45c3d",EDGE,2)
        curve(d,(X(43),83),[(X(51),77,X(60),72,X(66),72),
              (X(59),82,X(53),87,X(46),89)],"#ffac88")
    curve(d,(119,81),[(123,63,143,56,161,58),(187,53,204,69,206,91),
          (210,111,196,135,178,142),(176,152,170,157,166,161),(166,154,162,151,161,149),
          (159,157,154,159,153,161),(155,150,146,147,139,142),(118,135,106,108,119,81)],
          "#e9633f",EDGE,2.5)
    curve(d,(118,101),[(123,113,132,116,140,111),(146,105,154,104,161,106),
          (173,102,181,114,186,115),(193,117,199,112,203,106),
          (199,126,185,139,172,141),(167,147,166,149,164,151),(162,147,159,145,156,144),
          (139,142,121,129,118,101)],"#ffd09b")
    curve(d,(130,72),[(140,66,141,59,142,52),(146,54,149,58,148,62),
          (159,55,164,45,162,35),(176,43,176,54,174,59),(181,58,184,53,186,50),
          (190,65,182,76,164,78),(165,75,166,71,165,68),(155,81,143,84,135,83),
          (140,77,139,74,140,73)],"#ff9b43",EDGE)
    curve(d,(149,69),[(160,62,165,55,165,48),(171,57,168,65,162,68),
          (163,64,161,65,160,65),(155,69,152,70,149,69)],"#ffe089")
    for x in (136,184):
        if mode in ("pet","blink","hide"):
            curve(d,(x-8,100),[(x-4,94,x+3,94,x+8,99)],None,EDGE,2.6)
        else:
            oval(d,(x-7,88,x+7,105),"#542c33")
            oval(d,(x-4,94,x+5,103),"#a8c882")
            rounded(d,(x-3,96,x+4,98),1,"#402b35")
            oval(d,(x-4,89,x,93),"#fff5d5")
        oval(d,(x-11,106,x-1,109),"#f18770")
    curve(d,(153,116),[(155,113,157,114,160,115),(165,113,167,114,167,116),
          (164,120,162,121,160,121),(157,121,155,119,153,116)],"#64333c")
    curve(d,(160,121),[(160,128,155,129,152,126)],None,EDGE,1.3)
    curve(d,(160,121),[(160,128,165,129,169,125)],None,EDGE,1.3)
    curve(d,(128,136),[(147,148,179,150,195,135),(193,142,191,145,189,147),
          (170,157,145,154,130,145)],"#4bbbb8",EDGE)
    oval(d,(154,145,168,159),"#f5e9d8",EDGE)
    for elem in LOGO:
        # Each SVG path may contain multiple disconnected subpaths.
        for sub in elem.attrib["d"].split("M")[1:]:
            nums = list(map(int,re.findall(r"\d+",sub)))
            shape(d,[(156.1+x*.0078,148.7+y*.0078) for x,y in zip(nums[::2],nums[1::2])],elem.attrib["fill"])
    return im


LOGO = ElementTree.parse(Path(__file__).with_name("ttk.svg")).getroot()
# Each physical key has a Windows virtual-key code and a Mac hardware key code.
# Rows use ANSI positions, independently of the user's input language.
ROWS = [
    ("Esc F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 F11 F12", [27,*range(112,124)], [53,122,120,99,118,96,97,98,100,101,109,103,111]),
    ("` 1 2 3 4 5 6 7 8 9 0 - = ⌫", [192,*range(49,58),48,189,187,8], [50,18,19,20,21,23,22,26,28,25,29,27,24,51]),
    ("Tab Q W E R T Y U I O P [ ] \\", [9,81,87,69,82,84,89,85,73,79,80,219,221,220], [48,12,13,14,15,17,16,32,34,31,35,33,30,42]),
    ("Caps A S D F G H J K L : ' Enter", [20,65,83,68,70,71,72,74,75,76,186,222,13], [57,0,1,2,3,5,4,38,40,37,41,39,36]),
    ("Shift Z X C V B N M , . / Shift ↑", [160,90,88,67,86,66,78,77,188,190,191,161,38], [56,6,7,8,9,11,45,46,43,47,44,60,126]),
    ("Ctrl ◆ Alt Space Alt ◆ Ctrl ← ↓ →", [162,91,164,32,165,92,163,37,40,39], [59,55,58,49,61,54,62,123,125,124])]


def keyboard(d, active):
    rounded(d,(24,168,300,241),9,"#31344e",EDGE)
    rounded(d,(24,166,300,236),9,"#575a75","#31344e")
    target = None
    for row,(labels,windows,mac) in enumerate(ROWS):
        keys = labels.split()
        assert len(keys)==len(windows)==len(mac)
        weights = [dict(Space=5.5, Shift=1.5, Enter=2, Caps=1.6).get(k,1) for k in keys]
        x,y = 31,170+row*10.4
        for key,vk,weight in zip(keys,windows,weights):
            w = 263*weight/sum(weights)
            special = key in ("Esc","Enter","Space")
            fill = "#ffc071" if vk==active else ("#9ed3c7" if special else "#efe7d5")
            rounded(d,(x,y,x+w-2,y+8.5),2,fill)
            d.text(((x+w/2-1)*S,(y+4.5)*S),key,fill="#423f51",font=FONT,anchor="mm")
            if vk==active:
                target=(x+w/2,y+4)
            x+=w
    return target


def leg(d, left, tip):
    x,y = tip
    base = 125 if left else 197
    sign = -1 if left else 1
    curve(d,(base-6,151),[(base-12,156,x-9,y-7,x-7,y),(x-4,y+6,x+6,y+5,x+7,y-1),
          (x+10,y-9,base+9,153,base+5,149)],"#ea723e",EDGE,1.7)
    curve(d,(x-7,y-3),[(x-3,y-1,x+2,y-2,x+7,y-4),(x+11,y+4,x+4,y+7,x,y+5),
          (x-7,y+8,x-9,y+3,x-7,y-3)],"#62414c",EDGE,1.4)
    shape(d,[(x+sign,y+5),(x,y+1)],None,"#a36b6a",1)


def frame(mode, vk=None):
    offset = {"breathe":-2,"pet":-3}.get(mode,0)
    im = Image.new("RGBA",(SIZE[0]*S,SIZE[1]*S))
    im.alpha_composite(BODIES.get(mode,BODIES["idle"]),(0,offset*S))
    d = ImageDraw.Draw(im)
    target = keyboard(d,vk)
    tips = [(114,173),(206,173)]
    if mode=="hide":
        tips=[(136,96),(184,96)]
    elif target:
        tips[int(target[0]>=162)] = target
    for i,tip in enumerate(tips):
        leg(d,i==0,tip)
    if mode=="pet":
        for x,y,k in [(218,66,1),(228,53,.6)]:
            curve(d,(x,y),[(x-10*k,y-7*k,x-8*k,y-15*k,x,y-10*k),
                  (x+8*k,y-15*k,x+10*k,y-7*k,x,y)],"#eb796b")
    return im.resize((486,369),Image.Resampling.LANCZOS)


BODIES = {m:goat(m) for m in ("idle","blink","hide","pet")}


def sound():
    buf=io.BytesIO()
    with wave.open(buf,"wb") as wav:
        wav.setparams((1,2,22050,0,"NONE",""))
        for i in range(17199):
            t=i/22050
            env=math.sin(math.pi*t/.78)**2
            phase=2*math.pi*(165*t+10*t*t)+.85*math.sin(2*math.pi*9*t)
            v=(math.sin(phase)+.35*math.sin(phase*2)+.18*math.sin(phase*3))*env
            wav.writeframesraw(struct.pack("<h",round(v*3900)))
    return buf.getvalue()


if __name__=="__main__":
    with zipfile.ZipFile(BUILD/"goat.zip","w",zipfile.ZIP_DEFLATED) as z:
        def save(name,img):
            buf=io.BytesIO()
            img.save(buf,"PNG")
            z.writestr(name+".png",buf.getvalue())

        for mode in ("idle","breathe","blink","hide","pet"):
            save(mode,frame(mode))
        codes=[]
        for _,windows,mac in ROWS:
            for vk,code in zip(windows,mac):
                save("k"+str(vk),frame("idle",vk))
                codes.append(f"{vk} {code}")
        z.writestr("keys.txt","\n".join(codes))
        z.writestr("voice.wav",sound())
