"""Exercise the same native renderer as the desktop exe and capture its animation."""
import ctypes as ct
from pathlib import Path
from PIL import Image, ImageDraw

BUILD = Path(__file__).resolve().parents[1] / "build"
SIZE = (520,476)
scene = ct.CDLL(str(BUILD/"TTKScene.dll"))
scene.pet_pixels.restype = ct.c_void_p
scene.pet_step.argtypes = [ct.c_float]*3 + [ct.c_int]*3
scene.pet_init()

def capture(region=None):
    buffer=ct.string_at(scene.pet_pixels(), SIZE[0]*SIZE[1]*4)
    image=Image.frombytes("RGBA",SIZE,buffer,"raw","BGRA")
    canvas=Image.new("RGB",SIZE,"#f2ede4")
    canvas.paste(image,mask=image.getchannel("A"))
    if region:
        return canvas.crop(region)
    return canvas.resize((390,357),Image.Resampling.LANCZOS)

def head_center():
    points=[(x,y) for y in range(90,240,4) for x in range(140,365,4) if scene.pet_head_at(x,y)]
    return (sum(x for x,y in points)/len(points),sum(y for x,y in points)/len(points))

if __name__=="__main__":
    cx,cy=head_center()
    frames=[]
    actions={20:65,34:80,49:32,61:27,75:75}
    for i in range(194):
        x,y=-1000,-1000
        if 92<=i<116:
            x,y=cx+110-(i-92)*4.3,cy
        elif 116<=i<157:
            x,y=cx-22+abs((i-116)%22-11)*4,cy
        protect=166<=i<185
        scene.pet_step(1/24,x,y,0,int(protect),actions.get(i,0))
        frame=capture()
        if 92<=i<157:
            dx,dy=x*.75,y*.75
            ImageDraw.Draw(frame).polygon([(dx,dy),(dx+2,dy+13),(dx+5,dy+9),(dx+9,dy+13),(dx+11,dy+11),(dx+7,dy+7),(dx+13,dy+6)],fill="white",outline="#423c39")
        frames.append(frame)
        if i in (0,25,133,178):
            frame.save(BUILD/f"review-{i}.png")
    frames[0].save(BUILD/"TTK-Goat-3D-preview.gif",save_all=True,append_images=frames[1:],
        duration=[40 if i%6!=5 else 50 for i in range(len(frames))],loop=0,disposal=1)
    # Show the live shader and eyelids at native resolution on the stationary crop.
    scene.pet_init()
    portraits=[]
    for i in range(128):
        x,y=-1000,-1000
        if 8<=i<28:
            x,y=cx+110,cy-4
        elif 28<=i<53:
            x,y=cx-110,cy+4
        elif 82<=i<116:
            x,y=cx-20+abs((i-82)%20-10)*4,cy
        scene.pet_step(1/24,x,y,0,0,75 if i==55 else 0)
        portraits.append(capture((139,27,408,239)))
    portraits[0].save(BUILD/"TTK-Goat-eyes.gif",save_all=True,append_images=portraits[1:],
        duration=[50 if i%6==5 else 40 for i in range(len(portraits))],loop=0,disposal=1)
