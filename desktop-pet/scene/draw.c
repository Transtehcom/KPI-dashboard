#include "draw.h"
#include <string.h>
#include <stdlib.h>
#include "materials.h"

/* Orthographic cameras share one mesh. A depth pass from the key light gives
   the collar, muzzle and fingers contact shadows on the surfaces below. */
enum { MAX_TRI=90000, SH=512 };
typedef struct {float x,y,z,u,w,d,r,g,b,texX,texY,light;} P;
typedef struct {P a,b,c; unsigned char head,textured;} Tri;
static Tri tris[MAX_TRI];
static int count,headPart;
static Material material;

static Basis parent, eye, lightCam;
static V keyLight,fillLight,halfVector;
static uint32_t pixels[PET_W*PET_H],resolved[PET_W*PET_H],ground[PET_W*PET_H];
static float lumas[PET_W*PET_H];
static unsigned char ids[PET_W*PET_H];
static float depths[PET_W*PET_H], shadow[SH*SH];
static float sn[33],cs[33],latS[17],latC[17];
static const float scale=131;
static const V center={-.075f,1.235f,.23f};
static Basis camera(V dir){
    Basis b=identity(); b.front=unit(dir); b.right=unit(cross(v(0,1,0),b.front)); b.up=cross(b.front,b.right); return b;
}
void draw_init(void){
    eye=camera(v(.53f,.45f,1));keyLight=unit(v(-.58f,1,.85f));lightCam=camera(keyLight);
    fillLight=unit(v(.9f,.38f,-.5f)); halfVector=unit(add(eye.front,keyLight));
    for(int i=0;i<=32;i++){sn[i]=sinf(2*PI*i/32);cs[i]=cosf(2*PI*i/32);}
    for(int i=0;i<=16;i++){latS[i]=sinf(PI*i/16-PI/2);latC[i]=cosf(PI*i/16-PI/2);}
    for(int y=0;y<PET_H;y++)for(int x=0;x<PET_W;x++){
        V base=add(center,add(mul(eye.right,(x+.5f-PET_W*.5f)/scale),mul(eye.up,(PET_H*.5f-y-.5f)/scale)));
        V p=sub(base,mul(eye.front,base.y/eye.front.y));
        float sx=fmaxf(0,fabsf(p.x-.04f)-1.12f),sz=fmaxf(0,fabsf(p.z-.92f)-.39f);
        float baseShadow=expf(-65*(sx*sx+sz*sz));
        float seat=expf(-2.2f*p.x*p.x-3.2f*(p.z+.12f)*(p.z+.12f));
        unsigned a=(unsigned)(60*fmaxf(baseShadow,seat));
        ground[y*PET_W+x]=(a<<24)|((a/7)<<16)|((a/9)<<8)|(a/9);
    }
}
void begin_scene(void){count=0;set_parent(identity(),0);}
void set_parent(Basis b,int head){parent=b;headPart=head;}
void set_material(Material value){material=value;}
void set_eye_direction(float x,float y,float opening){
    irisX=x;irisY=y;pupilScale=opening;
}
static P project(Vertex a){
    V world=place(parent,a.p), n=direction(parent,a.n);
    V p=sub(world,center);
    float diff=fmaxf(0,dot(n,keyLight)),rim=fmaxf(0,dot(n,fillLight));
    float spec=fmaxf(0,dot(n,halfVector));spec*=spec;spec*=spec;spec*=spec;spec*=spec;
    float sky=.53f+.13f*n.y;
    unsigned col=a.color;
    P out=(P){PET_W*.5f+dot(p,eye.right)*scale,PET_H*.50f-dot(p,eye.up)*scale,dot(p,eye.front),
        SH*.5f+dot(p,lightCam.right)*124,SH*.5f-dot(p,lightCam.up)*124,dot(p,lightCam.front),
        ((col>>16)&255)*(sky+.48f*diff+.13f*rim)+22*spec,
        ((col>>8)&255)*(sky+.47f*diff+.20f*rim)+19*spec,
        (col&255)*(sky+.44f*diff+.27f*rim)+17*spec,a.u,a.v};
    if(material!=MAT_PLAIN){
        out.r=(col>>16)&255;out.g=(col>>8)&255;out.b=col&255;
        out.light=dot(n,keyLight);
    }
    return out;
}
static void emit(P a,P b,P c){if(count<MAX_TRI) tris[count++]=(Tri){a,b,c,headPart,material};}
void triangle(Vertex a,Vertex b,Vertex c){emit(project(a),project(b),project(c));}
void ellipsoid(V c,V r,unsigned color){
    P prev[33],row[33];
    int step=(r.x+r.y+r.z<.48f)?2:1;
    for(int j=0;j<=16;j+=step){
        for(int i=0;i<=32;i+=step){
            V n=v(cs[i]*latC[j],latS[j],sn[i]*latC[j]);
            V p=add(c,v(r.x*n.x,r.y*n.y,r.z*n.z));
            row[i]=project((Vertex){p,unit(v(n.x/r.x,n.y/r.y,n.z/r.z)),color,i/32.f,j/16.f});
            if(i && j){emit(prev[i-step],prev[i],row[i]);emit(prev[i-step],row[i],row[i-step]);}
        }
        memcpy(prev,row,sizeof row);
    }
}
void sweep(const V *p,const float *w,const float *d,int rings,int sides,unsigned color,float grooves){
    P prev[33],row[33];
    for(int j=0;j<rings;j++){
        V t=unit(sub(p[j+1<rings?j+1:j],p[j?j-1:j]));
        V ref=fabsf(t.z)>.94f?v(0,1,0):v(0,0,1);
        V h=unit(cross(t,ref)), f=unit(cross(h,t));
        int lo=j?j-1:j, hi=j+1<rings?j+1:j;
        float ds=fmaxf(.001f,length(sub(p[hi],p[lo])));
        for(int i=0;i<=sides;i++){
            int idx=32*i/sides;
            float ca=cs[idx],sa=sn[idx];
            V q=add(p[j],add(mul(h,ca*w[j]),mul(f,sa*d[j])));
            V n=unit(add(add(mul(h,ca/fmaxf(.005f,w[j])),mul(f,sa/fmaxf(.005f,d[j]))),
                mul(t,-(ca*ca*(w[hi]-w[lo])/fmaxf(.005f,w[j])+sa*sa*(d[hi]-d[lo])/fmaxf(.005f,d[j]))/ds)));
            float grain=grooves*(.5f+.5f*cosf(j*1.6f));
            unsigned tint=((unsigned)(((color>>16)&255)*(1-grain))<<16)|((unsigned)(((color>>8)&255)*(1-grain))<<8)|(unsigned)((color&255)*(1-grain));
            row[i]=project((Vertex){q,n,tint,(float)i/sides,(float)j/(rings-1)});
            if(i&&j){emit(prev[i-1],prev[i],row[i]);emit(prev[i-1],row[i],row[i-1]);}
        }
        memcpy(prev,row,(sides+1)*sizeof(P));
    }
}
void box(V c,V half,float bevel,unsigned color){
    // Rounded footprint with a rolled upper edge. Uniform top normals keep keycaps flat.
    P prev[17],row[17]; P top=project((Vertex){add(c,v(0,half.y,0)),v(0,1,0),color});
    float radius=fminf(half.z*.58f,bevel*2);
    for(int j=0;j<4;j++){
        float inset=j==3?bevel:j==0?bevel*.55f:0;
        float yy=j==0?-half.y:j==1?-half.y+bevel*.5f:j==2?half.y-bevel:half.y;
        for(int i=0;i<=16;i++){
            int k=i%16, corner=k/4;
            float a=(corner+(k%4)/3.f)*PI*.5f, co=cosf(a),si=sinf(a);
            float x=(corner==0||corner==3?1:-1)*(half.x-radius),z=(corner<2?1:-1)*(half.z-radius);
            V q=add(c,v(x+(radius-inset)*co,yy,z+(radius-inset)*si));
            V n=unit(v(co*(j==3?.12f:1),j==3?1:j==2?.4f:0,si*(j==3?.12f:1)));
            row[i]=project((Vertex){q,n,color});
            if(i&&j){emit(prev[i-1],prev[i],row[i]);emit(prev[i-1],row[i],row[i-1]);if(j==3)emit(top,row[i-1],row[i]);}
        }memcpy(prev,row,sizeof row);
    }
}
static void raster(const Tri *t,int pass){
    const P *a=&t->a,*b=&t->b,*c=&t->c;
    float ax=pass?a->x:a->u,ay=pass?a->y:a->w;
    float bx=pass?b->x:b->u,by=pass?b->y:b->w,cx=pass?c->x:c->u,cy=pass?c->y:c->w;
    int width=pass?PET_W:SH,height=pass?PET_H:SH;
    int x0=(int)fmaxf(0,ceilf(fminf(ax,fminf(bx,cx))-.5f)),x1=(int)fminf(width-1,floorf(fmaxf(ax,fmaxf(bx,cx))-.5f));
    int y0=(int)fmaxf(0,ceilf(fminf(ay,fminf(by,cy))-.5f)),y1=(int)fminf(height-1,floorf(fmaxf(ay,fmaxf(by,cy))-.5f));
    if(x1<x0||y1<y0)return;
    float det=(bx-ax)*(cy-ay)-(cx-ax)*(by-ay);
    if(fabsf(det)<.00001f)return;
    float du=(cy-ay)/det,dv=(ay-by)/det,eu=(ax-cx)/det,ev=(bx-ax)/det;
    float z=pass?a->z:a->d,dz=(pass?b->z:b->d)-z,ez=(pass?c->z:c->d)-z;
    float *buffer=pass?depths:shadow;
    for(int y=y0;y<=y1;y++){
        float u=(x0+.5f-ax)*du+(y+.5f-ay)*eu, w=(x0+.5f-ax)*dv+(y+.5f-ay)*ev;
        for(int x=x0;x<=x1;x++,u+=du,w+=dv){
            if(u<-.00001f||w<-.00001f||u+w>1.00001f)continue;
            int k=y*width+x; float depth=z+u*dz+w*ez;
            if(depth<=buffer[k])continue;
            buffer[k]=depth;if(!pass)continue;
            #define INTERP(f) (a->f+u*(b->f-a->f)+w*(c->f-a->f))
            int s=(int)INTERP(u), r=(int)INTERP(w);float shade=1;
            if(s>2&&r>2&&s<SH-3&&r<SH-3){
                float limit=INTERP(d)+.039f;int si=r*SH+s;
                int occluded=(shadow[si-2]>limit)+(shadow[si+2]>limit)+(shadow[si+2*SH]>limit)+(shadow[si-2*SH]>limit);
                shade-=occluded*.062f;
            }
            V color=v(INTERP(r),INTERP(g),INTERP(b));
            if(t->textured){
                V pigment=surfaceColor(t->textured,INTERP(texX),INTERP(texY));
                color=v(color.x*pigment.x/255,color.y*pigment.y/255,color.z*pigment.z/255);
                if(t->textured!=MAT_EYE){
                    // Threshold interpolated light per pixel to keep cel boundaries smooth across triangles.
                    float light=INTERP(light)-(1-shade)*1.45f;
                    V shadowInk=v(color.x*.69f+16,color.y*.59f+10,color.z*.75f+19);
                    V halfTone=v(color.x*.87f+7,color.y*.81f+4,color.z*.87f+8);
                    V lit=mix(halfTone,color,smooth((light-.26f)/.08f));
                    color=mix(shadowInk,lit,smooth((light+.22f)/.08f));
                    color=mix(color,v(255,235,196),.19f*smooth((light-.84f)/.07f));
                }
            }else{
                color=mul(color,shade);
            }
            int red=(int)clamp(color.x,0,255),green=(int)clamp(color.y,0,255),blue=(int)clamp(color.z,0,255);
            pixels[k]=0xff000000u|(red<<16)|(green<<8)|blue;ids[k]=t->head;
            #undef INTERP
        }
    }
}
typedef struct {float b,g,r,a;} RGBA;
static RGBA unpack(uint32_t c){
    return (RGBA){c&255,(c>>8)&255,(c>>16)&255,c>>24};
}
static RGBA blend(RGBA a,RGBA b,float t){
    return (RGBA){a.b+t*(b.b-a.b),a.g+t*(b.g-a.g),a.r+t*(b.r-a.r),a.a+t*(b.a-a.a)};
}
static RGBA sample(float x,float y){
    x=clamp(x,0,PET_W-1.001f);y=clamp(y,0,PET_H-1.001f);
    int i=(int)x,j=(int)y,index=j*PET_W+i;
    return blend(blend(unpack(pixels[index]),unpack(pixels[index+1]),x-i),
        blend(unpack(pixels[index+PET_W]),unpack(pixels[index+PET_W+1]),x-i),y-j);
}
static float luma(RGBA c){
    // Include coverage so the outline is detectable even next to transparent black.
    return .299f*c.r+.587f*c.g+.114f*c.b+.35f*c.a;
}
static void inkEdges(void){
    // Ink only foreground folds and the silhouette. Printed key legends keep their native line weight.
    for(int y=1;y<PET_H-1;y++)for(int x=1;x<PET_W-1;x++){
        int i=y*PET_W+x;
        if(depths[i]<-90)continue;
        float behind=fminf(fminf(depths[i-1],depths[i+1]),fminf(depths[i-PET_W],depths[i+PET_W]));
        float ink=.72f*smooth((depths[i]-behind-.083f)/.11f);
        if(ink==0)continue;
        RGBA c=unpack(pixels[i]);
        V edge=mix(v(c.r,c.g,c.b),v(100,54,67),ink);
        pixels[i]=0xff000000u|((unsigned)edge.x<<16)|((unsigned)edge.y<<8)|(unsigned)edge.z;
    }
}
static void antialias(void){
    memcpy(resolved,pixels,sizeof pixels);
    for(int i=0;i<PET_W*PET_H;i++)lumas[i]=luma(unpack(pixels[i]));
    for(int y=1;y<PET_H-1;y++)for(int x=1;x<PET_W-1;x++){
        int i=y*PET_W+x;
        float nw=lumas[i-PET_W-1],ne=lumas[i-PET_W+1],sw=lumas[i+PET_W-1],se=lumas[i+PET_W+1],m=lumas[i];
        float low=fminf(m,fminf(fminf(nw,ne),fminf(sw,se)));
        float high=fmaxf(m,fmaxf(fmaxf(nw,ne),fmaxf(sw,se)));
        if(high-low<fmaxf(5,high*.0833f))continue;
        float dx=sw+se-nw-ne,dy=nw+sw-ne-se;
        float reduce=fmaxf(1,(nw+ne+sw+se)*.0078125f);
        float inv=1/(fminf(fabsf(dx),fabsf(dy))+reduce);
        dx=clamp(dx*inv,-6,6);dy=clamp(dy*inv,-6,6);
        RGBA a=blend(sample(x-dx/6,y-dy/6),sample(x+dx/6,y+dy/6),.5f);
        RGBA ends=blend(sample(x-dx*.5f,y-dy*.5f),sample(x+dx*.5f,y+dy*.5f),.5f);
        RGBA b=blend(a,ends,.5f);float lum=luma(b);
        RGBA c=(lum<low||lum>high)?a:b;
        resolved[i]=((uint32_t)(c.a+.5f)<<24)|((uint32_t)(c.r+.5f)<<16)|
                    ((uint32_t)(c.g+.5f)<<8)|(uint32_t)(c.b+.5f);
    }
}
void finish_scene(void){
    memcpy(pixels,ground,sizeof pixels);memset(ids,0,sizeof ids);
    for(int i=0;i<PET_W*PET_H;i++)depths[i]=-100;
    for(int i=0;i<SH*SH;i++)shadow[i]=-100;
    for(int p=0;p<2;p++)for(int i=0;i<count;i++)raster(&tris[i],p);
    inkEdges();antialias();
}
const uint32_t *pet_pixels(void){return resolved;}
int pet_head_at(int x,int y){return x>=0&&y>=0&&x<PET_W&&y<PET_H&&ids[y*PET_W+x];}
