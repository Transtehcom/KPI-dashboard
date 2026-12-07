/* Regression checks for gesture thresholds, articulation and keyboard orientation. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "draw.c"
#include "goat.c"

int main(void){
    pet_init();
    int filtered=0,silhouette=0;
    for(int i=0;i<PET_H*PET_W;i++){
        if(resolved[i]!=pixels[i])filtered++;
        if((pixels[i]>>24)==0 && (resolved[i]>>24)>0)silhouette++;
        unsigned alpha=resolved[i]>>24;
        assert(((resolved[i]>>16)&255)<=alpha && ((resolved[i]>>8)&255)<=alpha && (resolved[i]&255)<=alpha);
    }
    assert(filtered>1000&&silhouette>100&&count<MAX_TRI);
    printf("FXAA: %d changed pixels, %d transparent edge samples.\n",filtered,silhouette);
    const float dt=1.f/60;
    // On the first tick of a lateral look, the iris leads the heavier head.
    float initialYaw=pet.yaw;
    advance(dt,380,160,0,0,0);
    assert(pet.gazeX>.05f && pet.yaw-initialYaw<.025f);
    for(int i=0;i<16;i++)advance(dt,130,165,0,0,0);
    assert(pet.gazeX<-.15f);
    for(int i=0;i<10;i++)advance(dt,-1000,-1000,0,0,i==0?65:0);
    assert(pet.gazeY<-.31f);
    for(int i=0;i<60;i++)advance(dt,-1000,-1000,0,0,0);
    assert(fabsf(pet.gazeY)<.01f);
    const Key *space=NULL,*escape=NULL,*a=NULL,*l=NULL;
    for(int k=0;k<N(keys);k++){
        const Key *key=&keys[k];
        if(key->vk==32)space=key;
        if(key->vk==27)escape=key;
        if(key->vk==65)a=key;
        if(key->vk==76)l=key;
        float contact=0;
        for(int i=0;i<42;i++){
            int side=key->x>=0;
            V before=pet.arms[side].foot;
            advance(dt,-900,-900,0,0,i==0?key->vk:0);
            V after=pet.arms[side].foot;
            assert(length(sub(before,after))<.17f);
            if(depression(key)>.018f){
                assert(length(sub(after,shoulder(side?1:-1)))<=1.475f);
                contact=1;
            }
        }
        assert(contact);
    }
    assert(space&&escape&&a&&l&&space->z<escape->z&&a->x>l->x);
    int x=0,y=0;
    for(int j=130;j<210&&!x;j++)for(int i=170;i<310;i++){
        int hit=1;
        for(int s=-22;s<=22;s++)hit &= pet_head_at(i+s,j);
        if(hit){x=i;y=j;break;}
    }
    assert(x);
    for(int i=0;i<80;i++)assert(!advance(dt,x,y,0,0,0));
    assert(pet.affection==0);
    int voices=0;
    for(int i=0;i<54;i++)voices+=advance(dt,x-18+abs(i%24-12)*3,y,0,0,0);
    assert(voices==1&&pet.affection>.6f);
    for(int i=0;i<120;i++)assert(!advance(dt,x+i%12,y,1,0,0));
    assert(pet.affection==0);
    for(int i=0;i<45;i++)advance(dt,390,150,0,0,0);
    float right=pet.yaw;
    for(int i=0;i<45;i++)advance(dt,110,150,0,0,0);
    assert(right-pet.yaw>.24f);
    for(int i=0;i<60;i++)advance(dt,x,y,0,1,65);
    assert(pet.cover>.99f&&pet.active==0);
    puts("PASS: independent iris response, keyboard glance, 77 reachable keys, layout, hover, strokes, drag and shield.");
    return 0;
}
