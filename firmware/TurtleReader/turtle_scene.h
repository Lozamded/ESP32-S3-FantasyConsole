#pragma once

#include <stddef.h>
#include <stdint.h>

/**
 * Sistema de traduccion: idioma actual, lookup de clave, y cambio de idioma.
 * set_language acepta codigos de hasta 7 chars (p. ej. "en", "es").
 * translate busca `key` en la tabla del bundle activo; si falta, copia `key` como fallback.
 */
void turtle_scene_set_language(const char* code);
const char* turtle_scene_get_language(void);
bool turtle_scene_translate(const char* key, char* out, size_t out_size);

/**
 * Dibuja en el framebuffer la escena `scene_id` del bundle (un solo fotograma, sin loop).
 * Ver turtle_scene_begin_runtime() para animacion continua.
 */
bool turtle_scene_draw_cart_bundle(const char* json, size_t json_len, const char* scene_id);

/**
 * Dibuja fondo + tiles, guarda capa estatica, inicializa actores (sprite por defecto,
 * fotogramas en loop a default_anim_fps * speed 1). Requiere turtle_scene_runtime_tick().
 */
bool turtle_scene_begin_runtime(const char* json, size_t json_len, const char* scene_id);

/**
 * Un fotograma de juego: Lua (_update en actores con script) → animacion sprites → redibujo.
 * Llamar tras turtle_input_poll() en el mismo ciclo.
 */
void turtle_scene_runtime_tick(uint32_t delta_ms);

bool turtle_scene_runtime_active(void);
int turtle_scene_target_fps(void);

/**
 * spec/lua/object-script-v0.md "Cambio de escena": un actor Lua pide el cambio via el
 * binding goto_scene(id) (turtle_actor_lua.cpp) -> turtle_scene_request_switch. El cambio
 * real NO se aplica aca ni dentro de turtle_actor_lua_tick_all -- reconstruir s_actors/
 * rebindear Lua mientras esa misma lista se esta iterando la corromperia. Se aplica una vez
 * por fotograma en TurtleReader.ino::loop(), despues de turtle_scene_runtime_tick, via
 * turtle_scene_consume_pending_switch.
 */
void turtle_scene_request_switch(const char* scene_id);
/** Reinicia la escena activa (equivalente a goto_scene con el id de la escena actual). */
void turtle_scene_restart(void);

/** true + copia el id pendiente a out (y limpia el pedido) si turtle_scene_request_switch se
 *  llamo en el fotograma que acaba de terminar. Llamar una vez por iteracion de loop(). */
bool turtle_scene_consume_pending_switch(char* out, size_t out_cap);

/**
 * spec/lua/scene-script-v0.md: si la escena declara `"script": "<stem>"` en su JSON,
 * scripts/<stem>.lua se carga como VM de escena (comparte el lua_State de actores; ver
 * turtle_actor_lua_bind_scene_script). Copia el stem sin extension a `out` y devuelve
 * true; devuelve false si la escena activa no declara script o si aun no hay escena.
 */
bool turtle_scene_script_stem(char* out, size_t out_cap);

/** Actores en runtime (para scripts Lua por objeto). */
int turtle_scene_actor_count(void);
bool turtle_scene_actor_script_stem(int index, char* out, size_t out_cap);
void turtle_scene_actor_set_lua_target(int index);
/** Actor Lua activo (indice 0-based, -1 = ninguno), para guardarlo y restaurarlo. */
int turtle_scene_actor_get_lua_target(void);
bool turtle_scene_actor_pos(int* x, int* y);

/**
 * spec/scene-object-identity-v0.md: buscar/consultar otros actores por id/tag unico de
 * instancia. `index` (para *_at) es 0-based, el mismo indice de s_actors que devuelve
 * turtle_scene_find_actor_by_id -- turtle_actor_lua.cpp suma/resta 1 al exponerlo a Lua como
 * find_by_id/find_by_tag/obj_posx/obj_posy/obj_id/obj_has_tag (convencion Lua 1-based). Los
 * indices son estables mientras no cambie la escena activa (goto_scene la reconstruye).
 */
bool turtle_scene_actor_id(char* out, size_t out_cap);
bool turtle_scene_find_actor_by_id(const char* id, int* out_index);
int turtle_scene_find_actors_by_tag(const char* tag, int* out_indices, int max_out);
bool turtle_scene_actor_pos_at(int index, int* x, int* y);
bool turtle_scene_actor_id_at(int index, char* out, size_t out_cap);
bool turtle_scene_actor_has_tag_at(int index, const char* tag);
/** Mueve el actor Lua; si out_dx/out_dy no son null, devuelve pixeles realmente movidos. */
void turtle_scene_actor_move(int dx, int dy, int* out_dx, int* out_dy);
/** true si el actor Lua actual apoya sobre tile solido o el borde inferior de escena. */
bool turtle_scene_actor_on_ground(void);

/** true si la animacion actual es de un solo ciclo (play_anim repeat=false) y llego al ultimo fotograma. */
bool turtle_scene_actor_anim_done(void);

/** Variables exportadas por instancia (prop(key, default) en Lua).
 *  prop_str: extrae un valor string de "props" del placement actual; false si no existe.
 *  prop_num: extrae un valor numerico (float) de "props"; false si no existe. */
bool turtle_scene_actor_prop_str(const char* key, char* out, size_t outsz);
bool turtle_scene_actor_prop_num(const char* key, float* out);

/** spec/scene-object-links-v0.md: id destino del enlace `name` del actor Lua actual
 *  (link_id) o del actor en `index` 0-based (link_id_at); false si no tiene ese enlace.
 *  No verifica que el destino exista: eso lo hace turtle_scene_find_actor_by_id. */
bool turtle_scene_actor_link_id(const char* name, char* out, size_t outsz);
bool turtle_scene_actor_link_id_at(int index, const char* name, char* out, size_t outsz);

/** Cambia al sprite de la animacion nombrada (loop, velocidad 1). No reinicia si ya esta activa. */
bool turtle_scene_actor_set_anim(const char* name);

/** Igual que set_anim pero con velocidad y repetir; reinicia siempre desde el fotograma 0. */
bool turtle_scene_actor_play_anim(const char* name, float speed, bool repeat);

/** Espejo horizontal del sprite del actor Lua actual (alrededor del ancla del sprite). */
void turtle_scene_actor_set_flip_h(bool flip_h);

/** spec/scene-object-visibility-v0.md: enciende/apaga el dibujo del actor Lua actual.
 *  El script sigue recibiendo _update(dt); solo el redibujo consulta `visible`. */
void turtle_scene_actor_set_visible(bool visible);

/** Activa o desactiva la colision solida del actor Lua actual contra otros actores
 *  que llaman a move(). Corresponde al campo "solid" del JSON del objeto. */
void turtle_scene_actor_set_solid(bool solid);

/** Reposiciona al actor Lua actual en (x, y) espacio escena. Sin colision ni clamp
 *  contra tiles -- teleport puro, pensado para hitboxes/overlays que siguen a otro actor
 *  (ver player_attack.lua). El redibujo por rects sucios detecta el cambio por a->x/y
 *  distintos de last_x/last_y (draw_all_actors) y borra el rect previo. */
void turtle_scene_actor_set_pos(int x, int y);

/** Lee el nombre de la animacion actual del actor en `index` (0-based, mismo indice que
 *  find_by_id/find_by_tag exponen +1). Devuelve false si el indice no es valido o el
 *  actor no tiene animacion activa. */
bool turtle_scene_actor_anim_at(int index, char* out, size_t out_cap);

/** true si el actor en `index` esta espejado horizontalmente (flip_h). Devuelve false
 *  si el indice no es valido (mismo valor que "no espejado" -- el llamador que necesite
 *  distinguir tiene que chequear con obj_posx u otro getter). */
bool turtle_scene_actor_flip_h_at(int index);

/** Espejo vertical del sprite del actor Lua actual. Util para "muerte" cabeza abajo sin
 *  necesidad de otra animacion (ver eneny_snake.lua). */
void turtle_scene_actor_set_flip_v(bool flip_v);

/** true si el actor en `index` esta espejado verticalmente (flip_v); false si no o si el
 *  handle no es valido. Sirve como senal ligera "esta derrotado" sin necesidad de tags
 *  mutables (ver eneny_snake.lua + character.lua). */
bool turtle_scene_actor_flip_v_at(int index);

/** true si el actor en `index` esta actualmente visible (Placement::visible en el JSON
 *  o cambiado en runtime por set_visible). */
bool turtle_scene_actor_visible_at(int index);

/**
 * Overlay de texto del actor Lua actual: (dx, dy) offset desde (x, y) del actor, espacio
 * escena. `str`/`font_id` null o vacio borra el overlay. Persiste hasta el siguiente
 * set_text (no hace falta llamarlo cada frame para mantener el mismo valor visible).
 * El dibujo real ocurre en draw_actor_runtime, integrado con el redibujo por rects sucios
 * (ver draw_all_actors) — no es un blit inmediato.
 * `color_index` (0..30) tiñe cada pixel no transparente del glifo con ese color en vez de
 * usar el color propio del glifo (util para reusar una fuente en varios colores de HUD);
 * -1 (por defecto) = sin tinte, usa los colores tal como se pintaron en el editor.
 */
void turtle_scene_actor_set_text(const char* str, int dx, int dy, const char* font_id,
                                 int color_index = -1);

/** Ancho en px de `str` con `font_id`, usando la escena runtime activa (fuera de ella, 0). */
int turtle_scene_measure_text_active(const char* font_id, const char* str);

/**
 * Dibuja `str` con la fuente `font_id` (resuelta y cacheada desde `bundle_json`, ver
 * spec/asset-bin-v0.md "Fuente (.tfn)"). (sx, sy) = esquina inferior izquierda del primer
 * glifo, espacio escena (misma convencion que spix/fill_rect_scene). Una sola linea (v0).
 * `color_index` (0..30) tiñe el texto igual que en turtle_scene_actor_set_text; -1 = sin tinte.
 * Devuelve el ancho en px dibujado, o 0 si la fuente no se pudo resolver.
 */
int turtle_scene_draw_text(const char* bundle_json, size_t bundle_json_len, const char* font_id,
                           int sx, int sy, const char* str, int color_index = -1);

/** Ancho en px de `str` con `font_id`, sin dibujar. 0 si la fuente no se pudo resolver. */
int turtle_scene_measure_text(const char* bundle_json, size_t bundle_json_len,
                              const char* font_id, const char* str);

/** glyph_px (alto/ancho canonico de cada glifo) de la fuente `font_id`. 0 si no se pudo
 *  resolver. Usado por el pintado de capas GUI para calcular el rect ocupado por un label
 *  antes de repintarlo (necesita w=measure(str), h=glyph_px). */
int turtle_scene_font_glyph_px(const char* bundle_json, size_t bundle_json_len,
                               const char* font_id);

/**
 * spec/hud-border-v0.md: variante para bindings `hud_text`. `(xfb, yfb_top)` = esquina
 * superior-izquierda del primer glifo en coord de framebuffer (Y-abajo). Pixeles que caen
 * dentro del playfield actual son no-op (proteccion contra pintar la zona de juego); el
 * resto se escribe con turtle_gpu_pixel_absolute (mantiene s_static_fb en sync + marca
 * panel-dirty). Devuelve ancho dibujado (px).
 */
int turtle_scene_draw_text_absolute(const char* bundle_json, size_t bundle_json_len,
                                    const char* font_id, int xfb, int yfb_top, const char* str,
                                    int color_index = -1);

/**
 * spec/gui-layer-v0.md: variante para capas GUI apilables. Igual convencion que
 * turtle_scene_draw_text_absolute (coord de framebuffer top-left, `color_index >= 0` tinta)
 * pero SIN restriccion de playfield -- puede pintar sobre la zona de juego (menu de pausa,
 * dialogos). Usa turtle_font_draw_fb_raw internamente.
 */
int turtle_scene_draw_text_raw(const char* bundle_json, size_t bundle_json_len,
                               const char* font_id, int xfb, int yfb_top, const char* str,
                               int color_index = -1);

/**
 * spec/gui-layer-v0.md: variante compartida por barras de progreso (fill_mode="sprite") y
 * barras de pips. Decodifica los pixeles indexados del sprite `sprite_id` (frame 0 o
 * `frame_index`) del bundle actual en el buffer del llamador y devuelve el tamano real. Comparte
 * el cache interno de sprites (mismo que `draw_sprite_for_object` / actores) para no re-parsear.
 * Devuelve `false` si el bundle no esta activo, si `sprite_id` no existe, si `out_cap` es menor
 * que `pw*ph`, o si el sprite es "solido" (sin pixeles indexados; ver
 * extract_palette_index_sprite -- no soportado por capas GUI). Pixeles con indice de paleta 31
 * son transparentes.
 */
bool turtle_scene_load_sprite_pixels(const char* sprite_id, int frame_index, uint8_t* out_pixels,
                                     size_t out_cap, int* out_w, int* out_h);

/**
 * Tileset para la capa de tiles de capas GUI (spec/gui-layer-v0.md "Capa de tiles"). Cache
 * single-entry propia (no pisa las caches de tiles de la escena). Resuelve desde el bundle
 * activo o /tiles/<id>.tts en SD. nullptr si no hay escena activa o la carga fallo (el fallo
 * se memoriza para no reintentar en SD cada fotograma).
 */
struct TurtleTileset;
const TurtleTileset* turtle_scene_gui_tileset(const char* tileset_id);

/** Precarga un sprite en la cache de la escena activa (sin dibujarlo). Para las capas GUI. */
void turtle_scene_prewarm_sprite(const char* sprite_id);

/**
 * Precarga los objetos del bundle cuyo id aparece como token en `text` (el fuente o bytecode
 * de un script: tipicamente `spawn("id", ...)`): su json y sus sprites, para que el primer
 * spawn() no lea de la SD en medio de un frame. Devuelve cuantos stems de script escribio en
 * out_stems (los de esos objetos que tienen "script"). Un id que aparece en un comentario
 * tambien se precarga: cuesta tiempo de carga de escena, nunca un error.
 */
int turtle_scene_prewarm_objects_named_in(const char* text, size_t len, char (*out_stems)[40],
                                          int max_stems);

/**
 * Instancia un nuevo actor en runtime a partir del objeto `obj_id` del bundle activo.
 * Equivale a colocar el objeto en la escena via TurtleStudio, pero ocurre mid-frame.
 * Devuelve el indice 0-based del nuevo actor, o -1 si falla (objeto no existe, slots llenos).
 * El script Lua del objeto (si tiene) se carga y tiquea desde el proximo fotograma.
 * Exponido a Lua como spawn(obj_id, x, y) -> handle (1-based, 0 = fallo).
 */
int  turtle_scene_spawn_actor(const char* obj_id, int x, int y);

/** spawn_arg() API: pares (clave, valor) opcionales que spawn() adjunta al actor creado.
 *  turtle_scene_spawn_arg_get usa s_lua_actor_target (el actor cuyo _update esta corriendo)
 *  para saber de que slot leer -- igual que posx()/posy(). */
void turtle_scene_spawn_args_clear(int actor_idx);
void turtle_scene_spawn_arg_set(int actor_idx, const char* key, double value);
bool turtle_scene_spawn_arg_get(const char* key, double* out_value);

/** actor_set/actor_get (self) y obj_set/obj_get (por handle) en Lua.
 *  Usan el mismo almacen que spawn_arg -- los valores de spawn() son los valores
 *  iniciales; los scripts pueden sobreescribirlos o anadir nuevas claves en runtime. */
void turtle_scene_actor_var_set_self(const char* key, double value);
bool turtle_scene_actor_var_get_at(int actor_idx, const char* key, double* out_value);
