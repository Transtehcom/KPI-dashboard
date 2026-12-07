#include "draw.h"
#include <string.h>

typedef struct {int vk; float x,z,width; uint32_t glyph[12];} Key;
typedef struct {int x,y; unsigned rgb;} Dot;
#include "layout.h"
#define N(a) ((int)(sizeof(a)/sizeof((a)[0])))
enum { COAT=0xd65332, RUST=0xae3928, CREAM=0xffcf98, GOLD=0xf5bd6a, HOOF=0x543946, TEAL=0x40b6ab };
typedef struct { V foot,velocity,start; const Key *key,*pending; float age; } Arm;
static struct {
    float time,yaw,pitch,roll,lean,affection,cover,cursorX,cursorY,stroke,contactTime,cooldown;
    float gazeX,gazeY,pupil,blinkStart,headAimYaw,headAimPitch;
    unsigned blinkNumber;
    int wasOnHead, active;
    Arm arms[2];
} pet;
static Basis head,torso;
static float breath;
static V home(int side){return v(side*.45f,.40f,.60f);}
static Basis attach(Basis root,V center,float yaw,float pitch,float roll){
    Basis b; b.origin=place(root,center);
    b.right=direction(root,rot(v(1,0,0),yaw,pitch,roll));
    b.up=direction(root,rot(v(0,1,0),yaw,pitch,roll));
    b.front=direction(root,rot(v(0,0,1),yaw,pitch,roll));return b;
}
static void blob(float x,float y,float z,float w,float h,float d,unsigned c){ellipsoid(v(x,y,z),v(w,h,d),c);}
static V bezier(V a,V b,V c,V d,float t){
    return mix(mix(mix(a,b,t),mix(b,c,t),t),mix(mix(b,c,t),mix(c,d,t),t),t);
}
static void lock(V a,V b,V c,V d,float w,float thick,unsigned color){
    V p[13];float widths[13],depths[13];
    for(int i=0;i<13;i++){float t=i/12.f; p[i]=bezier(a,b,c,d,t);
        float r=.008f+powf(fmaxf(0,sinf(PI*t)),.7f)*(1.27f-.62f*t);
        widths[i]=w*r;depths[i]=thick*r;
    }sweep(p,widths,depths,13,16,color,0);
}
static void horn(int side){
    V p[43];float w[43],d[43];
    for(int i=0;i<43;i++){
        float t=i/42.f, ridge=1+.043f*cosf(t*PI*19);
        p[i]=bezier(v(side*.31f,.83f,-.045f),v(side*.34f,1.07f,-.065f),
                    v(side*.57f,1.24f,-.22f),v(side*.46f,1.22f,-.36f),t);
        w[i]=.157f*powf(1-t,.72f)*ridge+.002f;d[i]=w[i]*.84f;
    }
    set_material(MAT_HORN);
    sweep(p,w,d,43,32,0xffffff,.025f);
    set_material(MAT_COAT);
}
static void ear(int side){
    float flick=.017f*sinf(pet.time*2.7f+side)+pet.affection*.055f;
    V a=v(side*.47f,.66f,0),b=v(side*.65f,.73f,.02f),c=v(side*.81f,.46f,.04f),d=v(side*.95f,.48f+flick,.065f);
    lock(a,b,c,d,.143f,.084f,COAT);
    lock(v(side*.49f,.565f,.064f),v(side*.64f,.65f,.113f),v(side*.77f,.51f,.11f),v(side*.90f,.50f+flick,.087f),.083f,.028f,0xeea18a);
}
/* Elliptical sections form the continuous velvet head. The shorter muzzle and
   cheeks project out of it. The material moves with this surface in all poses. */
static V headPoint(float angle,float lat){
    float h=sinf(lat),ring=cosf(lat),front=cosf(angle),side=sinf(angle);
    float x=.625f*ring*side*(1-.065f*h),y=.493f+.520f*h;
    float z=.015f+.477f*ring*front;
    if(front>0){
        float snout=expf(-x*x/.052f-(y-.300f)*(y-.300f)/.042f);
        float cheek=expf(-powf(fabsf(x)-.30f,2)/.027f-(y-.32f)*(y-.32f)/.034f);
        z+=front*front*(.123f*snout+.047f*cheek);
    }
    return v(x,y,z);
}
static void drawEye(int side,float closed){
    Basis socket=attach(head,v(side*.259f,.503f,.476f),side*.43f,-.03f,side*.045f);
    set_parent(socket,1);
    enum { COLS=24, ROWS=10 };
    Vertex mesh[ROWS+1][COLS+1];
    V lashes[COLS+1];
    float thickness[COLS+1];
    set_material(MAT_EYE);
    for(int col=0;col<=COLS;col++){
        float x=2.f*col/COLS-1;
        float arch=sqrtf(fmaxf(0,1-x*x));
        float smile=.18f*(1-x*x)-.12f;
        float lower=-.86f*arch+(smile+.86f*arch)*closed;
        float upper=.86f*arch+(smile-.86f*arch)*closed;
        for(int row=0;row<=ROWS;row++){
            float y=lower+(upper-lower)*row/ROWS;
            float dome=fmaxf(0,1-x*x-y*y);
            V point=v(.135f*x,.122f*y+side*.009f*x,.012f+.040f*dome-.013f*x*x);
            V normal=unit(v(.83f*x,.64f*y,1));
            mesh[row][col]=(Vertex){point,normal,0xffffff,x,y};
            if(row&&col){
                triangle(mesh[row-1][col-1],mesh[row-1][col],mesh[row][col]);
                triangle(mesh[row-1][col-1],mesh[row][col],mesh[row][col-1]);
            }
        }
        lashes[col]=mesh[ROWS][col].p;
        lashes[col].z+=.002f;
        thickness[col]=.001f+.006f*arch;
    }
    set_material(MAT_PLAIN);
    sweep(lashes,thickness,thickness,COLS+1,8,0x593746,0);
    set_parent(head,1);
}
static void winterCap(void){
    // Fit the turned-up cuff around the crown, with the horns emerging behind it.
    Basis cap=attach(head,v(-.015f,.895f,.057f),.10f,-.04f,-.105f);
    set_parent(cap,1);
    set_material(MAT_COAT);
    V fold[]={v(0,0,0),v(0,.075f,0),v(-.025f,.17f,-.014f),
              v(-.018f,.26f,-.02f),v(.034f,.352f,-.015f),v(.122f,.408f,0),
              v(.225f,.413f,.024f),v(.304f,.379f,.06f),v(.363f,.311f,.088f),
              v(.385f,.231f,.111f)};
    float width[]={.385f,.39f,.342f,.283f,.202f,.139f,.096f,.074f,.046f,.008f};
    float depth[]={.335f,.338f,.306f,.25f,.18f,.128f,.090f,.066f,.041f,.008f};
    sweep(fold,width,depth,N(fold),32,0xc93241,.014f);
    V cuff[]={v(0,-.045f,.004f),v(0,-.038f,.004f),v(0,-.012f,.004f),
              v(0,.047f,.004f),v(0,.075f,.004f),v(0,.083f,.004f)};
    float cw[]={.389f,.423f,.439f,.437f,.417f,.391f};
    float cd[]={.344f,.367f,.381f,.378f,.361f,.342f};
    sweep(cuff,cw,cd,N(cuff),32,0xffefd8,.009f);
    blob(.39f,.207f,.116f,.108f,.113f,.102f,0xfff0d8);
    set_parent(head,1);
}
static void face(float closed){
    set_parent(head,1);
    horn(-1);horn(1);ear(-1);ear(1);
    enum { SLICES=72, RINGS=40 };
    static Vertex mesh[RINGS+1][SLICES+1];
    static int shaped;
    if(!shaped){
        for(int j=0;j<=RINGS;j++)for(int i=0;i<=SLICES;i++){
            float a=2*PI*i/SLICES-PI,b=PI*j/RINGS-PI*.5f;
            V p=headPoint(a,b),u=sub(headPoint(a+.003f,b),headPoint(a-.003f,b));
            V t=sub(headPoint(a,b+.003f),headPoint(a,b-.003f));
            V n=j==0?v(0,-1,0):j==RINGS?v(0,1,0):unit(cross(u,t));
            mesh[j][i]=(Vertex){p,n,0xffffff,.5f+a/2.95f,(1.018f-p.y)/1.045f};
        }
        shaped=1;
    }
    set_material(MAT_FACE);
    for(int j=1;j<=RINGS;j++)for(int i=1;i<=SLICES;i++){
        triangle(mesh[j-1][i-1],mesh[j-1][i],mesh[j][i]);
        triangle(mesh[j-1][i-1],mesh[j][i],mesh[j][i-1]);
    }
    set_eye_direction(pet.gazeX,pet.gazeY,pet.pupil);
    drawEye(-1,closed);drawEye(1,closed);
    blob(0,.325f,.607f,.087f,.049f,.035f,0x6a3b37);
    for(int s=-1;s<=1;s+=2){
        lock(v(0,.287f,.608f),v(s*.012f,.254f,.61f),v(s*.050f,.249f,.605f),v(s*.072f,.266f,.589f),.007f,.006f,0x955445);
    }
    lock(v(-.018f,.096f,.248f),v(-.035f,.045f,.243f),v(-.022f,-.008f,.221f),v(-.010f,-.058f,.209f),.054f,.044f,0xf5bd82);
    winterCap();
}
static void quad(V a,V b,V c,V d,V n,unsigned col){
    Vertex va={a,n,col},vc={c,n,col};triangle(va,(Vertex){b,n,col},vc);triangle(va,vc,(Vertex){d,n,col});
}
static void collar(void){
    // All rings and hardware are in the same neck coordinate system.
    Basis neck=attach(torso,v(0,1.21f,.015f),0,.09f,0);
    set_parent(neck,0);
    blob(0,0,0,.325f,.30f,.294f,0xd25a36);
    V p[]={v(0,.005f,0),v(0,.012f,0),v(0,.035f,0),v(0,.106f,0),v(0,.123f,0)};
    float w[]={.327f,.344f,.349f,.345f,.335f},d[]={.301f,.313f,.320f,.316f,.308f};
    set_material(MAT_BAND);
    sweep(p,w,d,N(p),32,TEAL,0);
    set_material(MAT_PLAIN);
    Basis badge=attach(neck,v(.208f,.029f,.271f),.62f,0,-.07f);
    set_parent(badge,0);
    blob(0,.022f,.008f,.029f,.04f,.018f,GOLD);
    blob(0,-.071f,.024f,.103f,.099f,.027f,0xcf9453);
    blob(0,-.069f,.039f,.088f,.085f,.027f,0xffeaca);
    for(int i=0;i<N(logo);i++){
        float x=(logo[i].x-13.5f)*.0046f,y=-(logo[i].y-9)*.0046f-.068f,z=.068f;
        quad(v(x,y,z),v(x+.0047f,y,z),v(x+.0047f,y+.0047f,z),v(x,y+.0047f,z),v(0,0,1),logo[i].rgb);
    }
}
static void body(void){
    set_parent(torso,0);
    set_material(MAT_COAT);
    blob(0,.72f,-.16f,.477f,.625f,.44f,RUST);
    set_material(MAT_CHEST);
    blob(0,.82f,.01f,.423f,.48f,.338f,0xffffff);
    for(int s=-1;s<=1;s+=2){
        set_material(MAT_COAT);
        blob(s*.35f,.38f,-.13f,.255f,.285f,.31f,COAT);
        set_material(MAT_PLAIN);
        blob(s*.36f,.157f,.06f,.183f,.125f,.195f,HOOF);
    }
    set_material(MAT_COAT);
    float sw=.07f*sinf(pet.time*3);
    lock(v(.35f,.55f,-.27f),v(.63f,.50f,-.45f),v(.70f,.75f,-.57f+sw),v(.71f,.89f,-.62f+sw),.115f,.12f,0xe26134);
    lock(v(.54f,.56f,-.38f),v(.72f,.65f,-.46f),v(.69f,.83f,-.52f+sw),v(.75f,.90f,-.54f+sw),.07f,.08f,0xffa747);
    collar();
}
static float depression(const Key *key){
    for(int i=0;i<2;i++)if(pet.arms[i].key==key){
        V d=sub(pet.arms[i].foot,v(key->x,.28f,key->z));
        return smooth(1-length(d)/.145f)*.031f;
    }
    return 0;
}
static void keyboard(void){
    set_parent(identity(),0);
    box(v(0,.088f,.952f),v(1.195f,.084f,.452f),.039f,0x374458);
    box(v(0,.151f,.952f),v(1.179f,.05f,.441f),.022f,0x647074);
    for(int i=0;i<N(keys);i++){
        const Key *k=&keys[i];float push=depression(k), y=.228f-push;
        unsigned col=push>.009f?0xf9aa56:(k->vk==27||k->vk==13||k->vk==32)?0x72bab0:0xe9dcc9;
        box(v(k->x,y,k->z),v(k->width*.5f-.008f,.03f,.062f),.011f,col);
        // Glyphs are printed on the horizontal top faces, reading from the goat's seat.
        for(int j=0;j<12;j++){
            uint32_t bits=k->glyph[j];
            for(int bit=0;bits;bit++,bits>>=1)if(bits&1){
                int first=bit;while(bits&2){bits>>=1;bit++;}
                float pixel=fminf(.0051f,(k->width-.028f)/25);
                float left=k->x-(first-15.5f)*pixel,right=k->x-(bit-14.5f)*pixel;
                float z=k->z+(5.5f-j)*.0053f,top=y+.0306f;
                quad(v(left,top,z),v(right,top,z),v(right,top,z-.0054f),v(left,top,z-.0054f),v(0,1,0),0x526167);
            }
        }
    }
}
static V shoulder(int s){return place(torso,v(s*.345f,1.008f,.085f));}
static void foreleg(int i){
    int s=i?1:-1; V a=shoulder(s),tip=pet.arms[i].foot,axis=unit(sub(tip,a));
    // Two rigid bone lengths; the elbow folds out and behind the wrist.
    float l1=.72f,l2=.755f,dist=clamp(length(sub(tip,a)),.13f,l1+l2-.001f);
    tip=add(a,mul(axis,dist));
    V pole=v(s*.38f,-.56f,-.72f);pole=unit(sub(pole,mul(axis,dot(axis,pole))));
    float along=(l1*l1-l2*l2+dist*dist)/(2*dist);
    V elbow=add(add(a,mul(axis,along)),mul(pole,sqrtf(fmaxf(0,l1*l1-along*along))));
    V before=mix(a,elbow,.77f),after=mix(elbow,tip,.23f);
    V p[]={a,mix(a,elbow,.28f),before,bezier(before,elbow,elbow,after,.28f),
           bezier(before,elbow,elbow,after,.5f),bezier(before,elbow,elbow,after,.72f),
           after,mix(elbow,tip,.65f),mix(elbow,tip,.87f),tip};
    float w[]={.105f,.134f,.112f,.110f,.107f,.106f,.102f,.087f,.076f,.068f};
    float d[]={.114f,.127f,.108f,.105f,.104f,.103f,.099f,.085f,.074f,.064f};
    set_parent(identity(),0);set_material(MAT_COAT);sweep(p,w,d,N(p),16,0xdb6942,0);
    set_material(MAT_PLAIN);
    Basis hoof=attach(identity(),tip,0,-.18f+pet.cover*.45f,-s*.035f);set_parent(hoof,0);
    for(int j=-1;j<=1;j+=2)blob(j*.042f,.018f,.012f,.056f,.077f,.087f,HOOF);
    set_parent(identity(),0);
}
static void paint(void){
    begin_scene();body();keyboard();
    float phase=pet.time-pet.blinkStart;
    float blink=smooth(phase/.093f)*(1-smooth((phase-.12f)/.168f));
    face(fmaxf(blink,fmaxf(pet.affection*.96f,pet.cover)));
    foreleg(0);foreleg(1);finish_scene();
}
static void makeHead(void){
    breath=.012f*sinf(pet.time*2.25f);
    torso=attach(identity(),v(0,breath,0),0,pet.lean,0);
    head=attach(torso,v(0,1.326f,.027f),pet.yaw,pet.pitch,pet.roll);
}
void pet_init(void){
    memset(&pet,0,sizeof pet);draw_init();pet.pitch=-.14f;pet.yaw=.32f;
    pet.pupil=.65f;pet.blinkStart=2.7f;
    pet.headAimYaw=pet.yaw;pet.headAimPitch=pet.pitch;
    for(int i=0;i<2;i++){pet.arms[i].foot=home(i?1:-1);pet.arms[i].age=2;}
    makeHead();paint();
}
int pet_active_key(void){return pet.active;}
static void strike(Arm *arm,const Key *key){
    arm->key=key;arm->age=0;arm->start=arm->foot;arm->pending=NULL;
}
static int advance(float dt,float x,float y,int dragging,int shield,int key){
    dt=clamp(dt,.001f,.06f);pet.time+=dt;
    int touch=!dragging&&!shield&&pet_head_at((int)x,(int)y);
    float dx=x-pet.cursorX,dy=y-pet.cursorY,travel=hypotf(dx,dy);
    int sound=0;
    pet.cooldown=fmaxf(0,pet.cooldown-dt);
    if(touch&&pet.wasOnHead&&travel<1100*dt+3&&travel>.45f){
        pet.stroke+=travel;pet.contactTime+=dt;
        if(pet.stroke>=52 && pet.contactTime>=.21f){
            pet.affection=fminf(1,pet.affection+dt*4.8f);
            if(pet.cooldown==0){sound=1;pet.cooldown=1.5f;}
        }
    }else if(!touch||travel>1100*dt+3){
        pet.stroke=0;pet.contactTime=0;
    }else{
        pet.stroke=fmaxf(0,pet.stroke-65*dt);
        pet.contactTime=fmaxf(0,pet.contactTime-dt*.8f);
    }
    pet.wasOnHead=touch;pet.cursorX=x;pet.cursorY=y;
    pet.affection=fmaxf(0,pet.affection-dt*.62f);
    pet.cover+=(shield-pet.cover)*(1-expf(-dt*12));
    if(shield){pet.active=0;for(int i=0;i<2;i++){pet.arms[i].key=NULL;pet.arms[i].pending=NULL;pet.arms[i].age=2;}}
    else if(key)for(int j=0;j<N(keys);j++)if(keys[j].vk==key){
        Arm *a=&pet.arms[keys[j].x>=0];
        if(a->key&&a->age<.24f)a->pending=&keys[j];else strike(a,&keys[j]);
        pet.active=key;break;
    }
    for(int i=0;i<2;i++)if(pet.arms[i].pending&&pet.arms[i].age>=.24f)strike(&pet.arms[i],pet.arms[i].pending);
    float nearby=dragging?0:smooth(1-hypotf((x-255)/410,(y-180)/340));
    float yaw=.32f+.05f*sinf(pet.time*.78f)+nearby*clamp((x-240)/168,-1,1)*.52f;
    float pitch=-.14f+nearby*clamp((y-173)/225,-1,1)*.23f;
    float gazeX=nearby*clamp((x-255)/102,-1,1)*.42f+.04f*sinf(pet.time*.91f);
    float gazeY=nearby*clamp((173-y)/100,-1,1)*.32f;
    Arm *latest=pet.arms[0].age<pet.arms[1].age?&pet.arms[0]:&pet.arms[1];
    float lean=0;
    if(latest->key&&latest->age<.54f){
        float intent=1-smooth((latest->age-.27f)/.27f);
        yaw+=(latest->key->x*.32f-yaw)*intent;pitch+=(.51f-pitch)*intent;
        lean=intent*clamp((latest->key->z-.5f)*.29f,0,.24f);
        gazeX+=(latest->key->x*.32f-gazeX)*intent;
        gazeY+=(-.40f-gazeY)*intent;
    }else pet.active=0;
    float k=1-expf(-dt*9);
    float eyeStep=1-expf(-dt*24);
    pet.gazeX+=(gazeX*(1-pet.cover)-pet.gazeX)*eyeStep;
    pet.gazeY+=(gazeY*(1-pet.cover)-pet.gazeY)*eyeStep;
    pet.pupil+=(.64f+.07f*pet.affection-.055f*lean-pet.pupil)*(1-expf(-dt*3));
    if(pet.time>pet.blinkStart+.30f){
        static const float intervals[]={3.8f,4.6f,.37f,3.3f,4.2f};
        pet.blinkStart+=intervals[pet.blinkNumber++%N(intervals)];
    }
    pet.lean+=(lean*(1-pet.cover)-pet.lean)*k;
    float follow=1-expf(-dt*15);
    pet.headAimYaw+=(yaw*(1-pet.cover)-pet.headAimYaw)*follow;
    pet.headAimPitch+=(pitch*(1-pet.cover)-.09f*pet.cover-pet.headAimPitch)*follow;
    pet.yaw+=(pet.headAimYaw-pet.yaw)*k;
    pet.pitch+=(pet.headAimPitch-pet.pitch)*k;
    pet.roll+=(pet.affection*(.085f*sinf(pet.time*5)-.08f*clamp(dx*.35f,-1,1))-pet.roll)*k;
    makeHead();
    for(int i=0;i<2;i++){
        int s=i?1:-1;Arm *a=&pet.arms[i];a->age+=dt; V rest=home(s),goal=rest;
        if(a->key&&a->age<.56f){
            float t=a->age;
            V target=v(a->key->x,.285f,a->key->z);
            goal=t<.28f?mix(a->start,target,smooth(t/.19f)):mix(target,rest,smooth((t-.28f)/.27f));
            goal.y+=.135f*sinf(PI*smooth(t/.19f))+.082f*sinf(PI*smooth((t-.28f)/.27f));
        }
        V hide=place(head,v(s*.39f,.50f,.46f));
        goal=mix(goal,hide,pet.cover);
        // Exact critically damped integration preserves velocity across fast retargets.
        float omega=29,decay=expf(-omega*dt);
        V delta=sub(a->foot,goal),q=add(a->velocity,mul(delta,omega));
        a->foot=add(goal,mul(add(delta,mul(q,dt)),decay));
        a->velocity=mul(sub(a->velocity,mul(q,omega*dt)),decay);
    }
    return sound;
}
int pet_step(float dt,float x,float y,int dragging,int shield,int key){
    int sound=advance(dt,x,y,dragging,shield,key);
    paint();return sound;
}
