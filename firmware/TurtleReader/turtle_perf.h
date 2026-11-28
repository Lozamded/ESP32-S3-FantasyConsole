#pragma once

#include <stdint.h>

/**
 * Perfilador de frame (ROADMAP.md, Fase 0). Mide cuanto cuesta cada etapa del frame y lo
 * imprime por serial cada ~2 s como promedio/maximo en microsegundos.
 *
 * Desactivado por defecto: con TURTLE_PERF 0 todas las macros y funciones quedan vacias y
 * no cuestan nada. Para medir, cambiar a 1 aca (Arduino IDE no permite pasar -D facilmente).
 */
#ifndef TURTLE_PERF
#define TURTLE_PERF 1
#endif

enum TurtlePerfSection : uint8_t {
  TPERF_LUA_SCENE = 0,  // turtle_actor_lua_tick_scene (VM de escena)
  TPERF_LUA_ACTORS,     // turtle_actor_lua_tick_all (_update de todos los actores)
  TPERF_ANIM,           // tick_actors + tick_text_labels (animacion en C++)
  TPERF_DRAW,           // draw_all_actors (redibujo en el framebuffer indexado)
  TPERF_HUD,            // _hud(dt) de la VM ENTRY
  TPERF_GUI,            // capas GUI
  TPERF_FLUSH_CONVERT,  // indice de paleta -> RGB565 + reescalado al panel
  TPERF_FLUSH_SPI,      // envio al panel. Con TURTLE_ASYNC_FLIP (default en la placa) es solo lo
                        // que el loop espera a que termine el envio del frame anterior
  TPERF_SECTION_COUNT
};

#if TURTLE_PERF

uint32_t turtle_perf_now_us(void);
/** Reinicia las estadisticas al empezar una escena e imprime su cabecera. */
void turtle_perf_scene_begin(const char* scene_id, int actor_count, int target_fps);
void turtle_perf_frame_begin(void);
void turtle_perf_frame_end(void);
void turtle_perf_add(TurtlePerfSection section, uint32_t us);
/** Llamado por turtle_gpu.cpp en cada flip: tipo de envio, rects enviados, pixeles de panel. */
void turtle_perf_flush_stats(bool full_frame, uint32_t rects, uint32_t panel_pixels);
/** Escenario (c): envia el framebuffer actual completo `iterations` veces y reporta el costo.
 *  Implementado en turtle_gpu.cpp (necesita el panel). */
void turtle_perf_bench_full_flush(int iterations);

#define TPERF_BEGIN(var) const uint32_t var = turtle_perf_now_us()
#define TPERF_END(section, var) turtle_perf_add((section), turtle_perf_now_us() - (var))

#else

inline void turtle_perf_scene_begin(const char*, int, int) {}
inline void turtle_perf_frame_begin(void) {}
inline void turtle_perf_frame_end(void) {}
inline void turtle_perf_flush_stats(bool, uint32_t, uint32_t) {}
inline void turtle_perf_bench_full_flush(int) {}

#define TPERF_BEGIN(var) \
  do {                   \
  } while (0)
#define TPERF_END(section, var) \
  do {                          \
  } while (0)

#endif
