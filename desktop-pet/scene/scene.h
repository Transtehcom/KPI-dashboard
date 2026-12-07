#pragma once
#include <stdint.h>
#ifdef _WIN32
#define PET_API __declspec(dllexport)
#else
#define PET_API
#endif
#define PET_W 520
#define PET_H 476
PET_API void pet_init(void);
/* Cursor coordinates are in render pixels, including positions outside the window. */
PET_API int pet_step(float dt, float x, float y, int dragging, int shield, int key);
PET_API const uint32_t *pet_pixels(void);
PET_API int pet_active_key(void);
PET_API int pet_head_at(int x,int y);
