#include "turtle_actor_lua.h"

#include "turtle_input.h"
#include "turtle_scene.h"
#include "turtle_state.h"

#include <Arduino.h>
#include <SD.h>
#include <esp_heap_caps.h>
#include <stdlib.h>
#include <string.h>

extern "C" {
#include <lua.h>
#include <lauxlib.h>
#include <lualib.h>
}

namespace {

constexpr int kMaxActors = 96;
constexpr int kMaxScriptStem = 40;
// true mientras bind_actors_from_scene/bind_scene_script cargan scripts (ver load_update_ref).
static bool s_prewarm_enabled = false;

static lua_State* s_L = nullptr;
static int s_update_ref[kMaxActors];
static char s_script_stem[kMaxActors][kMaxScriptStem];
static int s_script_actor_count = 0;
// spec/lua/scene-script-v0.md: ref de _update del script de escena (o LUA_NOREF).
// Comparte s_L con los actores -- las globales quedan compartidas a proposito (el
// script de escena tipicamente hace de "controlador" que actua sobre estado global).
static int s_scene_update_ref = LUA_NOREF;

/**
 * Allocator para la VM de actores en PSRAM. La VM se mantiene VIVA durante toda la
 * escena y cada script Lua cargado consume ~3 KB de heap (bytecode + upvalues +
 * globals capturados por _update); con 20+ actores scriptados la DRAM interna (~85
 * KB total en S3N16R8 y ya compartida con SD/FS/Wi-Fi/etc.) se agota y luaL_openlibs
 * o luaL_ref hacen panic → abort() sin traceback claro. La ENTRY VM en TurtleReader.
 * ino es efimera (una sola ejecucion, se cierra al terminar setup) y sigue con el
 * malloc por defecto -- ver ese archivo.
 *
 * Todas las asignaciones van SPIRAM. Es mas lento que DRAM (200-300 ns/byte vs. ~40
 * ns) pero la cache PSRAM del S3 esconde gran parte del costo para acceso secuencial,
 * y el trade-off "juega mas lento" vs. "crashea al cargar" es obvio. Si algun script
 * mide un impacto real en fps, se puede pasar a un allocator hibrido (chico DRAM /
 * grande SPIRAM), pero por ahora simple gana.
 */
static void* actor_lua_alloc(void* ud, void* ptr, size_t osize, size_t nsize) {
  (void)ud;
  (void)osize;
  if (nsize == 0) {
    if (ptr) {
      heap_caps_free(ptr);
    }
    return nullptr;
  }
  if (!ptr) {
    return heap_caps_malloc(nsize, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  }
  return heap_caps_realloc(ptr, nsize, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
}

static int l_serial_print(lua_State* L) {
  int n = lua_gettop(L);
  for (int i = 1; i <= n; i++) {
    if (i > 1) {
      Serial.print('\t');
    }
    const char* msg = luaL_tolstring(L, i, nullptr);
    Serial.print(msg);
    lua_pop(L, 1);
  }
  Serial.println();
  return 0;
}

static int l_axis(lua_State* L) {
  const int neg_btn = static_cast<int>(luaL_checkinteger(L, 1));
  const int pos_btn = static_cast<int>(luaL_checkinteger(L, 2));
  int v = 0;
  if (turtle_input_held(neg_btn)) {
    v -= 1;
  }
  if (turtle_input_held(pos_btn)) {
    v += 1;
  }
  lua_pushinteger(L, v);
  return 1;
}

static int l_posx(lua_State* L) {
  int x = 0;
  int y = 0;
  if (!turtle_scene_actor_pos(&x, &y)) {
    lua_pushinteger(L, 0);
    return 1;
  }
  lua_pushinteger(L, x);
  return 1;
}

static int l_posy(lua_State* L) {
  int x = 0;
  int y = 0;
  if (!turtle_scene_actor_pos(&x, &y)) {
    lua_pushinteger(L, 0);
    return 1;
  }
  lua_pushinteger(L, y);
  return 1;
}

static int lua_round_to_int(lua_Number v) {
  if (v >= 0.0) {
    return static_cast<int>(v + 0.5);
  }
  return static_cast<int>(v - 0.5);
}

static int l_move(lua_State* L) {
  const lua_Number mx = luaL_checknumber(L, 1);
  const lua_Number my = luaL_checknumber(L, 2);
  const int dx = lua_round_to_int(mx);
  const int dy = lua_round_to_int(my);
  int ax = 0;
  int ay = 0;
  turtle_scene_actor_move(dx, dy, &ax, &ay);
  lua_pushinteger(L, ax);
  lua_pushinteger(L, ay);
  return 2;
}

static int l_on_ground(lua_State* L) {
  lua_pushboolean(L, turtle_scene_actor_on_ground());
  return 1;
}

static int l_anim_done(lua_State* L) {
  lua_pushboolean(L, turtle_scene_actor_anim_done());
  return 1;
}

// prop(key [, default]) -- lee variable exportada del placement actual.
// Si default es numero, intenta extraer valor numerico; si es string/nil, extrae string.
// Devuelve default (o nil si no hay default) cuando la clave no existe en "props".
static int l_prop(lua_State* L) {
  const char* key = luaL_checkstring(L, 1);
  if (lua_isnumber(L, 2)) {
    float val = 0.0f;
    if (turtle_scene_actor_prop_num(key, &val)) {
      lua_pushnumber(L, static_cast<lua_Number>(val));
    } else {
      lua_pushvalue(L, 2);
    }
  } else {
    char buf[64];
    if (turtle_scene_actor_prop_str(key, buf, sizeof(buf))) {
      lua_pushstring(L, buf);
    } else if (!lua_isnoneornil(L, 2)) {
      lua_pushvalue(L, 2);
    } else {
      lua_pushnil(L);
    }
  }
  return 1;
}

static int l_set_anim(lua_State* L) {
  const char* name = luaL_checkstring(L, 1);
  turtle_scene_actor_set_anim(name);
  return 0;
}

static int l_play_anim(lua_State* L) {
  const char* name = luaL_checkstring(L, 1);
  const lua_Number speed_n = luaL_optnumber(L, 2, 1.0);
  const bool repeat = lua_gettop(L) >= 3 ? lua_toboolean(L, 3) : true;
  turtle_scene_actor_play_anim(name, static_cast<float>(speed_n), repeat);
  return 0;
}

static int l_flip_h(lua_State* L) {
  turtle_scene_actor_set_flip_h(lua_toboolean(L, 1));
  return 0;
}

/** set_visible(bool) — enciende/apaga el dibujo del actor actual. El script sigue
 *  recibiendo _update(dt) aunque este invisible. Ver spec/scene-object-visibility-v0.md. */
static int l_set_visible(lua_State* L) {
  turtle_scene_actor_set_visible(lua_toboolean(L, 1));
  return 0;
}

/** set_solid(bool) — activa/desactiva la colision solida de este actor contra otros
 *  actores que llaman a move(). Util para bloques destructibles: set_solid(false) al
 *  iniciar la animacion de destruccion para que dejen de bloquear al jugador. */
static int l_set_solid(lua_State* L) {
  turtle_scene_actor_set_solid(lua_toboolean(L, 1));
  return 0;
}

/** set_pos(x, y) — teleport puro del actor actual, sin colision ni clamp. Pensado para
 *  hitboxes/overlays que reposicionan cada frame siguiendo a otro actor (ver
 *  player_attack.lua). El redibujo por rects sucios se encarga de borrar el rect previo. */
static int l_set_pos(lua_State* L) {
  const int x = static_cast<int>(luaL_checkinteger(L, 1));
  const int y = static_cast<int>(luaL_checkinteger(L, 2));
  turtle_scene_actor_set_pos(x, y);
  return 0;
}

/** flip_v(bool) — espejo vertical del sprite del actor actual, misma semantica que flip_h.
 *  Sirve para reutilizar un sprite en su version cabeza abajo (ej. enemigo derrotado). */
static int l_flip_v(lua_State* L) {
  turtle_scene_actor_set_flip_v(lua_toboolean(L, 1));
  return 0;
}

/** spec/lua/object-script-v0.md "Cambio de escena": pide el cambio a `scene_id` -- no se
 *  aplica de inmediato (ver turtle_scene_request_switch), asi que el resto de los actores
 *  siguen recibiendo _update(dt) de la escena VIEJA hasta que termine este fotograma. */
static int l_goto_scene(lua_State* L) {
  const char* scene_id = luaL_checkstring(L, 1);
  turtle_scene_request_switch(scene_id);
  return 0;
}

static int l_restart_scene(lua_State*) {
  turtle_scene_restart();
  return 0;
}

/**
 * text(str, font_id [, dx, dy, color_index]) — overlay de texto del actor actual,
 * persistente hasta el siguiente text(). text("") lo borra. (dx, dy) offset opcional
 * (0,0 = ancla del actor). `color_index` (0..30) opcional tiñe el texto en vez de usar
 * los colores propios del glifo.
 * NOTA: firma distinta a la de la VM ENTRY (text(sx, sy, str, font_id, color_index),
 * coords absolutas escena) — aqui es relativo al actor, como flip_h/set_anim.
 * Ver spec/lua/firmware-bridge-v0.md.
 */
static int l_text(lua_State* L) {
  const char* str = luaL_checkstring(L, 1);
  const char* font_id = luaL_optstring(L, 2, "");
  const int dx = static_cast<int>(luaL_optinteger(L, 3, 0));
  const int dy = static_cast<int>(luaL_optinteger(L, 4, 0));
  const int color_index = static_cast<int>(luaL_optinteger(L, 5, -1));
  turtle_scene_actor_set_text(str, dx, dy, font_id, color_index);
  return 0;
}

/** text_width(str, font_id) -> ancho en px, sin dibujar. */
static int l_text_width(lua_State* L) {
  const char* str = luaL_checkstring(L, 1);
  const char* font_id = luaL_checkstring(L, 2);
  lua_pushinteger(L, turtle_scene_measure_text_active(font_id, str));
  return 1;
}

// spec/scene-object-identity-v0.md: buscar/consultar otros actores por id/tag unico de
// instancia. Handle = indice 1-based (convencion Lua) devuelto por find_by_id/find_by_tag;
// las funciones obj_* lo convierten de vuelta a 0-based antes de llamar a turtle_scene.cpp.

/** self_id() -> id de la instancia cuyo script se esta ejecutando este fotograma. */
static int l_self_id(lua_State* L) {
  char buf[40];
  if (!turtle_scene_actor_id(buf, sizeof buf)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushstring(L, buf);
  return 1;
}

/** spec/scene-object-links-v0.md: resuelve el id destino a handle (indice + 1) o nil. */
static int push_link_handle(lua_State* L, bool found, const char* target) {
  int idx = -1;
  if (!found || !turtle_scene_find_actor_by_id(target, &idx)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushinteger(L, idx + 1);
  return 1;
}

/** link(nombre) -> handle del destino del enlace del actor actual, o nil. */
static int l_link(lua_State* L) {
  const char* name = luaL_checkstring(L, 1);
  char target[40];
  return push_link_handle(L, turtle_scene_actor_link_id(name, target, sizeof target), target);
}

/** link_id(nombre) -> id destino tal como esta en la escena (exista o no), o nil. */
static int l_link_id(lua_State* L) {
  const char* name = luaL_checkstring(L, 1);
  char target[40];
  if (!turtle_scene_actor_link_id(name, target, sizeof target)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushstring(L, target);
  return 1;
}

/** obj_link(handle, nombre) -> handle del destino del enlace de OTRO actor, o nil. */
static int l_obj_link(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  const char* name = luaL_checkstring(L, 2);
  char target[40];
  return push_link_handle(
      L, turtle_scene_actor_link_id_at(handle - 1, name, target, sizeof target), target);
}

/** find_by_id(id) -> handle (entero) o nil si no hay ningun actor con ese id en la escena. */
static int l_find_by_id(lua_State* L) {
  const char* id = luaL_checkstring(L, 1);
  int idx = -1;
  if (!turtle_scene_find_actor_by_id(id, &idx)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushinteger(L, idx + 1);
  return 1;
}

/** find_by_tag(tag) -> tabla (array) de handles, vacia si ninguno matchea. */
static int l_find_by_tag(lua_State* L) {
  const char* tag = luaL_checkstring(L, 1);
  int idxs[kMaxActors];
  const int n = turtle_scene_find_actors_by_tag(tag, idxs, kMaxActors);
  lua_createtable(L, n, 0);
  for (int i = 0; i < n; ++i) {
    lua_pushinteger(L, idxs[i] + 1);
    lua_rawseti(L, -2, i + 1);
  }
  return 1;
}

/** obj_posx(handle) -> X del actor en `handle`, o nil si el handle no es valido. */
static int l_obj_posx(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  int x = 0;
  int y = 0;
  if (!turtle_scene_actor_pos_at(handle - 1, &x, &y)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushinteger(L, x);
  return 1;
}

/** obj_posy(handle) -> Y del actor en `handle`, o nil si el handle no es valido. */
static int l_obj_posy(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  int x = 0;
  int y = 0;
  if (!turtle_scene_actor_pos_at(handle - 1, &x, &y)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushinteger(L, y);
  return 1;
}

/** obj_id(handle) -> id de instancia del actor en `handle`, o nil si el handle no es valido. */
static int l_obj_id(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  char buf[40];
  if (!turtle_scene_actor_id_at(handle - 1, buf, sizeof buf)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushstring(L, buf);
  return 1;
}

/** obj_has_tag(handle, tag) -> true si el actor en `handle` tiene `tag`. */
static int l_obj_has_tag(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  const char* tag = luaL_checkstring(L, 2);
  lua_pushboolean(L, turtle_scene_actor_has_tag_at(handle - 1, tag));
  return 1;
}

/** obj_anim(handle) -> nombre de la animacion activa del actor en `handle`, o nil si
 *  el handle no es valido o el actor no tiene animacion. Sirve para observar el estado
 *  de otro actor (p.ej. si el jugador esta en "attack"/"air_attack") sin canal aparte. */
static int l_obj_anim(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  char buf[33];
  if (!turtle_scene_actor_anim_at(handle - 1, buf, sizeof buf)) {
    lua_pushnil(L);
    return 1;
  }
  lua_pushstring(L, buf);
  return 1;
}

/** obj_flip_h(handle) -> true si el actor en `handle` esta espejado horizontalmente,
 *  false si no o si el handle no es valido. */
static int l_obj_flip_h(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  lua_pushboolean(L, turtle_scene_actor_flip_h_at(handle - 1));
  return 1;
}

/** obj_visible(handle) -> true si el actor en `handle` esta actualmente visible; false
 *  si no o si el handle no es valido. Sirve, p.ej., para que un enemigo detecte si el
 *  hitbox del jugador esta activo antes de hacer AABB (ver eneny_snake.lua). */
static int l_obj_visible(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  lua_pushboolean(L, turtle_scene_actor_visible_at(handle - 1));
  return 1;
}

/** obj_flip_v(handle) -> true si el actor en `handle` esta espejado verticalmente;
 *  false si no o si el handle no es valido. Usado por character.lua como senal de
 *  "enemigo derrotado" (ver eneny_snake.lua). */
static int l_obj_flip_v(lua_State* L) {
  const int handle = static_cast<int>(luaL_checkinteger(L, 1));
  lua_pushboolean(L, turtle_scene_actor_flip_v_at(handle - 1));
  return 1;
}

// Definidas despues de load_update_ref (necesitan forward-ref aqui).
static int l_spawn(lua_State* L);
static int l_spawn_arg(lua_State* L);
static int l_actor_set(lua_State* L);
static int l_actor_get(lua_State* L);
static int l_obj_set(lua_State* L);
static int l_obj_get(lua_State* L);
static int l_tr(lua_State* L);
static int l_set_lang(lua_State* L);
static int l_get_lang(lua_State* L);

static void register_api(lua_State* L) {
  lua_pushcfunction(L, l_serial_print);
  lua_setglobal(L, "print");

  // spec/gui-layer-v0.md: variante "gated" -- las capas con captures_input=true bloquean
  // los btn/btnp de actor mientras el menu esta arriba. La VM ENTRY se queda con la
  // version normal para poder navegar el menu.
  turtle_input_register_lua_actor(L);

  lua_pushcfunction(L, l_axis);
  lua_setglobal(L, "axis");

  lua_pushcfunction(L, l_posx);
  lua_setglobal(L, "posx");

  lua_pushcfunction(L, l_posy);
  lua_setglobal(L, "posy");

  lua_pushcfunction(L, l_move);
  lua_setglobal(L, "move");

  lua_pushcfunction(L, l_on_ground);
  lua_setglobal(L, "on_ground");

  lua_pushcfunction(L, l_anim_done);
  lua_setglobal(L, "anim_done");

  lua_pushcfunction(L, l_prop);
  lua_setglobal(L, "prop");

  lua_pushcfunction(L, l_set_anim);
  lua_setglobal(L, "set_anim");

  lua_pushcfunction(L, l_play_anim);
  lua_setglobal(L, "play_anim");

  lua_pushcfunction(L, l_flip_h);
  lua_setglobal(L, "flip_h");

  lua_pushcfunction(L, l_set_visible);
  lua_setglobal(L, "set_visible");

  lua_pushcfunction(L, l_set_solid);
  lua_setglobal(L, "set_solid");

  lua_pushcfunction(L, l_set_pos);
  lua_setglobal(L, "set_pos");

  lua_pushcfunction(L, l_flip_v);
  lua_setglobal(L, "flip_v");

  lua_pushcfunction(L, l_text);
  lua_setglobal(L, "text");

  lua_pushcfunction(L, l_text_width);
  lua_setglobal(L, "text_width");

  lua_pushcfunction(L, l_goto_scene);
  lua_setglobal(L, "goto_scene");

  lua_pushcfunction(L, l_restart_scene);
  lua_setglobal(L, "restart_scene");

  lua_pushcfunction(L, l_self_id);
  lua_setglobal(L, "self_id");
  lua_pushcfunction(L, l_link);
  lua_setglobal(L, "link");
  lua_pushcfunction(L, l_link_id);
  lua_setglobal(L, "link_id");
  lua_pushcfunction(L, l_obj_link);
  lua_setglobal(L, "obj_link");

  lua_pushcfunction(L, l_find_by_id);
  lua_setglobal(L, "find_by_id");

  lua_pushcfunction(L, l_find_by_tag);
  lua_setglobal(L, "find_by_tag");

  lua_pushcfunction(L, l_obj_posx);
  lua_setglobal(L, "obj_posx");

  lua_pushcfunction(L, l_obj_posy);
  lua_setglobal(L, "obj_posy");

  lua_pushcfunction(L, l_obj_id);
  lua_setglobal(L, "obj_id");

  lua_pushcfunction(L, l_obj_has_tag);
  lua_setglobal(L, "obj_has_tag");

  lua_pushcfunction(L, l_obj_anim);
  lua_setglobal(L, "obj_anim");

  lua_pushcfunction(L, l_obj_flip_h);
  lua_setglobal(L, "obj_flip_h");

  lua_pushcfunction(L, l_obj_visible);
  lua_setglobal(L, "obj_visible");

  lua_pushcfunction(L, l_obj_flip_v);
  lua_setglobal(L, "obj_flip_v");

  lua_pushcfunction(L, l_spawn);
  lua_setglobal(L, "spawn");

  lua_pushcfunction(L, l_spawn_arg);
  lua_setglobal(L, "spawn_arg");

  lua_pushcfunction(L, l_actor_set);
  lua_setglobal(L, "actor_set");

  lua_pushcfunction(L, l_actor_get);
  lua_setglobal(L, "actor_get");

  lua_pushcfunction(L, l_obj_set);
  lua_setglobal(L, "obj_set");

  lua_pushcfunction(L, l_obj_get);
  lua_setglobal(L, "obj_get");

  lua_pushcfunction(L, l_tr);
  lua_setglobal(L, "tr");
  lua_pushcfunction(L, l_set_lang);
  lua_setglobal(L, "set_lang");
  lua_pushcfunction(L, l_get_lang);
  lua_setglobal(L, "get_lang");

  turtle_state_register_lua(L);
}

/**
 * Carga scripts/<stem>.lua en s_L, ejecuta el chunk una vez y devuelve la ref de la
 * global _update (LUA_NOREF ante cualquier fallo). Compartido por scripts de actor y de
 * escena: ambos cargan del mismo directorio, ambos capturan _update global inmediatamente
 * al final del pcall del chunk. `owner_tag` solo se usa para prefijar logs (p.ej. "actor
 * 3" vs "escena") de manera identificable.
 */
// Cache de scripts/<stem>.lua en PSRAM (fuente o bytecode, tal cual el archivo). Antes cada
// actor y cada spawn() releia su script de la SD: 62 lecturas al entrar a una escena con 62
// actores, y una en medio del frame por cada spawn() (tirones de 15-70 ms en lua_act). Los
// scripts no cambian mientras corre el cartucho, asi que la cache vive toda la sesion. Sin
// PSRAM no se cachea nada (la DRAM interna es demasiado escasa) y se lee de la SD como antes.
constexpr int kMaxScriptCache = 32;
struct ScriptCacheEntry {
  char stem[kMaxScriptStem];
  uint8_t* data;
  size_t len;
  uint32_t scanned_gen;  // s_prewarm_gen en que ya se buscaron sus spawn() (0 = nunca)
};
static ScriptCacheEntry s_script_cache[kMaxScriptCache];
static int s_script_cache_count = 0;
static uint32_t s_prewarm_gen = 0;

struct ScriptBuf {
  const uint8_t* data;
  size_t len;
  uint8_t* owned;            // buffer temporal a liberar (no cacheado), o null
  ScriptCacheEntry* entry;   // entrada de cache, o null
};

static void script_release(ScriptBuf* sb) {
  if (sb->owned) {
    free(sb->owned);
  }
  sb->owned = nullptr;
  sb->data = nullptr;
  sb->len = 0;
  sb->entry = nullptr;
}

/** Devuelve el contenido de /scripts/<stem>.lua, de la cache o de la SD. */
static bool script_acquire(const char* stem, const char* owner_tag, ScriptBuf* out) {
  out->data = nullptr;
  out->len = 0;
  out->owned = nullptr;
  out->entry = nullptr;
  for (int i = 0; i < s_script_cache_count; ++i) {
    if (strcmp(s_script_cache[i].stem, stem) == 0) {
      out->entry = &s_script_cache[i];
      out->data = s_script_cache[i].data;
      out->len = s_script_cache[i].len;
      return true;
    }
  }

  char path[64];
  snprintf(path, sizeof path, "/scripts/%s.lua", stem);
  if (!SD.exists(path)) {
    Serial.printf("turtle_actor_lua (%s): falta %s\n", owner_tag, path);
    return false;
  }
  File f = SD.open(path, FILE_READ);
  if (!f) {
    Serial.printf("turtle_actor_lua (%s): no abrio %s\n", owner_tag, path);
    return false;
  }
  // Lectura de un solo golpe a un buffer propio (no un String): scripts/<stem>.lua puede
  // ser texto Lua o bytecode Lua 5.4 precompilado (TurtleStudio exporta bytecode cuando
  // puede, ver tools/turtlestudio/lua_bytecode.py) -- el bytecode trae bytes arbitrarios,
  // incluido \0, que un String armado caracter a caracter no esta pensado para cargar.
  // luaL_loadbuffer ya toma un largo explicito, no depende de terminador nulo.
  const size_t len = f.size();
  const size_t alloc = len > 0 ? len : 1;
  const bool can_cache =
      s_script_cache_count < kMaxScriptCache && strlen(stem) < sizeof s_script_cache[0].stem;
  uint8_t* buf = can_cache ? static_cast<uint8_t*>(heap_caps_malloc(alloc, MALLOC_CAP_SPIRAM))
                           : nullptr;
  const bool cached = buf != nullptr;
  if (!buf) {
    buf = static_cast<uint8_t*>(malloc(alloc));
  }
  if (!buf) {
    Serial.printf("turtle_actor_lua (%s): sin RAM para %s (%u bytes)\n", owner_tag, path,
                  static_cast<unsigned>(len));
    f.close();
    return false;
  }
  const size_t got = f.read(buf, len);
  f.close();
  if (got != len) {
    Serial.printf("turtle_actor_lua (%s): lectura incompleta %s (%u/%u bytes)\n", owner_tag,
                  path, static_cast<unsigned>(got), static_cast<unsigned>(len));
    free(buf);
    return false;
  }
  out->data = buf;
  out->len = len;
  if (cached) {
    ScriptCacheEntry* e = &s_script_cache[s_script_cache_count++];
    snprintf(e->stem, sizeof e->stem, "%s", stem);
    e->data = buf;
    e->len = len;
    e->scanned_gen = 0;
    out->entry = e;
  } else {
    out->owned = buf;
  }
  return true;
}

/** Precarga lo que el script de `entry` puede crear con spawn(): json y sprites de los objetos
 *  que nombra (turtle_scene) y sus propios scripts, recursivamente (un objeto creado puede a
 *  su vez crear otros). Una vez por script y por escena (scanned_gen). */
static void prewarm_spawn_targets(ScriptCacheEntry* entry, int depth) {
  if (!entry || entry->scanned_gen == s_prewarm_gen || depth > 4) {
    return;
  }
  entry->scanned_gen = s_prewarm_gen;
  char stems[8][40];
  const int n = turtle_scene_prewarm_objects_named_in(reinterpret_cast<const char*>(entry->data),
                                                       entry->len, stems, 8);
  for (int i = 0; i < n; ++i) {
    ScriptBuf sb;
    if (script_acquire(stems[i], "precarga", &sb)) {
      prewarm_spawn_targets(sb.entry, depth + 1);
      script_release(&sb);
    }
  }
}

static int load_update_ref(const char* stem, const char* owner_tag) {
  if (!s_L || !stem || !stem[0]) {
    return LUA_NOREF;
  }

  char path[64];
  snprintf(path, sizeof path, "/scripts/%s.lua", stem);

  ScriptBuf sb;
  if (!script_acquire(stem, owner_tag, &sb)) {
    return LUA_NOREF;
  }
  // Solo al armar la escena (bind_*), no en cada spawn(): ahi ya esta todo precargado.
  if (s_prewarm_enabled) {
    prewarm_spawn_targets(sb.entry, 0);
  }

  const char* chunk_name = path;
  int st = luaL_loadbuffer(s_L, reinterpret_cast<const char*>(sb.data), sb.len, chunk_name);
  script_release(&sb);
  if (st != LUA_OK) {
    Serial.printf("turtle_actor_lua (%s): carga %s: %s\n", owner_tag, path,
                  lua_tostring(s_L, -1));
    lua_pop(s_L, 1);
    return LUA_NOREF;
  }

  st = lua_pcall(s_L, 0, 0, 0);
  if (st != LUA_OK) {
    Serial.printf("turtle_actor_lua (%s): init %s: %s\n", owner_tag, path,
                  lua_tostring(s_L, -1));
    lua_pop(s_L, 1);
    return LUA_NOREF;
  }

  lua_getglobal(s_L, "_update");
  if (!lua_isfunction(s_L, -1)) {
    Serial.printf("turtle_actor_lua (%s): %s sin funcion _update(dt)\n", owner_tag, path);
    lua_pop(s_L, 1);
    return LUA_NOREF;
  }

  return luaL_ref(s_L, LUA_REGISTRYINDEX);
}

static int l_spawn(lua_State* L) {
  const char* obj_id = luaL_checkstring(L, 1);
  const int x = lua_round_to_int(luaL_checknumber(L, 2));
  const int y = lua_round_to_int(luaL_checknumber(L, 3));
  const int idx = turtle_scene_spawn_actor(obj_id, x, y);
  if (idx < 0 || idx >= kMaxActors) {
    lua_pushinteger(L, 0);
    return 1;
  }
  // Pares opcionales (clave, valor) a partir del arg 4.
  turtle_scene_spawn_args_clear(idx);
  const int top = lua_gettop(L);
  for (int si = 4; si + 1 <= top; si += 2) {
    if (lua_type(L, si) == LUA_TSTRING && lua_isnumber(L, si + 1)) {
      turtle_scene_spawn_arg_set(idx, lua_tostring(L, si),
                                 (double)lua_tonumber(L, si + 1));
    }
  }
  s_update_ref[idx] = LUA_NOREF;
  s_script_stem[idx][0] = '\0';
  char stem[kMaxScriptStem];
  if (turtle_scene_actor_script_stem(idx, stem, sizeof stem) && stem[0]) {
    snprintf(s_script_stem[idx], sizeof s_script_stem[idx], "%s", stem);
    char tag[32];
    snprintf(tag, sizeof tag, "actor %d spawn", idx);
    // Igual que al cargar la escena: el modulo del actor nuevo corre con EL activo (si no,
    // spawn_arg() a nivel de modulo leeria las variables del creador). Se restaura el
    // creador porque spawn() se llama desde su _update, que sigue corriendo.
    const int creator = turtle_scene_actor_get_lua_target();
    turtle_scene_actor_set_lua_target(idx);
    const int ref = load_update_ref(stem, tag);
    turtle_scene_actor_set_lua_target(creator);
    if (ref != LUA_NOREF) {
      s_update_ref[idx] = ref;
    }
  }
  if (idx + 1 > s_script_actor_count) {
    s_script_actor_count = idx + 1;
  }
  lua_pushinteger(L, idx + 1);
  return 1;
}

// spawn_arg("clave" [, default]) -> numero | default | nil
// Lee el valor que spawn() adjunto al actor actual (usa s_lua_actor_target
// igual que posx()/posy()). Si la clave no existe devuelve el segundo arg o nil.
static int l_spawn_arg(lua_State* L) {
  const char* key = luaL_checkstring(L, 1);
  double val;
  if (turtle_scene_spawn_arg_get(key, &val)) {
    lua_pushnumber(L, (lua_Number)val);
    return 1;
  }
  if (lua_gettop(L) >= 2) {
    lua_pushvalue(L, 2);
  } else {
    lua_pushnil(L);
  }
  return 1;
}

// actor_set("key", value) -- escribe una variable en el actor activo.
static int l_actor_set(lua_State* L) {
  const char* key = luaL_checkstring(L, 1);
  const double val = (double)luaL_checknumber(L, 2);
  turtle_scene_actor_var_set_self(key, val);
  return 0;
}

// tr("key") -> string traducida al idioma activo; fallback a la clave si no esta.
static int l_tr(lua_State* L) {
  const char* key = luaL_checkstring(L, 1);
  char buf[128];
  turtle_scene_translate(key, buf, sizeof buf);
  lua_pushstring(L, buf);
  return 1;
}

// set_lang("es") -- cambia el idioma activo; la escena debe recargarse para aplicar etiquetas.
static int l_set_lang(lua_State* L) {
  const char* code = luaL_checkstring(L, 1);
  turtle_scene_set_language(code);
  return 0;
}

// get_lang() -> "en" -- devuelve el codigo del idioma activo.
static int l_get_lang(lua_State* L) {
  lua_pushstring(L, turtle_scene_get_language());
  return 1;
}

// actor_get("key" [, default]) -- lee una variable del actor activo.
// Misma implementacion que spawn_arg(); registrada con nombre distinto para claridad.
static int l_actor_get(lua_State* L) {
  const char* key = luaL_checkstring(L, 1);
  double val;
  if (turtle_scene_spawn_arg_get(key, &val)) {
    lua_pushnumber(L, (lua_Number)val);
    return 1;
  }
  if (lua_gettop(L) >= 2) {
    lua_pushvalue(L, 2);
  } else {
    lua_pushnil(L);
  }
  return 1;
}

// obj_set(handle, "key", value) -- escribe una variable en otro actor por handle.
static int l_obj_set(lua_State* L) {
  const int idx = static_cast<int>(luaL_checkinteger(L, 1)) - 1;
  const char* key = luaL_checkstring(L, 2);
  const double val = (double)luaL_checknumber(L, 3);
  turtle_scene_spawn_arg_set(idx, key, val);
  return 0;
}

// obj_get(handle, "key" [, default]) -- lee una variable de otro actor por handle.
static int l_obj_get(lua_State* L) {
  const int idx = static_cast<int>(luaL_checkinteger(L, 1)) - 1;
  const char* key = luaL_checkstring(L, 2);
  double val;
  if (turtle_scene_actor_var_get_at(idx, key, &val)) {
    lua_pushnumber(L, (lua_Number)val);
    return 1;
  }
  if (lua_gettop(L) >= 3) {
    lua_pushvalue(L, 3);
  } else {
    lua_pushnil(L);
  }
  return 1;
}

}  // namespace

void turtle_actor_lua_init(void) {
  if (s_L) {
    return;
  }

  s_L = lua_newstate(actor_lua_alloc, nullptr);
  if (!s_L) {
    Serial.println("turtle_actor_lua: lua_newstate fallo (SPIRAM sin bloque suficiente?)");
    return;
  }

  luaL_openlibs(s_L);
  // GC generacional: mejor ajustado que el incremental por defecto para el patron de
  // asignacion tipico de _update(dt) por actor (muchas tablas/closures chicas de vida
  // corta por frame); evita picos de tiempo de frame por pausas del incremental.
  lua_gc(s_L, LUA_GCGEN, 0, 0);
  lua_getglobal(s_L, "math");
  if (!lua_istable(s_L, -1)) {
    lua_pop(s_L, 1);
    luaL_requiref(s_L, LUA_MATHLIBNAME, luaopen_math, 1);
    lua_pop(s_L, 1);
  } else {
    lua_pop(s_L, 1);
  }
  register_api(s_L);

  for (int i = 0; i < kMaxActors; ++i) {
    s_update_ref[i] = LUA_NOREF;
    s_script_stem[i][0] = '\0';
  }
  s_script_actor_count = 0;
}

void turtle_actor_lua_shutdown(void) {
  if (!s_L) {
    return;
  }

  for (int i = 0; i < kMaxActors; ++i) {
    if (s_update_ref[i] != LUA_NOREF) {
      luaL_unref(s_L, LUA_REGISTRYINDEX, s_update_ref[i]);
      s_update_ref[i] = LUA_NOREF;
    }
  }
  if (s_scene_update_ref != LUA_NOREF) {
    luaL_unref(s_L, LUA_REGISTRYINDEX, s_scene_update_ref);
    s_scene_update_ref = LUA_NOREF;
  }

  lua_close(s_L);
  s_L = nullptr;
  s_script_actor_count = 0;
}

void turtle_actor_lua_bind_actors_from_scene(void) {
  if (!s_L) {
    return;
  }

  for (int i = 0; i < kMaxActors; ++i) {
    if (s_update_ref[i] != LUA_NOREF) {
      luaL_unref(s_L, LUA_REGISTRYINDEX, s_update_ref[i]);
      s_update_ref[i] = LUA_NOREF;
    }
    s_script_stem[i][0] = '\0';
  }

  s_script_actor_count = turtle_scene_actor_count();
  if (s_script_actor_count > kMaxActors) {
    s_script_actor_count = kMaxActors;
  }
  // Nueva escena: la cache de sprites/objetos de turtle_scene se vacio, hay que volver a
  // precargar lo que crean los spawn() (aunque los scripts ya esten en cache).
  ++s_prewarm_gen;
  s_prewarm_enabled = true;

  for (int i = 0; i < s_script_actor_count; ++i) {
    char stem[kMaxScriptStem];
    if (!turtle_scene_actor_script_stem(i, stem, sizeof stem)) {
      continue;
    }
    snprintf(s_script_stem[i], sizeof s_script_stem[i], "%s", stem);
    char tag[24];
    snprintf(tag, sizeof tag, "actor %d", i);
    // El cuerpo del modulo corre con este actor activo, para que prop()/link()/spawn_arg()
    // a nivel de modulo lean SU instancia (spec/lua/instance-props-v0.md). Antes quedaba
    // en -1 y prop() devolvia siempre el default.
    turtle_scene_actor_set_lua_target(i);
    const int ref = load_update_ref(stem, tag);
    if (ref != LUA_NOREF) {
      s_update_ref[i] = ref;
    }
  }
  s_prewarm_enabled = false;
  turtle_scene_actor_set_lua_target(-1);
}

void turtle_actor_lua_bind_scene_script(void) {
  if (!s_L) {
    return;
  }
  // spec/lua/scene-script-v0.md: siempre limpiar la ref previa antes de cargar la nueva
  // (o de decidir que la escena entrante no tiene script) -- si no, un goto_scene a una
  // escena sin script mantendria el _update de la escena vieja tickeando indefinidamente.
  if (s_scene_update_ref != LUA_NOREF) {
    luaL_unref(s_L, LUA_REGISTRYINDEX, s_scene_update_ref);
    s_scene_update_ref = LUA_NOREF;
  }
  char stem[kMaxScriptStem];
  if (!turtle_scene_script_stem(stem, sizeof stem)) {
    return;
  }
  s_prewarm_enabled = true;
  s_scene_update_ref = load_update_ref(stem, "escena");
  s_prewarm_enabled = false;
}

void turtle_actor_lua_tick_scene(uint32_t delta_ms) {
  if (!s_L || delta_ms == 0 || s_scene_update_ref == LUA_NOREF) {
    return;
  }
  const float dt = static_cast<float>(delta_ms) / 1000.0f;

  // spec/lua/scene-script-v0.md: la VM de escena no tiene actor asociado. Fijamos target
  // = -1 antes del tick para que cualquier binding actor-scoped que la escena invoque
  // (posx/posy/move/set_anim/...) degrade a no-op/0 en vez de escribir sobre un actor
  // arbitrario. Los bindings estan compartidos con la VM de actores por diseno; los
  // documentados para la escena son print/btn/btnp/axis/goto_scene/find_by_*/obj_*.
  turtle_scene_actor_set_lua_target(-1);

  lua_rawgeti(s_L, LUA_REGISTRYINDEX, s_scene_update_ref);
  if (!lua_isfunction(s_L, -1)) {
    lua_pop(s_L, 1);
    return;
  }
  lua_pushnumber(s_L, static_cast<lua_Number>(dt));
  const int st = lua_pcall(s_L, 1, 0, 0);
  if (st != LUA_OK) {
    const char* err = lua_tostring(s_L, -1);
    Serial.printf("turtle_actor_lua: _update escena: %s\n", err ? err : "?");
    lua_pop(s_L, 1);
  }
}

void turtle_actor_lua_tick_all(uint32_t delta_ms) {
  if (!s_L || delta_ms == 0 || s_script_actor_count <= 0) {
    return;
  }

  const float dt = static_cast<float>(delta_ms) / 1000.0f;
  // snapshot: actores spawneados dentro de este tick no se tiquean hasta el proximo frame.
  const int actor_count_snap = s_script_actor_count;
  for (int i = 0; i < actor_count_snap; ++i) {
    if (s_update_ref[i] == LUA_NOREF) {
      continue;
    }

    turtle_scene_actor_set_lua_target(i);

    lua_rawgeti(s_L, LUA_REGISTRYINDEX, s_update_ref[i]);
    if (!lua_isfunction(s_L, -1)) {
      lua_pop(s_L, 1);
      continue;
    }

    lua_pushnumber(s_L, static_cast<lua_Number>(dt));
    const int st = lua_pcall(s_L, 1, 0, 0);
    if (st != LUA_OK) {
      const char* err = lua_tostring(s_L, -1);
      Serial.printf("turtle_actor_lua: _update actor %d: %s\n", i, err ? err : "?");
      lua_pop(s_L, 1);
    }
  }

  turtle_scene_actor_set_lua_target(-1);
}
