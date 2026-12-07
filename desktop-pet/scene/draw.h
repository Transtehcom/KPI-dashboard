#pragma once
#include "math3.h"
#include "scene.h"
typedef struct {V p,n; unsigned color; float u,v;} Vertex;
typedef struct {V origin,right,up,front;} Basis;
static Basis identity(void){return (Basis){ {0,0,0},{1,0,0},{0,1,0},{0,0,1} };}
static V direction(Basis b,V a){return add(mul(b.right,a.x),add(mul(b.up,a.y),mul(b.front,a.z)));}
static V place(Basis b,V a){return add(b.origin,direction(b,a));}
void draw_init(void);
void begin_scene(void);
void set_parent(Basis b,int head);
typedef enum { MAT_PLAIN, MAT_FACE, MAT_COAT, MAT_CHEST, MAT_HORN, MAT_BAND, MAT_EYE } Material;
void set_material(Material material);
void set_eye_direction(float x,float y,float opening);
void triangle(Vertex a,Vertex b,Vertex c);
void ellipsoid(V center,V radius,unsigned color);
void sweep(const V *centers,const float *width,const float *depth,int rings,int sides,unsigned color,float grooves);
void box(V center,V half,float bevel,unsigned color);
void finish_scene(void);
