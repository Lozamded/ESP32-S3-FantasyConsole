#include "turtle_perf.h"

#if TURTLE_PERF

#include <Arduino.h>
#include <string.h>

// Ventana de reporte: se imprime una linea cada kReportUs (y se reinicia la ventana).
static constexpr uint32_t kReportUs = 2000000u;

static const char* const kSectionNames[TPERF_SECTION_COUNT] = {
    "lua_scene", "lua_act", "anim", "draw", "hud", "gui", "conv", "spi",
};

// Acumulado del frame en curso (una seccion puede sumar varias veces, p. ej. un rect por flush).
static uint32_t s_frame_us[TPERF_SECTION_COUNT];
static uint32_t s_frame_start_us = 0;
static uint32_t s_prev_frame_start_us = 0;
static bool s_in_frame = false;
// Un cambio de escena ocurre dentro de un frame: ese frame se descarta (incluye la carga).
static bool s_skip_frame = false;

// Ventana de reporte.
static uint64_t s_sum_us[TPERF_SECTION_COUNT];
static uint32_t s_max_us[TPERF_SECTION_COUNT];
static uint64_t s_sum_work_us = 0;
static uint32_t s_max_work_us = 0;
static uint64_t s_sum_interval_us = 0;
static uint32_t s_intervals = 0;
static uint32_t s_frames = 0;
static uint32_t s_over_budget = 0;
static uint32_t s_full_flushes = 0;
static uint32_t s_dirty_flushes = 0;
static uint64_t s_rects = 0;
static uint64_t s_panel_pixels = 0;
static uint32_t s_window_start_us = 0;

static uint32_t s_budget_us = 33333u;

static void reset_window(void) {
  memset(s_sum_us, 0, sizeof s_sum_us);
  memset(s_max_us, 0, sizeof s_max_us);
  s_sum_work_us = 0;
  s_max_work_us = 0;
  s_sum_interval_us = 0;
  s_intervals = 0;
  s_frames = 0;
  s_over_budget = 0;
  s_full_flushes = 0;
  s_dirty_flushes = 0;
  s_rects = 0;
  s_panel_pixels = 0;
  s_window_start_us = turtle_perf_now_us();
}

static void print_report(void) {
  if (s_frames == 0) {
    return;
  }
  const float fps =
      s_sum_interval_us > 0 ? (1000000.0f * s_intervals) / static_cast<float>(s_sum_interval_us) : 0.0f;
  const unsigned over_pct = static_cast<unsigned>((100u * s_over_budget) / s_frames);
  Serial.printf("[perf] fps=%.1f frames=%u work=%u/%uus over=%u%% |", fps, static_cast<unsigned>(s_frames),
                static_cast<unsigned>(s_sum_work_us / s_frames), static_cast<unsigned>(s_max_work_us), over_pct);
  for (int i = 0; i < TPERF_SECTION_COUNT; ++i) {
    Serial.printf(" %s=%u/%u", kSectionNames[i], static_cast<unsigned>(s_sum_us[i] / s_frames),
                  static_cast<unsigned>(s_max_us[i]));
  }
  const uint32_t idle = s_frames - s_full_flushes - s_dirty_flushes;
  Serial.printf(" | full=%u dirty=%u idle=%u rects/f=%.1f px/f=%u\n", static_cast<unsigned>(s_full_flushes),
                static_cast<unsigned>(s_dirty_flushes), static_cast<unsigned>(idle),
                static_cast<float>(s_rects) / s_frames,
                static_cast<unsigned>(s_panel_pixels / s_frames));
}

uint32_t turtle_perf_now_us(void) {
  return static_cast<uint32_t>(micros());
}

void turtle_perf_scene_begin(const char* scene_id, int actor_count, int target_fps) {
  s_budget_us = target_fps > 0 ? 1000000u / static_cast<uint32_t>(target_fps) : 33333u;
  Serial.printf("[perf] scene=%s actors=%d target=%dfps budget=%uus (avg/max en us por frame)\n",
                scene_id ? scene_id : "?", actor_count, target_fps, static_cast<unsigned>(s_budget_us));
  reset_window();
  s_prev_frame_start_us = 0;
  s_skip_frame = s_in_frame;
}

void turtle_perf_frame_begin(void) {
  const uint32_t now = turtle_perf_now_us();
  if (s_prev_frame_start_us != 0) {
    s_sum_interval_us += now - s_prev_frame_start_us;
    ++s_intervals;
  }
  s_prev_frame_start_us = now;
  s_frame_start_us = now;
  memset(s_frame_us, 0, sizeof s_frame_us);
  s_in_frame = true;
  s_skip_frame = false;
}

void turtle_perf_add(TurtlePerfSection section, uint32_t us) {
  if (section < TPERF_SECTION_COUNT) {
    s_frame_us[section] += us;
  }
}

void turtle_perf_flush_stats(bool full_frame, uint32_t rects, uint32_t panel_pixels) {
  if (!s_in_frame || s_skip_frame) {
    return;
  }
  if (full_frame) {
    ++s_full_flushes;
  } else {
    ++s_dirty_flushes;
  }
  s_rects += rects;
  s_panel_pixels += panel_pixels;
}

void turtle_perf_frame_end(void) {
  if (!s_in_frame) {
    return;
  }
  s_in_frame = false;
  if (s_skip_frame) {
    s_skip_frame = false;
    return;
  }
  const uint32_t work = turtle_perf_now_us() - s_frame_start_us;
  s_sum_work_us += work;
  if (work > s_max_work_us) {
    s_max_work_us = work;
  }
  if (work > s_budget_us) {
    ++s_over_budget;
  }
  for (int i = 0; i < TPERF_SECTION_COUNT; ++i) {
    s_sum_us[i] += s_frame_us[i];
    if (s_frame_us[i] > s_max_us[i]) {
      s_max_us[i] = s_frame_us[i];
    }
  }
  ++s_frames;

  if (turtle_perf_now_us() - s_window_start_us >= kReportUs) {
    print_report();
    reset_window();
  }
}

#endif
