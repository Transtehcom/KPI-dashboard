/* Object-space albedo, sampled on the moving meshes. The weave and directional
   nap are periodic. Bake costly noise and iris fibres once at startup. */
#pragma once
enum { TILE_SIZE=512, IRIS_SIZE=160 };
static unsigned char nap[TILE_SIZE][TILE_SIZE];
static V irisMap[IRIS_SIZE][IRIS_SIZE];
static float irisX,irisY,pupilScale;

static float lattice(int x,int y,int periodX,int periodY){
    unsigned a=(unsigned)((x%periodX+periodX)%periodX);
    unsigned b=(unsigned)((y%periodY+periodY)%periodY);
    uint32_t hash=a*0x85ebca6bu+b*0xc2b2ae35u+0x9e3779b9u;
    hash^=hash>>16;hash*=0x7feb352du;hash^=hash>>15;
    return (hash&65535)/65535.f;
}
static float noise(float u,float v0,int nx,int ny){
    float x=u*nx,y=v0*ny;
    int i=(int)floorf(x),j=(int)floorf(y);
    float fx=smooth(x-i),fy=smooth(y-j);
    float a=lattice(i,j,nx,ny),b=lattice(i+1,j,nx,ny);
    float c=lattice(i,j+1,nx,ny),d=lattice(i+1,j+1,nx,ny);
    return (1-fy)*(a+(b-a)*fx)+fy*(c+(d-c)*fx);
}
static void bakeMaterials(void){
    static int baked;
    if(baked)return;
    for(int j=0;j<TILE_SIZE;j++)for(int i=0;i<TILE_SIZE;i++){
        float u=(float)i/TILE_SIZE,t=(float)j/TILE_SIZE;
        float curl=noise(u,t,7,5)-.5f;
        float flow=u+.040f*curl+.014f*sinf(2*PI*(t+u));
        float bunch=noise(flow,t,34,11)-.5f;
        float yarn=noise(flow+bunch*.006f,t,181,31)-.5f;
        float glint=noise(flow+.0018f,t,181,31)-.5f;
        nap[j][i]=(unsigned char)clamp(128+72*curl+102*bunch+85*yarn+64*(glint-yarn),0,255);
    }
    for(int j=0;j<IRIS_SIZE;j++)for(int i=0;i<IRIS_SIZE;i++){
        float x=2.f*i/(IRIS_SIZE-1)-1,y=2.f*j/(IRIS_SIZE-1)-1;
        float r=hypotf(x,y),angle=atan2f(y,x);
        float spokes=.5f+.5f*sinf(49*angle+3*sinf(7*angle)+5*r);
        float honey=clamp(.42f-.38f*y+.21f*spokes+.10f*sinf(11*r),0,1);
        V base=mix(v(92,53,34),v(245,174,79),honey);
        float amber=.25f*(1-smooth(fabsf(r-.68f)/.23f));
        base=mix(base,v(235,143,56),amber);
        irisMap[j][i]=mix(base,v(90,52,36),smooth((r-.82f)/.19f));
    }
    baked=1;
}
static float fleece(float u,float t){
    float x=u*TILE_SIZE,y=t*TILE_SIZE;
    int ix=(int)floorf(x),iy=(int)floorf(y);
    float fx=x-ix,fy=y-iy;
    unsigned i=(unsigned)ix&(TILE_SIZE-1),j=(unsigned)iy&(TILE_SIZE-1);
    unsigned ii=(i+1)&(TILE_SIZE-1),jj=(j+1)&(TILE_SIZE-1);
    float top=nap[j][i]+fx*(nap[j][ii]-nap[j][i]);
    float bottom=nap[jj][i]+fx*(nap[jj][ii]-nap[jj][i]);
    return (top+fy*(bottom-top)-128)/128;
}
static V eyeColor(float x,float y){
    float dx=(x-irisX)/.87f,dy=(y-irisY-.07f)/1.07f,r=hypotf(dx,dy);
    int i=(int)clamp((dx+1)*.5f*(IRIS_SIZE-1),0,IRIS_SIZE-1);
    int j=(int)clamp((dy+1)*.5f*(IRIS_SIZE-1),0,IRIS_SIZE-1);
    V color=mix(v(38,28,34),irisMap[j][i],smooth((r-pupilScale)/.075f));
    color=mix(color,v(222,188,153),smooth((r-.96f)/.18f));
    // Two softbox reflections belong to the cornea and stay above the moving iris.
    float shine=hypotf((x+.25f)/.18f,(y-.32f)/.19f);
    color=mix(color,v(255,251,231),1-smooth((shine-.65f)/.45f));
    float bounce=hypotf((x-.32f)/.075f,(y+.29f)/.085f);
    return mix(color,v(247,217,162),(1-smooth((bounce-.5f)/.55f))*.85f);
}
static V surfaceColor(Material material,float u,float t){
    if(material==MAT_EYE)return eyeColor(u,t);
    if(material==MAT_BAND){
        float warp=cosf(2*PI*(u*68+t*2)),weft=cosf(2*PI*(u*8-t*8));
        float thread=smooth((fabsf(t-.5f)-.27f)/.065f)*(1-smooth((fabsf(t-.5f)-.40f)/.04f));
        float stitch=thread*smooth((sinf(2*PI*u*38)+.58f)/.45f);
        return mix(mul(v(203,246,238),.90f+.05f*warp+.035f*weft),v(255,255,255),stitch);
    }
    float grain=fleece(u,t);
    if(material==MAT_HORN){
        float growth=.5f+.5f*cosf(2*PI*(t*7+.09f*sinf(2*PI*u)+.10f*grain));
        V color=mix(v(189,137,93),v(255,228,175),smooth(t/.77f));
        return mul(color,.92f+.08f*growth+.045f*grain);
    }
    V color=v(255,255,255);
    if(material==MAT_FACE){
        float x=fabsf(u-.5f),edge=grain*.013f;
        float muzzle=smooth((.165f-hypotf(x*.77f,(t-.68f)*.65f)+edge)/.071f);
        float brow=1-smooth(hypotf((x-.15f)/.115f,(t-.42f)/.128f));
        float cheek=1-smooth(hypotf((x-.19f)/.095f,(t-.61f)/.088f));
        float tuft=.035f+.018f*sinf(t*13);
        float blaze=smooth((tuft*(1-smooth((t-.12f)/.48f))-x+edge*.35f)/.031f)*smooth((.60f-t)/.12f);
        color=mix(v(198,72,48),v(250,158,92),.20f+.55f*brow+.22f*smooth(t));
        color=mix(color,v(255,211,157),muzzle);
        color=mix(color,v(247,142,114),cheek*.58f);
        color=mix(color,v(255,186,117),blaze*.86f);
    }else if(material==MAT_CHEST){
        float bib=1-smooth(hypotf((u-.25f)/.21f,(t-.70f)/.41f)+grain*.038f);
        color=mix(v(213,101,64),v(255,195,135),bib);
    }
    return mul(color,1+grain*.22f);
}
