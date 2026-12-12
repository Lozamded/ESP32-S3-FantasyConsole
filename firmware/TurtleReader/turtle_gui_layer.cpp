#include "turtle_gui_layer.h"

#include "turtle_font.h"
#include "turtle_gpu.h"
#include "turtle_json.h"
#include "turtle_scene.h"
#include "turtle_tileset.h"

#include <Arduino.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>

#if defined(ESP32) || defined(ESP_PLATFORM)
#include <esp_heap_caps.h>
#endif

namespace {

constexpr int kMaxGuiLayers = 8;
constexpr int kMaxGuiLayerRects = 16;
constexpr int kMaxGuiLayerLabels = 16;
constexpr int kMaxGuiLayerProgressBars = 4;
constexpr int kMaxGuiLayerPipBars = 4;
constexpr int kMaxGuiLayerSprites = 4;
// Rejilla de tiles por capa (spec/gui-layer-v0.md "Capa de tiles"). Tiles minimos de 8 px:
// 21x16 celdas cubren el framebuffer entero (164/8 y 124/8 redondeado hacia arriba).
constexpr int kGuiTileMaxCols = 21;
constexpr int kGuiTileMaxRows = 16;
constexpr int kGuiTileMaxCells = kGuiTileMaxCols * kGuiTileMaxRows;
// Rects de capas ocultadas/movidas pendientes de borrar en el proximo tick (ver
// turtle_gui_layer_pop_erase_rect). Si se llena, el ultimo slot absorbe la union.
constexpr int kMaxPendingErase = 8;
constexpr int kMaxGuiBarRanges = 3;
constexpr int kMaxPipCount = 32;
constexpr size_t kGuiLayerTextCap = 64;   // 63 chars + nul
constexpr size_t kGuiLayerFontIdCap = 48;
constexpr size_t kGuiLayerIdCap = 40;
constexpr size_t kGuiLayerLabelIdCap = 40;
constexpr size_t kGuiSpriteIdCap = 40;

// Framebuffer canonico (spec/scene-v0.md). Duplicado aca; parametrizarlo tampoco tendria
// sentido -- si cambia, todo el pipeline visual cambia.
constexpr int kSceneW = 164;
constexpr int kSceneH = 124;
constexpr uint8_t kDefaultTransparentIndex = 31;

// Tamano maximo de un sprite decodificado para las capas GUI. Compartido con
// turtle_scene (kMaxSpriteW * kMaxSpriteH); duplicarlo aca evita depender de la constante
// interna de esa unidad de compilacion. Si cambia alla, actualizar aca tambien.
constexpr int kGuiSpriteMaxW = 32;
constexpr int kGuiSpriteMaxH = 32;
constexpr size_t kGuiSpriteScratchCap = kGuiSpriteMaxW * kGuiSpriteMaxH;

enum class GuiBarDir : uint8_t {
  LeftToRight = 0,
  RightToLeft,
  TopToBottom,
  BottomToTop,
};

enum class GuiFillMode : uint8_t {
  Color = 0,
  Sprite,
};

enum class GuiPipDir : uint8_t {
  Horizontal = 0,
  Vertical,
};

struct GuiBarRange {
  uint8_t min_pct;         // 0..100 inclusivo
  uint8_t max_pct;         // 0..100 exclusivo (excepto 100 que es inclusivo, ver spec)
  int8_t alt_color_index;  // -1 = no override
  char alt_sprite_id[kGuiSpriteIdCap];  // "" = no override
};

struct GuiRect {
  int16_t x;
  int16_t y;
  int16_t w;
  int16_t h;
  uint8_t color_index;
};

struct GuiLabel {
  char id[kGuiLayerLabelIdCap];
  int16_t x;
  int16_t y;
  char font_id[kGuiLayerFontIdCap];
  char text[kGuiLayerTextCap];
  int8_t color_index;  // -1 = sin tinte, 0..30 = tinte plano
  // spec/gui-layer-v0.md: rastro del rect que ocupo el texto en el frame previo (coords fb,
  // Y-abajo). erase_layer_dynamic_regions lo restaura desde s_static_fb antes de pintar las
  // capas, para evitar acumulacion de tinta cuando el texto cambia sobre transparent_bg (un
  // label "x0" -> "x1" dejaba los pixeles del "0" pegados detras del "1"). has_prev_blit
  // false = primer paint del label (no hay nada que borrar todavia).
  int16_t prev_blit_x;
  int16_t prev_blit_y;
  int16_t prev_blit_w;
  int16_t prev_blit_h;
  bool has_prev_blit;
};

struct GuiProgressBar {
  char id[kGuiLayerLabelIdCap];
  int16_t x;
  int16_t y;
  int16_t w;
  int16_t h;
  GuiBarDir direction;
  GuiFillMode fill_mode;
  uint8_t fill_color_index;   // usado con GuiFillMode::Color
  char fill_sprite_id[kGuiSpriteIdCap];  // usado con GuiFillMode::Sprite
  uint8_t bg_color_index;     // fondo del bar (parte vacia). 31 = transparente
  int8_t border_color_index;  // -1 = sin marco, 0..30 = color del marco 1 px
  int16_t value_num;
  int16_t value_den;
  int range_count;
  GuiBarRange ranges[kMaxGuiBarRanges];
};

struct GuiPipBar {
  char id[kGuiLayerLabelIdCap];
  int16_t x;
  int16_t y;
  char sprite_full_id[kGuiSpriteIdCap];
  GuiPipDir direction;
  uint8_t gap_px;
  int16_t value;
  int16_t max_value;
  int range_count;
  GuiBarRange ranges[kMaxGuiBarRanges];
  // Area (coords fb) que ocuparon todos los pips (max_value) en el frame previo; se borra en
  // erase_layer_dynamic_regions. Mismo motivo que GuiLabel::prev_blit_*.
  int16_t prev_area_x;
  int16_t prev_area_y;
  int16_t prev_area_w;
  int16_t prev_area_h;
  bool has_prev_area;
};

struct GuiSpriteIcon {
  char id[kGuiLayerLabelIdCap];
  int16_t x;
  int16_t y;
  char sprite_id[kGuiSpriteIdCap];
  uint8_t frame_index;
  bool flip_h;
  bool flip_v;
};

// spec/gui-layer-v0.md "Capa de tiles": rejilla opcional de tiles de un tileset (.tts) dentro
// de la capa, pintada celda por celda como las tile_layers de escena. Posicion en px relativa
// a la capa, tamaño en celdas; todo lo que cae fuera del rect de la capa se recorta.
struct GuiTileGrid {
  char tileset_id[kGuiSpriteIdCap];
  int16_t x;
  int16_t y;
  uint8_t cols;
  uint8_t rows;
  int16_t cells[kGuiTileMaxCells];  // fila-mayor, cols x rows usados; -1 = celda vacia
};

struct GuiLayer {
  char id[kGuiLayerIdCap];
  int16_t x;
  int16_t y;
  int16_t w;
  int16_t h;
  uint8_t bg_color_index;
  bool transparent_bg;
  bool pauses_scene;
  bool captures_input;
  int16_t z_manifest;
  int16_t z_override;
  bool z_override_set;
  bool visible;
  // Contenido cambio desde el ultimo paint (texto, valores, sprite, rect, show). Ver
  // turtle_gui_layer_paint_all: una capa solo se repinta si esto es true o si la escena
  // reescribio el framebuffer debajo de ella este frame.
  bool needs_paint;
  int rect_count;
  int label_count;
  int progress_bar_count;
  int pip_bar_count;
  int sprite_count;
  bool has_tiles;
  GuiRect rects[kMaxGuiLayerRects];
  GuiLabel labels[kMaxGuiLayerLabels];
  GuiProgressBar progress_bars[kMaxGuiLayerProgressBars];
  GuiPipBar pip_bars[kMaxGuiLayerPipBars];
  GuiSpriteIcon sprites[kMaxGuiLayerSprites];
  GuiTileGrid tiles;
};

// El array vive en el heap (preferentemente PSRAM). sizeof(GuiLayer) * 8 ~= 38 KB con
// progress + pip bars incluidos (rects + labels + progress + pip + rangos por bar). Se aloja
// una sola vez la primera vez que se carga una escena y se conserva por el resto de la vida
// del console (release() solo resetea el contenido, no libera el buffer -- churn innecesario).
GuiLayer* s_layers = nullptr;
int s_layer_count = 0;
const char* s_bundle_json = nullptr;
size_t s_bundle_json_len = 0;

// Scratch de decodificacion de sprites (progress bars con sprite tileado + pip bars). ~1 KB
// PSRAM. Reutilizado entre bars dentro del mismo paint (cache de sprites de turtle_scene se
// encarga de no re-parsear el mismo sprite). Se aloja perezosamente igual que s_layers.
uint8_t* s_gui_sprite_scratch = nullptr;

// Cola de rects (coord fb) que una capa dejo de cubrir: capa ocultada o movida/achicada con
// gui_layer_set_rect. turtle_scene los drena al comienzo del redibujo del proximo tick para
// restaurar el fondo estatico ahi y redibujar actores quietos que esten debajo. Sin esto, en
// escenas de camara fija los pixeles de la capa quedan pegados en pantalla.
struct GuiEraseRect {
  int16_t x, y, w, h;
};
GuiEraseRect s_pending_erase[kMaxPendingErase];
int s_pending_erase_count = 0;

void queue_erase_rect(int x, int y, int w, int h) {
  if (w <= 0 || h <= 0) return;
  if (s_pending_erase_count < kMaxPendingErase) {
    s_pending_erase[s_pending_erase_count++] = {static_cast<int16_t>(x), static_cast<int16_t>(y),
                                                static_cast<int16_t>(w), static_cast<int16_t>(h)};
    return;
  }
  // Cola llena: el ultimo slot crece hasta cubrir tambien este rect (borra de mas, nunca de menos).
  GuiEraseRect& r = s_pending_erase[kMaxPendingErase - 1];
  const int x0 = x < r.x ? x : r.x;
  const int y0 = y < r.y ? y : r.y;
  const int x1 = (x + w) > (r.x + r.w) ? (x + w) : (r.x + r.w);
  const int y1 = (y + h) > (r.y + r.h) ? (y + h) : (r.y + r.h);
  r = {static_cast<int16_t>(x0), static_cast<int16_t>(y0), static_cast<int16_t>(x1 - x0),
       static_cast<int16_t>(y1 - y0)};
}

// Cache de sprites que fallaron al cargar (id no existe en bundle ni SD). El pipeline de
// turtle_scene NO cachea misses: reintenta el fopen cada vez. Como una capa GUI se puede
// repintar muchos frames seguidos, un sprite faltante inundaria Serial y triggerearia SD reads
// inutiles.
// Este ring buffer (8 slots) hace que se logue UNA vez por id y se short-circuit despues.
// Se resetea al comenzar cada escena (turtle_gui_layer_begin_scene).
constexpr int kMissingSpriteCacheSize = 8;
char s_missing_sprite_cache[kMissingSpriteCacheSize][kGuiSpriteIdCap];
int s_missing_sprite_head = 0;

bool is_sprite_known_missing(const char* id) {
  if (!id || !*id) return false;
  for (int i = 0; i < kMissingSpriteCacheSize; ++i) {
    if (s_missing_sprite_cache[i][0] && strcmp(s_missing_sprite_cache[i], id) == 0) {
      return true;
    }
  }
  return false;
}

void mark_sprite_missing(const char* id) {
  if (!id || !*id) return;
  strncpy(s_missing_sprite_cache[s_missing_sprite_head], id, kGuiSpriteIdCap - 1);
  s_missing_sprite_cache[s_missing_sprite_head][kGuiSpriteIdCap - 1] = '\0';
  s_missing_sprite_head = (s_missing_sprite_head + 1) % kMissingSpriteCacheSize;
  Serial.printf("turtle_gui_layer: sprite \"%s\" no encontrado (bar invisible)\n", id);
}

void reset_missing_sprite_cache(void) {
  memset(s_missing_sprite_cache, 0, sizeof s_missing_sprite_cache);
  s_missing_sprite_head = 0;
}

bool ensure_layers_allocated(void) {
  if (s_layers) return true;
  const size_t need = sizeof(GuiLayer) * kMaxGuiLayers;
#if defined(ESP32) || defined(ESP_PLATFORM)
  s_layers = static_cast<GuiLayer*>(
      heap_caps_malloc(need, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (!s_layers) {
    s_layers = static_cast<GuiLayer*>(
        heap_caps_malloc(need, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  }
#else
  s_layers = static_cast<GuiLayer*>(malloc(need));
#endif
  if (!s_layers) {
    Serial.println("turtle_gui_layer: sin memoria para el buffer de capas");
    return false;
  }
  memset(s_layers, 0, need);
  return true;
}

bool ensure_sprite_scratch_allocated(void) {
  if (s_gui_sprite_scratch) return true;
#if defined(ESP32) || defined(ESP_PLATFORM)
  s_gui_sprite_scratch = static_cast<uint8_t*>(
      heap_caps_malloc(kGuiSpriteScratchCap, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (!s_gui_sprite_scratch) {
    s_gui_sprite_scratch = static_cast<uint8_t*>(
        heap_caps_malloc(kGuiSpriteScratchCap, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  }
#else
  s_gui_sprite_scratch = static_cast<uint8_t*>(malloc(kGuiSpriteScratchCap));
#endif
  return s_gui_sprite_scratch != nullptr;
}

int find_layer_index(const char* id) {
  if (!s_layers || !id || !*id) {
    return -1;
  }
  for (int i = 0; i < s_layer_count; ++i) {
    if (strcmp(s_layers[i].id, id) == 0) {
      return i;
    }
  }
  return -1;
}

int find_label_index(const GuiLayer* ly, const char* label_id) {
  if (!ly || !label_id || !*label_id) {
    return -1;
  }
  for (int i = 0; i < ly->label_count; ++i) {
    if (strcmp(ly->labels[i].id, label_id) == 0) {
      return i;
    }
  }
  return -1;
}

int clamp_int(int v, int lo, int hi) {
  if (v < lo) return lo;
  if (v > hi) return hi;
  return v;
}

/* Parseo de rects/labels dentro del objeto de una capa. */

void parse_rects_array(const char* arr_s, const char* arr_e, GuiLayer* ly) {
  ly->rect_count = 0;
  const char* p = arr_s;
  while (p < arr_e && ly->rect_count < kMaxGuiLayerRects) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') {
      break;
    }
    if (*p != '{') {
      break;
    }
    const char* oe = json_object_end(p);
    if (!oe) {
      break;
    }
    GuiRect r{};
    int v = 0;
    r.x = json_extract_int_for_key(p, oe, "x", &v) ? static_cast<int16_t>(v) : 0;
    r.y = json_extract_int_for_key(p, oe, "y", &v) ? static_cast<int16_t>(v) : 0;
    r.w = json_extract_int_for_key(p, oe, "w", &v) ? static_cast<int16_t>(v) : 1;
    r.h = json_extract_int_for_key(p, oe, "h", &v) ? static_cast<int16_t>(v) : 1;
    r.color_index = json_extract_int_for_key(p, oe, "color_index", &v)
                        ? static_cast<uint8_t>(clamp_int(v, 0, 31))
                        : 0;
    ly->rects[ly->rect_count++] = r;
    p = oe;
  }
}

void parse_labels_array(const char* arr_s, const char* arr_e, GuiLayer* ly) {
  ly->label_count = 0;
  const char* p = arr_s;
  while (p < arr_e && ly->label_count < kMaxGuiLayerLabels) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') {
      break;
    }
    if (*p != '{') {
      break;
    }
    const char* oe = json_object_end(p);
    if (!oe) {
      break;
    }
    GuiLabel lbl{};
    lbl.id[0] = '\0';
    lbl.font_id[0] = '\0';
    lbl.text[0] = '\0';
    lbl.color_index = -1;
    lbl.has_prev_blit = false;
    int v = 0;
    json_extract_string_for_key(p, oe, "id", lbl.id, sizeof lbl.id);
    lbl.x = json_extract_int_for_key(p, oe, "x", &v) ? static_cast<int16_t>(v) : 0;
    lbl.y = json_extract_int_for_key(p, oe, "y", &v) ? static_cast<int16_t>(v) : 0;
    json_extract_string_for_key(p, oe, "font", lbl.font_id, sizeof lbl.font_id);
    json_extract_string_for_key(p, oe, "text", lbl.text, sizeof lbl.text);
    if (json_extract_int_for_key(p, oe, "color_index", &v)) {
      if (v < 0) {
        lbl.color_index = -1;
      } else if (v > 30) {
        lbl.color_index = 30;
      } else {
        lbl.color_index = static_cast<int8_t>(v);
      }
    }
    if (!lbl.id[0] || !lbl.font_id[0]) {
      p = oe;
      continue;  // silenciosamente descartada: id o font faltantes son error de autoria
    }
    ly->labels[ly->label_count++] = lbl;
    p = oe;
  }
}

GuiBarDir parse_bar_direction(const char* obj_s, const char* obj_e, GuiBarDir def) {
  char buf[24] = {0};
  if (!json_extract_string_for_key(obj_s, obj_e, "direction", buf, sizeof buf)) {
    return def;
  }
  if (strcmp(buf, "left_to_right") == 0) return GuiBarDir::LeftToRight;
  if (strcmp(buf, "right_to_left") == 0) return GuiBarDir::RightToLeft;
  if (strcmp(buf, "top_to_bottom") == 0) return GuiBarDir::TopToBottom;
  if (strcmp(buf, "bottom_to_top") == 0) return GuiBarDir::BottomToTop;
  return def;
}

GuiFillMode parse_fill_mode(const char* obj_s, const char* obj_e, GuiFillMode def) {
  char buf[16] = {0};
  if (!json_extract_string_for_key(obj_s, obj_e, "fill_mode", buf, sizeof buf)) {
    return def;
  }
  if (strcmp(buf, "sprite") == 0) return GuiFillMode::Sprite;
  return GuiFillMode::Color;
}

GuiPipDir parse_pip_direction(const char* obj_s, const char* obj_e, GuiPipDir def) {
  char buf[16] = {0};
  if (!json_extract_string_for_key(obj_s, obj_e, "direction", buf, sizeof buf)) {
    return def;
  }
  if (strcmp(buf, "vertical") == 0) return GuiPipDir::Vertical;
  return GuiPipDir::Horizontal;
}

void parse_ranges_array(const char* arr_s, const char* arr_e, GuiBarRange* out, int* out_count) {
  *out_count = 0;
  const char* p = arr_s;
  while (p < arr_e && *out_count < kMaxGuiBarRanges) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') break;
    if (*p != '{') break;
    const char* oe = json_object_end(p);
    if (!oe) break;
    GuiBarRange r{};
    r.alt_color_index = -1;
    r.alt_sprite_id[0] = '\0';
    int v = 0;
    r.min_pct = json_extract_int_for_key(p, oe, "min_pct", &v)
                    ? static_cast<uint8_t>(clamp_int(v, 0, 100))
                    : 0;
    r.max_pct = json_extract_int_for_key(p, oe, "max_pct", &v)
                    ? static_cast<uint8_t>(clamp_int(v, 0, 100))
                    : 100;
    if (json_extract_int_for_key(p, oe, "alt_color_index", &v)) {
      if (v >= 0 && v <= 30) {
        r.alt_color_index = static_cast<int8_t>(v);
      }
    }
    json_extract_string_for_key(p, oe, "alt_sprite_id", r.alt_sprite_id, sizeof r.alt_sprite_id);
    p = oe;
    if (r.min_pct >= r.max_pct) {
      continue;  // rango degenerado: descartar silenciosamente
    }
    out[*out_count] = r;
    ++(*out_count);
  }
}

void parse_progress_bars_array(const char* arr_s, const char* arr_e, GuiLayer* ly) {
  ly->progress_bar_count = 0;
  const char* p = arr_s;
  while (p < arr_e && ly->progress_bar_count < kMaxGuiLayerProgressBars) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') break;
    if (*p != '{') break;
    const char* oe = json_object_end(p);
    if (!oe) break;
    GuiProgressBar bar{};
    bar.id[0] = '\0';
    bar.fill_sprite_id[0] = '\0';
    bar.direction = GuiBarDir::LeftToRight;
    bar.fill_mode = GuiFillMode::Color;
    bar.fill_color_index = 11;
    bar.bg_color_index = 3;
    bar.border_color_index = -1;
    bar.value_num = 0;
    bar.value_den = 1;
    json_extract_string_for_key(p, oe, "id", bar.id, sizeof bar.id);
    int v = 0;
    bar.x = json_extract_int_for_key(p, oe, "x", &v) ? static_cast<int16_t>(v) : 0;
    bar.y = json_extract_int_for_key(p, oe, "y", &v) ? static_cast<int16_t>(v) : 0;
    bar.w = json_extract_int_for_key(p, oe, "w", &v) ? static_cast<int16_t>(clamp_int(v, 1, kSceneW)) : 1;
    bar.h = json_extract_int_for_key(p, oe, "h", &v) ? static_cast<int16_t>(clamp_int(v, 1, kSceneH)) : 1;
    bar.direction = parse_bar_direction(p, oe, GuiBarDir::LeftToRight);
    bar.fill_mode = parse_fill_mode(p, oe, GuiFillMode::Color);
    if (json_extract_int_for_key(p, oe, "fill_color_index", &v)) {
      bar.fill_color_index = static_cast<uint8_t>(clamp_int(v, 0, 31));
    }
    json_extract_string_for_key(p, oe, "fill_sprite_id", bar.fill_sprite_id,
                                sizeof bar.fill_sprite_id);
    if (json_extract_int_for_key(p, oe, "bg_color_index", &v)) {
      bar.bg_color_index = static_cast<uint8_t>(clamp_int(v, 0, 31));
    }
    if (json_extract_int_for_key(p, oe, "border_color_index", &v)) {
      bar.border_color_index = (v < 0 || v > 30) ? -1 : static_cast<int8_t>(v);
    }
    if (json_extract_int_for_key(p, oe, "value_num", &v)) {
      bar.value_num = static_cast<int16_t>(clamp_int(v, -32768, 32767));
    }
    if (json_extract_int_for_key(p, oe, "value_den", &v)) {
      bar.value_den = static_cast<int16_t>(clamp_int(v, 1, 32767));
    }
    if (bar.value_den <= 0) bar.value_den = 1;
    bar.range_count = 0;
    const char* rk = strstr_bounded(p, oe, "\"ranges\"");
    if (rk) {
      const char* rp = rk + 8;
      while (rp < oe && *rp != '[') ++rp;
      if (rp < oe && *rp == '[') {
        const char* re = json_array_end(rp);
        if (re) {
          parse_ranges_array(rp + 1, re, bar.ranges, &bar.range_count);
        }
      }
    }
    p = oe;
    if (!bar.id[0]) continue;  // sin id, bar invalido
    ly->progress_bars[ly->progress_bar_count++] = bar;
  }
}

void parse_pip_bars_array(const char* arr_s, const char* arr_e, GuiLayer* ly) {
  ly->pip_bar_count = 0;
  const char* p = arr_s;
  while (p < arr_e && ly->pip_bar_count < kMaxGuiLayerPipBars) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') break;
    if (*p != '{') break;
    const char* oe = json_object_end(p);
    if (!oe) break;
    GuiPipBar bar{};
    bar.id[0] = '\0';
    bar.sprite_full_id[0] = '\0';
    bar.direction = GuiPipDir::Horizontal;
    bar.gap_px = 0;
    bar.value = 0;
    bar.max_value = 1;
    json_extract_string_for_key(p, oe, "id", bar.id, sizeof bar.id);
    int v = 0;
    bar.x = json_extract_int_for_key(p, oe, "x", &v) ? static_cast<int16_t>(v) : 0;
    bar.y = json_extract_int_for_key(p, oe, "y", &v) ? static_cast<int16_t>(v) : 0;
    json_extract_string_for_key(p, oe, "sprite_full_id", bar.sprite_full_id,
                                sizeof bar.sprite_full_id);
    bar.direction = parse_pip_direction(p, oe, GuiPipDir::Horizontal);
    if (json_extract_int_for_key(p, oe, "gap_px", &v)) {
      bar.gap_px = static_cast<uint8_t>(clamp_int(v, 0, 32));
    }
    if (json_extract_int_for_key(p, oe, "max_value", &v)) {
      bar.max_value = static_cast<int16_t>(clamp_int(v, 1, kMaxPipCount));
    }
    if (json_extract_int_for_key(p, oe, "value", &v)) {
      bar.value = static_cast<int16_t>(clamp_int(v, 0, bar.max_value));
    }
    bar.range_count = 0;
    const char* rk = strstr_bounded(p, oe, "\"ranges\"");
    if (rk) {
      const char* rp = rk + 8;
      while (rp < oe && *rp != '[') ++rp;
      if (rp < oe && *rp == '[') {
        const char* re = json_array_end(rp);
        if (re) {
          parse_ranges_array(rp + 1, re, bar.ranges, &bar.range_count);
        }
      }
    }
    p = oe;
    if (!bar.id[0] || !bar.sprite_full_id[0]) continue;
    ly->pip_bars[ly->pip_bar_count++] = bar;
  }
}

void parse_sprites_array(const char* arr_s, const char* arr_e, GuiLayer* ly) {
  ly->sprite_count = 0;
  const char* p = arr_s;
  while (p < arr_e && ly->sprite_count < kMaxGuiLayerSprites) {
    while (p < arr_e && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= arr_e || *p == ']') break;
    if (*p != '{') break;
    const char* oe = json_object_end(p);
    if (!oe) break;
    GuiSpriteIcon icon{};
    icon.id[0] = '\0';
    icon.sprite_id[0] = '\0';
    icon.frame_index = 0;
    icon.flip_h = false;
    icon.flip_v = false;
    json_extract_string_for_key(p, oe, "id", icon.id, sizeof icon.id);
    json_extract_string_for_key(p, oe, "sprite_id", icon.sprite_id, sizeof icon.sprite_id);
    int v = 0;
    icon.x = json_extract_int_for_key(p, oe, "x", &v) ? static_cast<int16_t>(v) : 0;
    icon.y = json_extract_int_for_key(p, oe, "y", &v) ? static_cast<int16_t>(v) : 0;
    if (json_extract_int_for_key(p, oe, "frame_index", &v)) {
      icon.frame_index = static_cast<uint8_t>(clamp_int(v, 0, 255));
    }
    json_extract_bool_for_key(p, oe, "flip_h", &icon.flip_h);
    json_extract_bool_for_key(p, oe, "flip_v", &icon.flip_v);
    p = oe;
    if (!icon.id[0] || !icon.sprite_id[0]) continue;  // sin id o sprite, icono invalido
    ly->sprites[ly->sprite_count++] = icon;
  }
}

/** Parsea el objeto "tiles" de la capa. false si falta tileset o la rejilla es vacia. */
bool parse_tile_grid_object(const char* obj_s, const char* obj_e, GuiTileGrid* grid) {
  grid->tileset_id[0] = '\0';
  json_extract_string_for_key(obj_s, obj_e, "tileset", grid->tileset_id, sizeof grid->tileset_id);
  int v = 0;
  grid->x = json_extract_int_for_key(obj_s, obj_e, "x", &v) ? static_cast<int16_t>(clamp_int(v, 0, kSceneW)) : 0;
  grid->y = json_extract_int_for_key(obj_s, obj_e, "y", &v) ? static_cast<int16_t>(clamp_int(v, 0, kSceneH)) : 0;
  grid->cols = json_extract_int_for_key(obj_s, obj_e, "cols", &v)
                   ? static_cast<uint8_t>(clamp_int(v, 0, kGuiTileMaxCols))
                   : 0;
  grid->rows = json_extract_int_for_key(obj_s, obj_e, "rows", &v)
                   ? static_cast<uint8_t>(clamp_int(v, 0, kGuiTileMaxRows))
                   : 0;
  const int n_cells = grid->cols * grid->rows;
  for (int i = 0; i < n_cells; ++i) grid->cells[i] = -1;
  // "cells": [..] -- array plano fila-mayor de cols*rows enteros. Faltantes = -1.
  const char* ck = strstr_bounded(obj_s, obj_e, "\"cells\"");
  if (ck) {
    const char* cp = ck + 7;
    while (cp < obj_e && *cp != '[') ++cp;
    const char* ce = (cp < obj_e) ? json_array_end(cp) : nullptr;
    if (ce) {
      ++cp;
      int n = 0;
      while (cp < ce && n < n_cells) {
        while (cp < ce && (isspace(static_cast<unsigned char>(*cp)) || *cp == ',')) ++cp;
        if (cp >= ce || *cp == ']') break;
        char* num_end = nullptr;
        const long idx = strtol(cp, &num_end, 10);
        if (num_end == cp) break;  // token no numerico: cortar
        grid->cells[n++] =
            static_cast<int16_t>(idx < 0 ? -1 : clamp_int(static_cast<int>(idx), 0, 255));
        cp = num_end;
      }
    }
  }
  return grid->tileset_id[0] != '\0' && n_cells > 0;
}

bool parse_one_layer(const char* obj_s, const char* obj_e, GuiLayer* ly) {
  memset(ly, 0, sizeof(*ly));
  ly->w = kSceneW;
  ly->h = kSceneH;
  ly->transparent_bg = false;
  ly->pauses_scene = false;
  ly->captures_input = false;
  ly->z_manifest = 0;
  ly->z_override_set = false;
  ly->visible = false;
  json_extract_string_for_key(obj_s, obj_e, "id", ly->id, sizeof ly->id);
  if (!ly->id[0]) {
    return false;  // sin id, capa invalida
  }
  int v = 0;
  if (json_extract_int_for_key(obj_s, obj_e, "x", &v)) ly->x = clamp_int(v, 0, kSceneW - 1);
  if (json_extract_int_for_key(obj_s, obj_e, "y", &v)) ly->y = clamp_int(v, 0, kSceneH - 1);
  if (json_extract_int_for_key(obj_s, obj_e, "w", &v)) ly->w = clamp_int(v, 1, kSceneW);
  if (json_extract_int_for_key(obj_s, obj_e, "h", &v)) ly->h = clamp_int(v, 1, kSceneH);
  // Recorta el rect al framebuffer -- x + w y y + h no pueden salir.
  if (ly->x + ly->w > kSceneW) ly->w = kSceneW - ly->x;
  if (ly->y + ly->h > kSceneH) ly->h = kSceneH - ly->y;
  if (json_extract_int_for_key(obj_s, obj_e, "bg_color_index", &v)) {
    ly->bg_color_index = static_cast<uint8_t>(clamp_int(v, 0, 31));
  }
  json_extract_bool_for_key(obj_s, obj_e, "transparent_bg", &ly->transparent_bg);
  json_extract_bool_for_key(obj_s, obj_e, "pauses_scene", &ly->pauses_scene);
  json_extract_bool_for_key(obj_s, obj_e, "captures_input", &ly->captures_input);
  if (json_extract_int_for_key(obj_s, obj_e, "z", &v)) {
    ly->z_manifest = static_cast<int16_t>(clamp_int(v, -1000, 1000));
  }
  // Sub-arrays: rects y text_labels.
  const char* rk = strstr_bounded(obj_s, obj_e, "\"rects\"");
  if (rk) {
    const char* rp = rk + 7;
    while (rp < obj_e && *rp != '[') ++rp;
    if (rp < obj_e && *rp == '[') {
      const char* re = json_array_end(rp);
      if (re) {
        parse_rects_array(rp + 1, re, ly);
      }
    }
  }
  const char* lk = strstr_bounded(obj_s, obj_e, "\"text_labels\"");
  if (lk) {
    const char* lp = lk + 13;
    while (lp < obj_e && *lp != '[') ++lp;
    if (lp < obj_e && *lp == '[') {
      const char* le = json_array_end(lp);
      if (le) {
        parse_labels_array(lp + 1, le, ly);
      }
    }
  }
  const char* pk = strstr_bounded(obj_s, obj_e, "\"progress_bars\"");
  if (pk) {
    const char* pp = pk + 15;
    while (pp < obj_e && *pp != '[') ++pp;
    if (pp < obj_e && *pp == '[') {
      const char* pe = json_array_end(pp);
      if (pe) {
        parse_progress_bars_array(pp + 1, pe, ly);
      }
    }
  }
  const char* qk = strstr_bounded(obj_s, obj_e, "\"pip_bars\"");
  if (qk) {
    const char* qp = qk + 10;
    while (qp < obj_e && *qp != '[') ++qp;
    if (qp < obj_e && *qp == '[') {
      const char* qe = json_array_end(qp);
      if (qe) {
        parse_pip_bars_array(qp + 1, qe, ly);
      }
    }
  }
  const char* sk = strstr_bounded(obj_s, obj_e, "\"sprites\"");
  if (sk) {
    const char* sp = sk + 9;
    while (sp < obj_e && *sp != '[') ++sp;
    if (sp < obj_e && *sp == '[') {
      const char* se = json_array_end(sp);
      if (se) {
        parse_sprites_array(sp + 1, se, ly);
      }
    }
  }
  ly->has_tiles = false;
  const char* tk = strstr_bounded(obj_s, obj_e, "\"tiles\"");
  if (tk) {
    const char* tp = tk + 7;
    while (tp < obj_e && (isspace(static_cast<unsigned char>(*tp)) || *tp == ':')) ++tp;
    if (tp < obj_e && *tp == '{') {
      const char* te = json_object_end(tp);
      if (te) {
        ly->has_tiles = parse_tile_grid_object(tp, te, &ly->tiles);
      }
    }
  }
  return true;
}

int effective_z(const GuiLayer* ly) {
  return ly->z_override_set ? ly->z_override : ly->z_manifest;
}

/**
 * Resuelve el rango activo (si alguno) para una fraccion actual y un array de rangos.
 * `frac_pct` es 0..100. Devuelve puntero al primer rango que cubre el porcentaje (spec:
 * el primero gana), o nullptr si ninguno matchea. Convencion: [min, max) salvo max=100
 * que es [min, 100] (asi el 100% nunca queda huerfano).
 */
const GuiBarRange* resolve_active_range(int frac_pct, const GuiBarRange* ranges, int count) {
  for (int i = 0; i < count; ++i) {
    const GuiBarRange& r = ranges[i];
    const bool hit =
        (frac_pct >= r.min_pct) &&
        ((r.max_pct >= 100) ? (frac_pct <= r.max_pct) : (frac_pct < r.max_pct));
    if (hit) return &r;
  }
  return nullptr;
}

/**
 * Blit tileado de un sprite dentro de un rect en coord de framebuffer. `src_pixels` es
 * row-first, dimensiones sw x sh. Recorta el ultimo tile parcial en cada eje al borde del rect.
 * Pixeles con indice de paleta 31 (kDefaultTransparentIndex) se saltan. Usa turtle_gpu_pixel_raw
 * (no clipea al playfield y trabaja en coord de framebuffer, no de escena) igual que el resto
 * del pintado de capas GUI.
 */
void blit_tiled_sprite_raw(int rx, int ry, int rw, int rh, const uint8_t* src_pixels, int sw,
                           int sh) {
  if (!src_pixels || sw <= 0 || sh <= 0 || rw <= 0 || rh <= 0) return;
  for (int dy = 0; dy < rh; ++dy) {
    const int sy = dy % sh;
    for (int dx = 0; dx < rw; ++dx) {
      const int sx = dx % sw;
      const uint8_t px = src_pixels[sy * sw + sx];
      if (px == kDefaultTransparentIndex) continue;
      turtle_gpu_pixel_raw(rx + dx, ry + dy, px);
    }
  }
}

/**
 * Blit 1:1 (sin escala ni tiling) de un sprite en coord de framebuffer. Contraparte de
 * turtle_gpu_blit_indexed_scene pero sin proteccion de playfield y con coord fb, para pip bars.
 */
void blit_sprite_raw(int dx, int dy, const uint8_t* src_pixels, int sw, int sh) {
  if (!src_pixels || sw <= 0 || sh <= 0) return;
  for (int y = 0; y < sh; ++y) {
    for (int x = 0; x < sw; ++x) {
      const uint8_t px = src_pixels[y * sw + x];
      if (px == kDefaultTransparentIndex) continue;
      turtle_gpu_pixel_raw(dx + x, dy + y, px);
    }
  }
}

/**
 * Variante de blit_sprite_raw con flip horizontal/vertical (para iconos sprite en capas GUI).
 * flip_h invierte la columna fuente (sw - 1 - x), flip_v invierte la fila fuente (sh - 1 - y).
 * El rect ocupado no cambia -- solo el contenido queda espejado.
 */
void blit_sprite_raw_flipped(int dx, int dy, const uint8_t* src_pixels, int sw, int sh,
                             bool flip_h, bool flip_v) {
  if (!src_pixels || sw <= 0 || sh <= 0) return;
  for (int y = 0; y < sh; ++y) {
    const int sy = flip_v ? (sh - 1 - y) : y;
    for (int x = 0; x < sw; ++x) {
      const int sx = flip_h ? (sw - 1 - x) : x;
      const uint8_t px = src_pixels[sy * sw + sx];
      if (px == kDefaultTransparentIndex) continue;
      turtle_gpu_pixel_raw(dx + x, dy + y, px);
    }
  }
}

void paint_sprite_icon(const GuiLayer* ly, const GuiSpriteIcon* icon) {
  if (!icon->sprite_id[0]) return;
  if (is_sprite_known_missing(icon->sprite_id)) return;
  if (!ensure_sprite_scratch_allocated()) return;
  int sw = 0;
  int sh = 0;
  if (!turtle_scene_load_sprite_pixels(icon->sprite_id, icon->frame_index, s_gui_sprite_scratch,
                                       kGuiSpriteScratchCap, &sw, &sh)) {
    mark_sprite_missing(icon->sprite_id);
    return;
  }
  if (sw <= 0 || sh <= 0) return;
  const int dx = ly->x + icon->x;
  const int dy = ly->y + icon->y;
  // Clamp: si el icono no cabe dentro del rect de la capa, cortar silenciosamente. El autor
  // debe posicionarlo bien; el editor puede advertir. No hay clip por-pixel aca (matchea
  // blit_sprite_raw) -- si desborda parcialmente se pinta lo que quepa dentro del framebuffer,
  // pero fuera del rect de la capa la escena de fondo se ve.
  if (dx + sw > ly->x + ly->w) return;
  if (dy + sh > ly->y + ly->h) return;
  if (icon->flip_h || icon->flip_v) {
    blit_sprite_raw_flipped(dx, dy, s_gui_sprite_scratch, sw, sh, icon->flip_h, icon->flip_v);
  } else {
    blit_sprite_raw(dx, dy, s_gui_sprite_scratch, sw, sh);
  }
}

/**
 * Blit de un tile tile_px x tile_px en (dx, dy) coord fb, recortado al rect [cx0, cx1) x
 * [cy0, cy1). Indice 31 transparente. Usado por la capa de tiles: las celdas
 * que desbordan el rect de la capa se cortan pixel a pixel.
 */
void blit_tile_clipped_raw(int dx, int dy, const uint8_t* tile, int tile_px, int cx0, int cy0,
                           int cx1, int cy1) {
  if (!tile) return;
  const int x0 = dx < cx0 ? cx0 : dx;
  const int y0 = dy < cy0 ? cy0 : dy;
  const int x1 = (dx + tile_px) > cx1 ? cx1 : (dx + tile_px);
  const int y1 = (dy + tile_px) > cy1 ? cy1 : (dy + tile_px);
  for (int y = y0; y < y1; ++y) {
    const uint8_t* row = tile + (y - dy) * tile_px;
    for (int x = x0; x < x1; ++x) {
      const uint8_t px = row[x - dx];
      if (px == kDefaultTransparentIndex) continue;
      turtle_gpu_pixel_raw(x, y, px);
    }
  }
}

/** Pinta las celdas no vacias de la rejilla de tiles, recortadas al rect de la capa. */
void paint_tile_grid(const GuiLayer* ly) {
  const GuiTileGrid* grid = &ly->tiles;
  const TurtleTileset* ts = turtle_scene_gui_tileset(grid->tileset_id);
  if (!ts) return;
  const int t = ts->tile_px;
  if (t <= 0) return;
  const int cx0 = ly->x;
  const int cy0 = ly->y;
  const int cx1 = ly->x + ly->w;
  const int cy1 = ly->y + ly->h;
  const int ox = ly->x + grid->x;
  const int oy = ly->y + grid->y;
  for (int r = 0; r < grid->rows; ++r) {
    const int dy = oy + r * t;
    if (dy >= cy1) break;
    for (int c = 0; c < grid->cols; ++c) {
      const int dx = ox + c * t;
      if (dx >= cx1) break;
      const int idx = grid->cells[r * grid->cols + c];
      if (idx < 0) continue;
      blit_tile_clipped_raw(dx, dy, turtle_tileset_tile(ts, idx), t, cx0, cy0, cx1, cy1);
    }
  }
}

void paint_progress_bar(const GuiLayer* ly, const GuiProgressBar* bar) {
  const int bx = ly->x + bar->x;
  const int by = ly->y + bar->y;
  int bw = bar->w;
  int bh = bar->h;
  // Clampeo defensivo al rect de la capa.
  if (bx + bw > ly->x + ly->w) bw = (ly->x + ly->w) - bx;
  if (by + bh > ly->y + ly->h) bh = (ly->y + ly->h) - by;
  if (bw <= 0 || bh <= 0) return;

  // Fondo del bar (parte vacia). 31 = transparente, no pintar.
  if (bar->bg_color_index != kDefaultTransparentIndex) {
    turtle_gpu_fill_rect_raw(bx, by, bw, bh, bar->bg_color_index);
  }

  // Fraccion 0..1 -> pixeles rellenados en el eje de direction.
  int num = bar->value_num;
  int den = bar->value_den > 0 ? bar->value_den : 1;
  if (num < 0) num = 0;
  if (num > den) num = den;
  const int frac_pct = (num * 100) / den;

  // Rango activo (si alguno). Puede reemplazar color y/o sprite base.
  const GuiBarRange* active = resolve_active_range(frac_pct, bar->ranges, bar->range_count);
  uint8_t eff_color = bar->fill_color_index;
  const char* eff_sprite = bar->fill_sprite_id;
  if (active) {
    if (active->alt_color_index >= 0) eff_color = static_cast<uint8_t>(active->alt_color_index);
    if (active->alt_sprite_id[0] != '\0') eff_sprite = active->alt_sprite_id;
  }

  // Sub-rect rellenado segun direction.
  int fx = bx, fy = by, fw = bw, fh = bh;
  switch (bar->direction) {
    case GuiBarDir::LeftToRight: {
      fw = (bw * num) / den;
      break;
    }
    case GuiBarDir::RightToLeft: {
      const int w_filled = (bw * num) / den;
      fx = bx + (bw - w_filled);
      fw = w_filled;
      break;
    }
    case GuiBarDir::TopToBottom: {
      fh = (bh * num) / den;
      break;
    }
    case GuiBarDir::BottomToTop: {
      const int h_filled = (bh * num) / den;
      fy = by + (bh - h_filled);
      fh = h_filled;
      break;
    }
  }

  if (fw > 0 && fh > 0) {
    if (bar->fill_mode == GuiFillMode::Color) {
      if (eff_color != kDefaultTransparentIndex) {
        turtle_gpu_fill_rect_raw(fx, fy, fw, fh, eff_color);
      }
    } else if (eff_sprite[0] != '\0' && !is_sprite_known_missing(eff_sprite)) {
      if (ensure_sprite_scratch_allocated()) {
        int sw = 0;
        int sh = 0;
        if (turtle_scene_load_sprite_pixels(eff_sprite, 0, s_gui_sprite_scratch,
                                            kGuiSpriteScratchCap, &sw, &sh)) {
          blit_tiled_sprite_raw(fx, fy, fw, fh, s_gui_sprite_scratch, sw, sh);
        } else {
          mark_sprite_missing(eff_sprite);
        }
      }
    }
  }

  // Marco opcional de 1 px (dibujado por encima del relleno).
  if (bar->border_color_index >= 0) {
    const uint8_t bc = static_cast<uint8_t>(bar->border_color_index);
    turtle_gpu_fill_rect_raw(bx, by, bw, 1, bc);              // top
    turtle_gpu_fill_rect_raw(bx, by + bh - 1, bw, 1, bc);     // bottom
    turtle_gpu_fill_rect_raw(bx, by, 1, bh, bc);              // left
    turtle_gpu_fill_rect_raw(bx + bw - 1, by, 1, bh, bc);     // right
  }
}

void paint_pip_bar(const GuiLayer* ly, GuiPipBar* bar) {
  bar->has_prev_area = false;
  int val = bar->value;
  int maxv = bar->max_value > 0 ? bar->max_value : 1;
  if (val < 0) val = 0;
  if (val > maxv) val = maxv;
  // No early return on val==0 yet: necesitamos cargar el sprite para conocer sw/sh y borrar
  // la region completa antes de pintar -- sin esto los pips eliminados persisten en transparent_bg.

  // Rango activo puede reemplazar el sprite full.
  const int frac_pct = (val * 100) / maxv;
  const GuiBarRange* active = resolve_active_range(frac_pct, bar->ranges, bar->range_count);
  const char* eff_sprite = bar->sprite_full_id;
  if (active && active->alt_sprite_id[0] != '\0') {
    eff_sprite = active->alt_sprite_id;
  }
  if (!eff_sprite[0]) return;
  if (is_sprite_known_missing(eff_sprite)) return;

  if (!ensure_sprite_scratch_allocated()) return;
  int sw = 0;
  int sh = 0;
  if (!turtle_scene_load_sprite_pixels(eff_sprite, 0, s_gui_sprite_scratch, kGuiSpriteScratchCap,
                                       &sw, &sh)) {
    mark_sprite_missing(eff_sprite);
    return;
  }
  if (sw <= 0 || sh <= 0) return;

  // Recuerda el area de todos los pips (max_value): el proximo frame
  // erase_layer_dynamic_regions la restaura desde la capa estatica ANTES de pintar las capas.
  // Sin esto, reducir `value` deja los pips sobrantes visibles en capas transparent_bg.
  // (Restaurarla aca mismo borraba los tiles/rects/barras de la capa ya pintados debajo.)
  const int step = (bar->direction == GuiPipDir::Horizontal ? sw : sh) + bar->gap_px;
  const int total_w = (bar->direction == GuiPipDir::Horizontal) ? (maxv * step - bar->gap_px) : sw;
  const int total_h = (bar->direction == GuiPipDir::Vertical)   ? (maxv * step - bar->gap_px) : sh;
  bar->prev_area_x = static_cast<int16_t>(ly->x + bar->x);
  bar->prev_area_y = static_cast<int16_t>(ly->y + bar->y);
  bar->prev_area_w = static_cast<int16_t>(total_w);
  bar->prev_area_h = static_cast<int16_t>(total_h);
  bar->has_prev_area = true;

  if (val == 0) return;  // sin pips que pintar (region ya borrada)

  for (int i = 0; i < val; ++i) {
    int px = ly->x + bar->x;
    int py = ly->y + bar->y;
    if (bar->direction == GuiPipDir::Horizontal) {
      px += i * step;
    } else {
      py += i * step;
    }
    // Clamp: si el proximo pip cae fuera del rect de la capa, cortar el loop -- es error de
    // autoria pintar mas pips de los que caben. Silencioso; el editor debe advertir.
    if (px + sw > ly->x + ly->w) break;
    if (py + sh > ly->y + ly->h) break;
    blit_sprite_raw(px, py, s_gui_sprite_scratch, sw, sh);
  }
}

void paint_one_layer(GuiLayer* ly) {
  // Fondo (rectangulo entero de la capa) primero.
  if (!ly->transparent_bg) {
    turtle_gpu_fill_rect_raw(ly->x, ly->y, ly->w, ly->h, ly->bg_color_index);
  }
  // Capa de tiles: justo encima del fondo, debajo de todo el contenido (rects, barras, iconos,
  // texto) -- marcos de caja, decoracion, slots de inventario.
  if (ly->has_tiles) {
    paint_tile_grid(ly);
  }
  // Rectangulos internos, orden del array (0 primero, N-1 encima).
  for (int i = 0; i < ly->rect_count; ++i) {
    const GuiRect& r = ly->rects[i];
    const int rx = ly->x + r.x;
    const int ry = ly->y + r.y;
    // Clampeo defensivo al rect de la capa (el manifest ya suele traerlo bien).
    int rw = r.w;
    int rh = r.h;
    if (rx + rw > ly->x + ly->w) rw = (ly->x + ly->w) - rx;
    if (ry + rh > ly->y + ly->h) rh = (ly->y + ly->h) - ry;
    if (rw <= 0 || rh <= 0) continue;
    turtle_gpu_fill_rect_raw(rx, ry, rw, rh, r.color_index);
  }
  // Barras de progreso -- se pintan despues de rects (asi los rects pueden servir de marco
  // externo) y antes de labels (asi un label puede quedar encima como texto del valor).
  for (int i = 0; i < ly->progress_bar_count; ++i) {
    paint_progress_bar(ly, &ly->progress_bars[i]);
  }
  // Barras de pips -- mismo orden. Cada pip es un blit 1:1 del sprite full (o su swap por rango).
  for (int i = 0; i < ly->pip_bar_count; ++i) {
    paint_pip_bar(ly, &ly->pip_bars[i]);
  }
  // Iconos sprite -- blit 1:1 estatico (con posible flip). Van despues de pip bars asi el autor
  // puede superponer un icono sobre un bar (raro, pero coherente con el orden array).
  for (int i = 0; i < ly->sprite_count; ++i) {
    paint_sprite_icon(ly, &ly->sprites[i]);
  }
  // Etiquetas de texto. Usan turtle_scene_draw_text_absolute-like pero sin
  // proteccion de playfield -- ver turtle_font_draw_fb_raw. El rect del texto del frame previo
  // ya lo borro erase_layer_dynamic_regions (antes de pintar cualquier capa); aca solo se pinta
  // y se recuerda el rect nuevo para borrarlo el proximo frame.
  for (int i = 0; i < ly->label_count; ++i) {
    GuiLabel& lbl = ly->labels[i];
    lbl.has_prev_blit = false;
    if (!s_bundle_json || s_bundle_json_len == 0) continue;
    if (!lbl.font_id[0] || !lbl.text[0]) continue;
    const int glyph_px =
        turtle_scene_font_glyph_px(s_bundle_json, s_bundle_json_len, lbl.font_id);
    if (glyph_px <= 0) continue;
    const int text_w =
        turtle_scene_measure_text(s_bundle_json, s_bundle_json_len, lbl.font_id, lbl.text);
    if (text_w <= 0) continue;
    const int cur_x = ly->x + lbl.x;
    const int cur_y = ly->y + lbl.y;
    const int tint = (lbl.color_index >= 0) ? static_cast<int>(lbl.color_index) : -1;
    turtle_scene_draw_text_raw(s_bundle_json, s_bundle_json_len, lbl.font_id, cur_x, cur_y,
                               lbl.text, tint);
    lbl.prev_blit_x = static_cast<int16_t>(cur_x);
    lbl.prev_blit_y = static_cast<int16_t>(cur_y);
    lbl.prev_blit_w = static_cast<int16_t>(text_w);
    lbl.prev_blit_h = static_cast<int16_t>(glyph_px);
    lbl.has_prev_blit = true;
  }
}

// Fase 1 del pintado: restaura desde s_static_fb las regiones que el contenido dinamico
// (texto de labels, pips) ocupo el frame previo, para que un texto/valor que cambia sobre
// transparent_bg no acumule tinta. Debe correr para TODAS las capas visibles ANTES de pintar
// cualquiera: si se restaurara en medio del pintado de una capa, borraria lo que esa capa (u
// otra de z menor) ya pinto debajo -- tiles, rects, barras (el texto "agujereaba" la caja).
void erase_layer_dynamic_regions(const GuiLayer* ly) {
  for (int i = 0; i < ly->pip_bar_count; ++i) {
    const GuiPipBar& bar = ly->pip_bars[i];
    if (bar.has_prev_area && bar.prev_area_w > 0 && bar.prev_area_h > 0) {
      turtle_gpu_restore_static_rect_fb(bar.prev_area_x, bar.prev_area_y, bar.prev_area_w,
                                        bar.prev_area_h);
    }
  }
  for (int i = 0; i < ly->label_count; ++i) {
    const GuiLabel& lbl = ly->labels[i];
    if (lbl.has_prev_blit && lbl.prev_blit_w > 0 && lbl.prev_blit_h > 0) {
      turtle_gpu_restore_static_rect_fb(lbl.prev_blit_x, lbl.prev_blit_y, lbl.prev_blit_w,
                                        lbl.prev_blit_h);
    }
  }
}

// Rect englobante (coords fb) de todo lo que una capa ocupa o ocupo en pantalla: su rect, mas
// el texto de los labels, que no se recorta a la capa y puede sobresalir. Incluye el rect del
// frame previo (donde estan los pixeles hoy) y, si el contenido cambio, el del texto nuevo.
// Iconos, barras, tiles y rects ya se recortan al rect de la capa.
struct FbBox {
  int x0, y0, x1, y1;
};

void box_add(FbBox* b, int x, int y, int w, int h) {
  if (w <= 0 || h <= 0) return;
  if (x < b->x0) b->x0 = x;
  if (y < b->y0) b->y0 = y;
  if (x + w - 1 > b->x1) b->x1 = x + w - 1;
  if (y + h - 1 > b->y1) b->y1 = y + h - 1;
}

FbBox layer_footprint(const GuiLayer* ly) {
  FbBox b = {ly->x, ly->y, ly->x + ly->w - 1, ly->y + ly->h - 1};
  for (int i = 0; i < ly->label_count; ++i) {
    const GuiLabel& lbl = ly->labels[i];
    if (lbl.has_prev_blit) {
      box_add(&b, lbl.prev_blit_x, lbl.prev_blit_y, lbl.prev_blit_w, lbl.prev_blit_h);
    }
    if (!ly->needs_paint || !s_bundle_json || !lbl.font_id[0] || !lbl.text[0]) continue;
    const int glyph_px = turtle_scene_font_glyph_px(s_bundle_json, s_bundle_json_len, lbl.font_id);
    const int text_w =
        turtle_scene_measure_text(s_bundle_json, s_bundle_json_len, lbl.font_id, lbl.text);
    box_add(&b, ly->x + lbl.x, ly->y + lbl.y, text_w, glyph_px);
  }
  return b;
}

bool boxes_overlap(const FbBox& a, const FbBox& b) {
  return a.x0 <= b.x1 && b.x0 <= a.x1 && a.y0 <= b.y1 && b.y0 <= a.y1;
}

}  // namespace

void turtle_gui_layer_begin_scene(const char* bundle_json, size_t bundle_json_len) {
  s_layer_count = 0;
  s_pending_erase_count = 0;
  s_bundle_json = bundle_json;
  s_bundle_json_len = bundle_json_len;
  reset_missing_sprite_cache();
  if (!bundle_json || bundle_json_len == 0) {
    return;
  }
  const char* end = bundle_json + bundle_json_len;
  const char* gk = strstr_bounded(bundle_json, end, "\"guilayers\"");
  if (!gk) {
    return;  // catalogo vacio, ok
  }
  const char* p = gk + strlen("\"guilayers\"");
  while (p < end && *p != '[') ++p;
  if (p >= end || *p != '[') {
    return;
  }
  if (!ensure_layers_allocated()) {
    return;  // sin memoria: se ignora el catalogo silenciosamente
  }
  ++p;
  int discarded = 0;
  while (p < end && s_layer_count < kMaxGuiLayers) {
    while (p < end && (isspace(static_cast<unsigned char>(*p)) || *p == ',')) {
      ++p;
    }
    if (p >= end || *p == ']') break;
    if (*p != '{') break;
    const char* oe = json_object_end(p);
    if (!oe) break;
    GuiLayer* ly = &s_layers[s_layer_count];
    if (parse_one_layer(p, oe, ly)) {
      ly->needs_paint = true;
      ++s_layer_count;
    } else {
      ++discarded;
    }
    p = oe;
  }
  if (s_layer_count > 0 || discarded > 0) {
    Serial.printf("turtle_gui_layer: %d capas cargadas (%d descartadas)\n", s_layer_count,
                  discarded);
  }
}

void turtle_gui_layer_prewarm_assets(void) {
  for (int li = 0; li < s_layer_count; ++li) {
    const GuiLayer* ly = &s_layers[li];
    for (int i = 0; i < ly->progress_bar_count; ++i) {
      const GuiProgressBar& b = ly->progress_bars[i];
      turtle_scene_prewarm_sprite(b.fill_sprite_id);
      for (int r = 0; r < b.range_count; ++r) {
        turtle_scene_prewarm_sprite(b.ranges[r].alt_sprite_id);
      }
    }
    for (int i = 0; i < ly->pip_bar_count; ++i) {
      const GuiPipBar& b = ly->pip_bars[i];
      turtle_scene_prewarm_sprite(b.sprite_full_id);
      for (int r = 0; r < b.range_count; ++r) {
        turtle_scene_prewarm_sprite(b.ranges[r].alt_sprite_id);
      }
    }
    for (int i = 0; i < ly->sprite_count; ++i) {
      turtle_scene_prewarm_sprite(ly->sprites[i].sprite_id);
    }
    if (ly->has_tiles && ly->tiles.tileset_id[0]) {
      (void)turtle_scene_gui_tileset(ly->tiles.tileset_id);
    }
  }
}

void turtle_gui_layer_release(void) {
  s_layer_count = 0;
  s_pending_erase_count = 0;
  s_bundle_json = nullptr;
  s_bundle_json_len = 0;
  reset_missing_sprite_cache();
}

bool turtle_gui_layer_any_pauses(void) {
  for (int i = 0; i < s_layer_count; ++i) {
    if (s_layers[i].visible && s_layers[i].pauses_scene) return true;
  }
  return false;
}

bool turtle_gui_layer_any_captures_input(void) {
  for (int i = 0; i < s_layer_count; ++i) {
    if (s_layers[i].visible && s_layers[i].captures_input) return true;
  }
  return false;
}

void turtle_gui_layer_paint_all(void) {
  if (s_layer_count == 0) return;
  // Orden por z ascendente. Con kMaxGuiLayers=8 es <=64 comparaciones por frame; O(n^2)
  // insertion sort en un buffer de indices basta y evita mutar el array real (que preserva
  // el orden de manifest para desempate estable).
  int order[kMaxGuiLayers];
  int active = 0;
  for (int i = 0; i < s_layer_count; ++i) {
    if (s_layers[i].visible) {
      order[active++] = i;
    }
  }
  if (active == 0) return;
  for (int i = 1; i < active; ++i) {
    const int cur = order[i];
    const int cur_z = effective_z(&s_layers[cur]);
    int j = i - 1;
    while (j >= 0 && effective_z(&s_layers[order[j]]) > cur_z) {
      order[j + 1] = order[j];
      --j;
    }
    order[j + 1] = cur;
  }
  // Que capas repintar. Antes se repintaban todas en cada frame, y en una escena quieta eso
  // reenviaba ~25k px por SPI (~17 ms) sin que nada cambiara (docs/perf-baseline.md). Ahora una
  // capa se repinta solo si:
  //   1. su contenido cambio (needs_paint: setters con valor distinto, show, set_rect), o
  //   2. la escena ya reescribio el framebuffer debajo de ella este frame (actor que paso por
  //      encima, rect borrado de otra capa, scroll/flip completo): restore_static_dirty borro
  //      sus pixeles en esas celdas, o
  //   3. se solapa con otra capa que se repinta: el borrado de la otra (restaura el fondo
  //      estatico) o su pintado pisan pixeles de esta. Se propaga hasta que no cambie.
  // Asi el resultado es identico a "borrar todas, pintar todas en orden z" para el grupo que
  // cambia, y las capas que nadie toco quedan como estan en el framebuffer.
  FbBox box[kMaxGuiLayers];
  bool repaint[kMaxGuiLayers];
  bool any = false;
  for (int i = 0; i < active; ++i) {
    const GuiLayer* ly = &s_layers[order[i]];
    box[i] = layer_footprint(ly);
    repaint[i] = ly->needs_paint ||
                 turtle_gpu_fb_rect_touched(box[i].x0, box[i].y0, box[i].x1 - box[i].x0 + 1,
                                            box[i].y1 - box[i].y0 + 1);
    any = any || repaint[i];
  }
  if (!any) return;
  for (bool grew = true; grew;) {
    grew = false;
    for (int i = 0; i < active; ++i) {
      if (!repaint[i]) continue;
      for (int j = 0; j < active; ++j) {
        if (!repaint[j] && boxes_overlap(box[i], box[j])) {
          repaint[j] = true;
          grew = true;
        }
      }
    }
  }
  // Dos fases: primero se borra el contenido dinamico del frame previo de las capas a
  // repintar, despues se pintan en orden z (ver erase_layer_dynamic_regions).
  for (int i = 0; i < active; ++i) {
    if (repaint[i]) erase_layer_dynamic_regions(&s_layers[order[i]]);
  }
  for (int i = 0; i < active; ++i) {
    if (!repaint[i]) continue;
    GuiLayer* ly = &s_layers[order[i]];
    paint_one_layer(ly);
    ly->needs_paint = false;
  }
}

bool turtle_gui_layer_show(const char* id, bool has_z_override, int z_override) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  // Mostrar una capa ya visible no la repinta (scripts que llaman show cada frame), salvo que
  // cambie su z.
  if (!ly->visible || has_z_override) ly->needs_paint = true;
  ly->visible = true;
  if (has_z_override) {
    ly->z_override_set = true;
    ly->z_override = static_cast<int16_t>(clamp_int(z_override, -1000, 1000));
  }
  return true;
}

bool turtle_gui_layer_hide(const char* id) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  if (ly->visible) {
    queue_erase_rect(ly->x, ly->y, ly->w, ly->h);
  }
  ly->visible = false;
  ly->z_override_set = false;
  return true;
}

bool turtle_gui_layer_is_visible(const char* id) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  return s_layers[idx].visible;
}

void turtle_gui_layer_hide_all(void) {
  for (int i = 0; i < s_layer_count; ++i) {
    if (s_layers[i].visible) {
      queue_erase_rect(s_layers[i].x, s_layers[i].y, s_layers[i].w, s_layers[i].h);
    }
    s_layers[i].visible = false;
    s_layers[i].z_override_set = false;
  }
}

bool turtle_gui_layer_set_rect(const char* id, int x, int y, int w, int h) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  // Mismo clampeo que parse_one_layer: el rect siempre queda dentro del framebuffer.
  x = clamp_int(x, 0, kSceneW - 1);
  y = clamp_int(y, 0, kSceneH - 1);
  w = clamp_int(w, 1, kSceneW);
  h = clamp_int(h, 1, kSceneH);
  if (x + w > kSceneW) w = kSceneW - x;
  if (y + h > kSceneH) h = kSceneH - y;
  if (x == ly->x && y == ly->y && w == ly->w && h == ly->h) return true;
  if (ly->visible) {
    // Borra el rect viejo entero (simple y correcto tanto al mover como al achicar); el nuevo
    // se pinta completo en el paint_all de este mismo tick.
    queue_erase_rect(ly->x, ly->y, ly->w, ly->h);
  }
  ly->x = static_cast<int16_t>(x);
  ly->y = static_cast<int16_t>(y);
  ly->w = static_cast<int16_t>(w);
  ly->h = static_cast<int16_t>(h);
  ly->needs_paint = true;
  return true;
}

bool turtle_gui_layer_pop_erase_rect(int* x, int* y, int* w, int* h) {
  if (s_pending_erase_count <= 0) return false;
  const GuiEraseRect& r = s_pending_erase[--s_pending_erase_count];
  *x = r.x;
  *y = r.y;
  *w = r.w;
  *h = r.h;
  return true;
}

bool turtle_gui_layer_set_text(const char* id, const char* label_id, const char* str) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  const int li = find_label_index(ly, label_id);
  if (li < 0) return false;
  GuiLabel& lbl = ly->labels[li];
  if (!str) {
    if (lbl.text[0]) ly->needs_paint = true;
    lbl.text[0] = '\0';
    return true;
  }
  const size_t maxlen = sizeof lbl.text - 1;
  // El _hud tipico llama esto cada frame con el mismo valor: solo un texto distinto repinta.
  if (strncmp(lbl.text, str, maxlen) == 0) return true;
  strncpy(lbl.text, str, maxlen);
  lbl.text[maxlen] = '\0';
  ly->needs_paint = true;
  return true;
}

namespace {
int find_progress_bar_index(const GuiLayer* ly, const char* bar_id) {
  if (!ly || !bar_id || !*bar_id) return -1;
  for (int i = 0; i < ly->progress_bar_count; ++i) {
    if (strcmp(ly->progress_bars[i].id, bar_id) == 0) return i;
  }
  return -1;
}
int find_pip_bar_index(const GuiLayer* ly, const char* bar_id) {
  if (!ly || !bar_id || !*bar_id) return -1;
  for (int i = 0; i < ly->pip_bar_count; ++i) {
    if (strcmp(ly->pip_bars[i].id, bar_id) == 0) return i;
  }
  return -1;
}
int find_sprite_icon_index(const GuiLayer* ly, const char* icon_id) {
  if (!ly || !icon_id || !*icon_id) return -1;
  for (int i = 0; i < ly->sprite_count; ++i) {
    if (strcmp(ly->sprites[i].id, icon_id) == 0) return i;
  }
  return -1;
}
}  // namespace

bool turtle_gui_layer_set_progress(const char* id, const char* bar_id, int value_num,
                                   bool has_max, int value_den) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  const int bi = find_progress_bar_index(ly, bar_id);
  if (bi < 0) return false;
  GuiProgressBar& bar = ly->progress_bars[bi];
  const int16_t old_num = bar.value_num;
  const int16_t old_den = bar.value_den;
  if (has_max) {
    bar.value_den = static_cast<int16_t>(clamp_int(value_den, 1, 32767));
  }
  bar.value_num = static_cast<int16_t>(clamp_int(value_num, -32768, 32767));
  if (bar.value_num != old_num || bar.value_den != old_den) ly->needs_paint = true;
  return true;
}

bool turtle_gui_layer_set_pips(const char* id, const char* bar_id, int value, bool has_max,
                               int max_value) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  const int bi = find_pip_bar_index(ly, bar_id);
  if (bi < 0) return false;
  GuiPipBar& bar = ly->pip_bars[bi];
  const int16_t old_value = bar.value;
  const int16_t old_max = bar.max_value;
  if (has_max) {
    bar.max_value = static_cast<int16_t>(clamp_int(max_value, 1, kMaxPipCount));
  }
  bar.value = static_cast<int16_t>(clamp_int(value, 0, bar.max_value));
  if (bar.value != old_value || bar.max_value != old_max) ly->needs_paint = true;
  return true;
}

bool turtle_gui_layer_set_sprite(const char* id, const char* icon_id, const char* sprite_id,
                                 bool has_frame, int frame_index) {
  const int idx = find_layer_index(id);
  if (idx < 0) return false;
  GuiLayer* ly = &s_layers[idx];
  const int ii = find_sprite_icon_index(ly, icon_id);
  if (ii < 0) return false;
  GuiSpriteIcon& icon = ly->sprites[ii];
  if (sprite_id && *sprite_id) {
    const size_t maxlen = sizeof icon.sprite_id - 1;
    if (strncmp(icon.sprite_id, sprite_id, maxlen) != 0) {
      strncpy(icon.sprite_id, sprite_id, maxlen);
      icon.sprite_id[maxlen] = '\0';
      ly->needs_paint = true;
    }
  }
  if (has_frame) {
    const uint8_t frame = static_cast<uint8_t>(clamp_int(frame_index, 0, 255));
    if (frame != icon.frame_index) ly->needs_paint = true;
    icon.frame_index = frame;
  }
  return true;
}
