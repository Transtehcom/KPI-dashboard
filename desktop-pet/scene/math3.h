#pragma once
#include <math.h>
#define PI 3.14159265359f
typedef struct {float x,y,z;} V;
static V v(float x,float y,float z){return (V){x,y,z};}
static V add(V a,V b){return v(a.x+b.x,a.y+b.y,a.z+b.z);}
static V sub(V a,V b){return v(a.x-b.x,a.y-b.y,a.z-b.z);}
static V mul(V a,float k){return v(a.x*k,a.y*k,a.z*k);}
static float dot(V a,V b){return a.x*b.x+a.y*b.y+a.z*b.z;}
static V cross(V a,V b){return v(a.y*b.z-a.z*b.y,a.z*b.x-a.x*b.z,a.x*b.y-a.y*b.x);}
static float length(V a){return sqrtf(dot(a,a));}
static V unit(V a){return mul(a,1/fmaxf(0.00001f,length(a)));}
static V mix(V a,V b,float t){return add(a,mul(sub(b,a),t));}
static float clamp(float x,float lo,float hi){return fminf(hi,fmaxf(x,lo));}
static float smooth(float t){t=clamp(t,0,1);return t*t*(3-2*t);}
static V rot(V p,float yaw,float pitch,float roll){
    float c=cosf(pitch),s=sinf(pitch);
    V a=v(p.x,c*p.y-s*p.z,s*p.y+c*p.z);
    c=cosf(yaw);s=sinf(yaw);
    V b=v(c*a.x+s*a.z,a.y,-s*a.x+c*a.z);
    c=cosf(roll);s=sinf(roll);
    return v(c*b.x-s*b.y,s*b.x+c*b.y,b.z);
}
