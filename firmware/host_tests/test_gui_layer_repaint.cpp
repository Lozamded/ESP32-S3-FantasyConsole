// Verificacion en host del repintado selectivo de capas GUI (turtle_gui_layer_paint_all).
// Ver run_gui_layer_repaint_test.sh y README.md.
//
// Corre una secuencia fija de frames con una escena de camara fija simulada (mismo orden que
// turtle_scene.cpp: dirty_reset -> marcar rects -> restore_static_dirty -> actores -> capas GUI
// -> flip) e imprime un hash del framebuffer por frame. Dos modos:
//   old: antes de pintar se fuerza a repintar todas las capas visibles (via show con su mismo
//        z y via flip completo): el comportamiento anterior al arreglo.
//   new: repintado selectivo.
// Los hashes de ambos modos deben coincidir frame a frame. Ademas, en modo new se imprime si
// el frame dejo algo sucio, para comprobar que los frames quietos no envian nada al panel.

#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "../TurtleReader/turtle_gpu.h"
#include "../TurtleReader/turtle_gui_layer.h"
#include "../TurtleReader/turtle_scene.h"
#include "../TurtleReader/turtle_tileset.h"

// ---------------------------------------------------------------- stubs de turtle_scene
// Fuente falsa: cada caracter es un bloque de 5x8 con una columna de separacion (6 px de
// avance), color segun el caracter o el tinte. Suficiente para que texto distinto deje pixeles
// distintos y los huecos dejen ver lo que hay debajo.
static constexpr int kGlyphAdvance = 6;
static constexpr int kGlyphPx = 8;

int turtle_scene_measure_text(const char*, size_t, const char*, const char* str) {
  return str ? static_cast<int>(strlen(str)) * kGlyphAdvance : 0;
}

int turtle_scene_font_glyph_px(const char*, size_t, const char*) {
  return kGlyphPx;
}

int turtle_scene_draw_text_raw(const char*, size_t, const char*, int xfb, int yfb_top,
                               const char* str, int color_index) {
  int x = xfb;
  for (const char* c = str; c && *c; ++c, x += kGlyphAdvance) {
    const uint8_t ci =
        static_cast<uint8_t>(color_index >= 0 ? color_index : 1 + (static_cast<unsigned char>(*c) % 29));
    for (int dy = 0; dy < kGlyphPx; ++dy) {
      for (int dx = 0; dx < kGlyphAdvance - 1; ++dx) {
        turtle_gpu_pixel_raw(x + dx, yfb_top + dy, ci);
      }
    }
  }
  return x - xfb;
}

int turtle_scene_draw_text_absolute(const char*, size_t, const char*, int, int, const char*, int) {
  return 0;
}

// Sprite "pip": 6x6 con esquinas transparentes (31).
bool turtle_scene_load_sprite_pixels(const char* sprite_id, int, uint8_t* out, size_t cap, int* w,
                                     int* h) {
  if (!sprite_id || strcmp(sprite_id, "pip") != 0 || cap < 36) return false;
  for (int y = 0; y < 6; ++y) {
    for (int x = 0; x < 6; ++x) {
      const bool corner = (x == 0 || x == 5) && (y == 0 || y == 5);
      out[y * 6 + x] = corner ? 31 : 9;
    }
  }
  *w = 6;
  *h = 6;
  return true;
}

void turtle_scene_prewarm_sprite(const char*) {}
const TurtleTileset* turtle_scene_gui_tileset(const char*) {
  return nullptr;
}

const uint8_t* turtle_tileset_tile(const TurtleTileset*, int) {
  return nullptr;
}

// ---------------------------------------------------------------- escena simulada
// Coordenadas de escena (Y-arriba, origen abajo-izquierda), playfield = framebuffer entero.
static constexpr int kW = 164;
static constexpr int kH = 124;

struct Actor {
  int x, y, w, h;
  uint8_t color;
  int prev_x, prev_y;
  bool drawn;
};

static Actor s_actor = {10, 108, 10, 10, 20, 0, 0, false};

static bool rects_overlap(int ax, int ay, int aw, int ah, int bx, int by, int bw, int bh) {
  return ax < bx + bw && bx < ax + aw && ay < by + bh && by < ay + ah;
}

// Un frame de escena de camara fija, como draw_all_actors (version reducida a un actor).
static void scene_fixed_frame(void) {
  turtle_gpu_dirty_reset();
  const bool moved = !s_actor.drawn || s_actor.x != s_actor.prev_x || s_actor.y != s_actor.prev_y;
  bool redraw = moved;
  if (moved && s_actor.drawn) {
    turtle_gpu_dirty_mark_scene_rect(s_actor.prev_x, s_actor.prev_y, s_actor.w, s_actor.h);
  }
  int ex = 0, ey = 0, ew = 0, eh = 0;
  while (turtle_gui_layer_pop_erase_rect(&ex, &ey, &ew, &eh)) {
    const int sx0 = ex;
    const int sy0 = kH - ey - eh;
    turtle_gpu_dirty_mark_scene_rect(sx0, sy0, ew, eh);
    if (rects_overlap(s_actor.x, s_actor.y, s_actor.w, s_actor.h, sx0, sy0, ew, eh)) {
      redraw = true;  // Fase 2 de draw_all_actors: actor quieto bajo un rect borrado
    }
  }
  if (redraw) {
    turtle_gpu_dirty_mark_scene_rect(s_actor.x, s_actor.y, s_actor.w, s_actor.h);
  }
  turtle_gpu_restore_static_dirty();
  if (redraw) {
    turtle_gpu_fill_rect_scene(s_actor.x, s_actor.y, s_actor.w, s_actor.h, s_actor.color);
    s_actor.prev_x = s_actor.x;
    s_actor.prev_y = s_actor.y;
    s_actor.drawn = true;
  }
}

// Un frame con scroll: el playfield se repinta entero y se pide flip completo.
static void scene_scroll_frame(void) {
  int ex = 0, ey = 0, ew = 0, eh = 0;
  while (turtle_gui_layer_pop_erase_rect(&ex, &ey, &ew, &eh)) {
    turtle_gpu_restore_static_rect_fb(ex, ey, ew, eh);
  }
  turtle_gpu_restore_static();
  turtle_gpu_fill_rect_scene(s_actor.x, s_actor.y, s_actor.w, s_actor.h, s_actor.color);
  s_actor.prev_x = s_actor.x;
  s_actor.prev_y = s_actor.y;
  s_actor.drawn = true;
  turtle_gpu_request_full_flip();
}

// _hud tipico: llama a los setters cada frame, cambie o no el valor.
static int s_score = 0;
static int s_hp = 3;
static void hud_frame(void) {
  char buf[16];
  snprintf(buf, sizeof buf, "x%d", s_score);
  turtle_gui_layer_set_text("hud", "score", buf);
  turtle_gui_layer_set_pips("hud", "hp", s_hp, false, 0);
}

static const char kBundle[] = R"JSON({
  "guilayers": [
    {"id": "hud", "x": 0, "y": 0, "w": 164, "h": 14, "bg_color_index": 2, "z": 0,
     "text_labels": [{"id": "score", "x": 2, "y": 3, "font": "f", "text": "x0"}],
     "pip_bars": [{"id": "hp", "x": 100, "y": 4, "sprite_full_id": "pip", "gap_px": 1,
                   "value": 3, "max_value": 5}]},
    {"id": "tag", "x": 30, "y": 22, "w": 30, "h": 20, "transparent_bg": true, "z": 5,
     "text_labels": [{"id": "t", "x": 0, "y": 0, "font": "f", "text": "OVERFLOWING", "color_index": 12}]},
    {"id": "menu", "x": 40, "y": 30, "w": 80, "h": 50, "bg_color_index": 5, "z": 10,
     "rects": [{"x": 4, "y": 40, "w": 72, "h": 6, "color_index": 7}],
     "text_labels": [{"id": "title", "x": 4, "y": 4, "font": "f", "text": "MENU"}]},
    {"id": "badge", "x": 90, "y": 60, "w": 40, "h": 16, "transparent_bg": true, "z": 20,
     "text_labels": [{"id": "b", "x": 2, "y": 2, "font": "f", "text": "B", "color_index": 14}]},
    {"id": "note", "x": 0, "y": 90, "w": 20, "h": 10, "transparent_bg": true, "z": 15,
     "text_labels": [{"id": "n", "x": 0, "y": 0, "font": "f", "text": "A", "color_index": 16}]},
    {"id": "side", "x": 70, "y": 86, "w": 40, "h": 14, "bg_color_index": 6, "z": 16}
  ]
})JSON";

static uint32_t fnv1a(const uint8_t* p, size_t n) {
  uint32_t h = 2166136261u;
  for (size_t i = 0; i < n; ++i) {
    h = (h ^ p[i]) * 16777619u;
  }
  return h;
}

int main(int argc, char** argv) {
  if (argc != 2 || (strcmp(argv[1], "old") != 0 && strcmp(argv[1], "new") != 0)) {
    fprintf(stderr, "uso: %s old|new\n", argv[0]);
    return 2;
  }
  const bool old_mode = strcmp(argv[1], "old") == 0;

  turtle_gpu_init();
  // Fondo estatico con franjas verticales, para que un restore mal hecho se note.
  turtle_gpu_cls(1);
  for (int x = 0; x < kW; x += 8) {
    turtle_gpu_fill_rect_raw(x, 0, 4, kH, 3);
  }
  turtle_gpu_snapshot_static();
  turtle_gui_layer_begin_scene(kBundle, sizeof kBundle - 1);

  // Cada caso aislado ejercita una regla de turtle_gui_layer_paint_all por separado
  // (run_gui_layer_repaint_test.sh lista los frames que deben quedar idle).
  constexpr int kFrames = 29;
  for (int f = 0; f < kFrames; ++f) {
    bool scroll = false;
    switch (f) {
      case 0:  // capas iniciales
        turtle_gui_layer_show("hud", false, 0);
        turtle_gui_layer_show("tag", false, 0);
        turtle_gui_layer_show("note", false, 0);
        turtle_gui_layer_show("side", false, 0);
        break;
      case 4: s_score = 1; break;                                  // set_text con valor nuevo
      case 5: s_actor.x = 14; break;                               // actor bajo la HUD (touched)
      case 6: s_actor.x = 34; s_actor.y = 80; break;               // actor bajo "tag"
      case 7:                                                      // capas encima de otras
        turtle_gui_layer_show("menu", false, 0);
        turtle_gui_layer_show("badge", false, 0);
        break;
      case 10:  // "menu" repinta su fondo opaco -> "badge" (transparente, encima) debe repintar
        turtle_gui_layer_set_text("menu", "title", "MENU2");
        turtle_gui_layer_set_text("tag", "t", "SHORT");
        break;
      case 11:  // el borrado del texto de "badge" restaura el fondo sobre "menu" -> "menu" repinta
        turtle_gui_layer_set_text("badge", "b", "BB");
        break;
      case 13: turtle_gui_layer_hide("tag"); break;                // rect borrado por la escena
      case 15:  // texto que crece fuera de su capa, sobre "side" (encima): footprint con texto nuevo
        turtle_gui_layer_set_text("note", "n", "AAAAAAAAAAAAAAA");
        break;
      case 17:  // texto que se achica: su borrado pisa "side": footprint con el texto previo
        turtle_gui_layer_set_text("note", "n", "A");
        break;
      case 19: turtle_gui_layer_set_rect("side", 130, 104, 30, 14); break;  // mover capa sin labels, lejos
      case 21: s_hp = 1; s_actor.x = 64; s_actor.y = 70; break;   // pips bajan, actor bajo "menu"
      case 23: turtle_gui_layer_show("menu", false, 0); break;     // show de capa ya visible
      case 24: scroll = true; break;                               // flip completo (scroll)
      case 26: turtle_gui_layer_hide_all(); break;
      case 27: turtle_gui_layer_show("tag", false, 0); break;      // volver a mostrar tras ocultar
      default: break;
    }
    if (scroll) {
      scene_scroll_frame();
    } else {
      scene_fixed_frame();
    }
    hud_frame();
    if (old_mode) {
      // Referencia: fuerza a repintar todas las capas visibles por dos caminos independientes
      // (show con su mismo z, que no cambia el orden, y un flip completo pendiente, que hace que
      // turtle_gpu_fb_rect_touched de true). Asi romper uno solo de los dos en el codigo bajo
      // prueba no rompe tambien la referencia.
      turtle_gpu_request_full_flip();
      static const struct { const char* id; int z; } kLayers[] = {{"hud", 0}, {"tag", 5}, {"menu", 10}, {"badge", 20}, {"note", 15}, {"side", 16}};
      for (const auto& l : kLayers) {
        if (turtle_gui_layer_is_visible(l.id)) turtle_gui_layer_show(l.id, true, l.z);
      }
    }
    turtle_gui_layer_paint_all();
    const bool sent = turtle_gpu_dirty_valid() || old_mode || scroll;
    printf("F%02d %08x %s\n", f, fnv1a(turtle_gpu_fb_data(), static_cast<size_t>(kW) * kH),
           old_mode ? "-" : (sent ? "sent" : "idle"));
    turtle_gpu_flip_changed();
  }
  return 0;
}
