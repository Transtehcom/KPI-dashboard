#pragma once

// Paint masks use the model's own UVs so the markings stay on the face through a blink or head turn.
static float irisX, irisY, pupilScale;

static float oval(float x,float y,float rx,float ry){
    x/=rx; y/=ry;
    return 1-smooth((x*x+y*y-.88f)/.24f);
}
static V eyeColor(float x,float y){
    float ix=(x-irisX)/.86f, iy=(y-irisY-.02f)/1.01f;
    float radius=ix*ix+iy*iy;
    V ink=v(76,45,65), iris=mix(v(133,66,77),v(241,147,70),smooth((.42f-iy)/.82f));
    // A lower crescent of honey and a plum upper rim suggest the iris at thumbnail size.
    float crescent=oval(ix,iy+.12f,.85f,.73f)*(1-oval(ix,iy-.06f,.82f,.62f));
    iris=mix(iris,v(255,209,111),crescent);
    iris=mix(iris,ink,smooth((radius-.76f)/.19f));
    iris=mix(iris,v(255,234,216),smooth((radius-.96f)/.11f));
    iris=mix(iris,v(65,40,59),oval(ix,iy-.10f,.70f*pupilScale,.94f*pupilScale));
    iris=mix(iris,v(255,250,231),oval(x+.27f,y-.27f,.205f,.23f));
    float glint=fabsf((x-.29f)/.12f)+fabsf((y+.31f)/.16f);
    return mix(iris,v(255,242,193),1-smooth((glint-.75f)/.4f));
}
static V surfaceColor(Material material,float u,float t){
    if(material==MAT_EYE)return eyeColor(u,t);
    if(material==MAT_FACE){
        float x=fabsf(u-.5f);
        V color=v(248,124,80);
        // Two curved points taper down from the crown like a little flame.
        float curl=u-.5f+.026f*sinf(t*13);
        float blaze=oval(curl,t-.16f,.076f,.235f);
        blaze=fmaxf(blaze,oval(curl+.069f,t-.14f,.041f,.155f));
        color=mix(color,v(255,187,115),blaze);
        float cheekLine=.65f-.050f*oval(x-.12f,0,.104f,1);
        float muzzle=smooth((t-cheekLine)/.021f)*oval(x,t-.73f,.248f,.224f);
        color=mix(color,v(255,224,177),muzzle);
        float blush=oval(x-.207f,t-.588f,.065f,.035f);
        color=mix(color,v(247,141,132),.90f*blush);
        float marks=oval(x-.191f+(t-.587f)*.48f,t-.587f,.0057f,.015f)
                   +oval(x-.212f+(t-.584f)*.48f,t-.584f,.0057f,.014f);
        return mix(color,v(255,202,165),clamp(marks,0,1)*blush);
    }
    if(material==MAT_CHEST){
        float x=u-.25f;
        float bib=oval(x,t-.70f,.193f,.32f);
        bib=fmaxf(bib,oval(x+.042f,t-.47f,.064f,.14f));
        return mix(v(243,123,76),v(255,211,149),bib);
    }
    if(material==MAT_HORN){
        float band=smooth((cosf(2*PI*(3*t+.095f*sinf(2*PI*u)))-.75f)/.21f);
        return mix(mix(v(247,193,143),v(255,232,185),smooth(t/.70f)),v(233,167,122),band*.54f);
    }
    if(material==MAT_BAND){
        float piping=smooth((fabsf(t-.5f)-.31f)/.09f);
        return mix(v(250,255,255),v(184,229,224),piping);
    }
    return v(255,255,255);
}
