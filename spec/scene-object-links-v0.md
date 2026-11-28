# Enlaces entre instancias de escena (v0)

Extiende **`spec/scene-object-identity-v0.md`** (id unico de instancia + tags, `find_by_id`/`obj_*`) y **`spec/lua/instance-props-v0.md`** (variables por instancia). Define un **enlace**: un campo con nombre en una instancia de escena que apunta a **otra instancia de la misma escena** por su `id`. Caso de uso que lo motiva: un NPC (`robot_1`) y su globo de dialogo (`dialogue_balloon_r1`), que debe aparecer cuando el jugador esta cerca del NPC.

**Estado**: implementado en TurtleStudio (editor, export, Play) y firmware; el firmware solo se verifico compilando, falta probarlo en hardware.

## Motivacion

Hoy el mismo efecto se logra con un prop de texto y una busqueda:

```lua
local owner_h = find_by_id(prop("owner", "robot_1"))
```

Funciona en runtime, pero el enlace es un string opaco: TurtleStudio no sabe que `"robot_1"` es una referencia. Si el robot se renombra o se borra, el globo deja de funcionar en silencio (`find_by_id` devuelve `nil`) y nadie avisa. Un enlace declarado como tal permite:

- **Elegir** el destino de una lista de instancias de la escena, en vez de tipearlo.
- **Validar** en el editor y al exportar que el destino existe.
- **Renombrar sin romper**: cambiar el id de una instancia actualiza todos los enlaces que la apuntan.

El enlace es **solo datos**. El comportamiento (mostrar el globo a 45 px, seguir al dueño, etc.) sigue escrito en Lua. Comportamientos incorporados en el motor quedan para mas adelante (ver "Trabajo futuro").

## No hace falta subir `TURTLECART:1`

Aditivo y opcional, igual que `props`/`tags`/`visible`. Una escena sin `links` se comporta igual que hoy; un firmware sin soporte ignora el campo (y `link()` no existe, asi que un script que lo use falla al cargarse en ese firmware, como cualquier binding nuevo).

## Formato en el JSON de escena

```json
{
  "object": "dialogue_ballown",
  "id": "dialogue_balloon_r1",
  "x": 311, "y": 37,
  "tags": [], "visible": false, "z_index": 0,
  "props": { "radius": 45 },
  "links": { "owner": "robot_1" }
}
```

| Campo | Tipo | Default | Nota |
|---|---|---|---|
| `links` | objeto `{nombre: id}` | omitido | Se omite al guardar si esta vacio, igual que `props`. |
| nombre del enlace | string | — | Letra inicial, luego letras/digitos/`_`, hasta **15** chars. Case-sensitive. |
| destino | string | — | `id` de **otra** instancia colocada en la misma escena. |

- Hasta **4** enlaces por instancia (tope de autoria en TurtleStudio).
- **Direccion**: el enlace va en la instancia **dependiente**, la que actua (globo → robot, no robot → globo). Asi un robot puede tener varios dependientes (globo, cartel con nombre, …) sin que sus datos cambien.
- Un enlace a si misma no es valido. Ciclos (A → B y B → A) son validos: solo son datos.
- No hay enlaces entre escenas: el destino siempre se resuelve en la escena en curso.

## API Lua (VM de actores)

| Firma | Retorno | Efecto |
|---|---|---|
| `link(nombre)` | handle \| `nil` | Handle de la instancia a la que apunta el enlace `nombre` del actor activo. `nil` si el enlace no existe o el destino no esta en la escena. Mismo tipo de handle que `find_by_id` (indice + 1), usable con `obj_posx`, `obj_visible`, etc. |
| `link_id(nombre)` | string \| `nil` | El id destino tal como esta en el JSON, exista o no la instancia. Para depurar (`print`) o para comparar sin resolver. |
| `obj_link(h, nombre)` | handle \| `nil` | Igual que `link`, pero leyendo los enlaces de **otro** actor `h`. De solo lectura, como el resto de la familia `obj_*`. Permite, p. ej., que un actor pregunte "¿a quien pertenece este globo?". |

### Semantica

- **Resolucion por id en cada llamada**: el motor guarda el id destino, no un indice. `link()` hace la misma busqueda que `find_by_id`, asi que el resultado es correcto aunque los actores se hayan reordenado por `z_index` al arrancar. Conviene guardar el handle en una `local` la primera vez, como ya hacen los scripts con `find_by_id`.
- **Estabilidad del handle**: dentro de una ejecucion de escena el handle no cambia, porque v0 no tiene despawn (los slots de actor no se liberan). Si se agrega despawn, ver "Trabajo futuro".
- **Actores creados con `spawn()`** no tienen enlaces: `link()` devuelve `nil`. Tampoco son destinos validos, porque su id de instancia es el nombre del objeto (`turtle_scene_spawn_actor` copia `obj_id` a `instance_id`) y no es unico.
- **Recarga de escena** (`goto_scene`/`restart_scene`): los enlaces se vuelven a leer del bundle junto con el resto de la escena.

### Ejemplo: globo de dialogo

```lua
-- scripts/dialogue_balloon.lua — objeto dialogue_ballown
local radius = prop("radius", 45)
local hide_radius = radius + 5      -- histeresis: no parpadea justo en el borde
local owner_h, player_h
local shown = false

function _update(dt)
  owner_h  = owner_h  or link("owner")
  player_h = player_h or find_by_id("player")
  if not owner_h or not player_h then return end
  local dx = obj_posx(player_h) - obj_posx(owner_h)
  local dy = obj_posy(player_h) - obj_posy(owner_h)
  local d2 = dx * dx + dy * dy
  if not shown and d2 <= radius * radius then
    shown = true
    set_visible(true)
  elseif shown and d2 > hide_radius * hide_radius then
    shown = false
    set_visible(false)
  end
end
```

La instancia arranca con `"visible": false` para que el globo no aparezca un frame al inicio de la escena.

## TurtleStudio

### Modelo (`project.py`)

- `_extract_links(raw)` en paralelo a `_extract_props`: devuelve `{nombre: id}` filtrando nombres invalidos y valores no-string. `normalize_scene_objects_for_save` escribe `links` si no esta vacio.
- `validate_link_name(raw)` con la regla de nombre de arriba.
- `scene_link_problems(objects) -> list[str]`: enlaces cuyo destino no existe en la escena, apunta a si mismo, o tiene un id de mas de **39** chars (el firmware guarda el id de instancia en `char instance_id[40]`, asi que un id mas largo nunca coincide en el ESP32).
- **Al guardar** los enlaces rotos **se conservan**: el usuario puede estar a mitad de un cambio (borro el robot y va a poner otro con el mismo id).

### Editor de escena (`scene_editor.py`)

- Seccion **Enlaces** en el panel de la instancia, junto a Props: tabla `nombre | destino`, con el destino como combo de los ids de las demas instancias de la escena. Botones + / −. Un destino que ya no existe se muestra en naranja con tooltip.
- **Renombrar** una instancia (`_on_object_id_edited`) reescribe todos los enlaces de la escena que apuntaban al id viejo.
- **Borrar** una instancia deja rotos los enlaces que la apuntaban (y se marcan en naranja); no se borran solos.
- **Duplicar** una instancia copia sus enlaces tal cual: el globo duplicado sigue apuntando al mismo dueño hasta que se cambie.
- En el lienzo, con una instancia seleccionada, se dibuja una linea punteada desde ella a cada destino de sus enlaces.

### Exportacion (`build.py`)

`build.py` ya embebe las filas de escena tal cual, asi que `links` llega al bundle sin cambios. Se agrega un `warnings.warn` por cada problema de `scene_link_problems`, sin abortar la exportacion.

### Play (`play_runtime.py` / `play_lua_bridge.py`)

`ActorRuntimeState` gana `links: dict[str, str]` (vacio para actores de `spawn`). `ActorLuaBridge` implementa `link`, `link_id` y `obj_link` contra `session.actors`, con la misma semantica que el firmware, para poder probar scripts sin hardware.

## Firmware (`turtle_scene.cpp` / `turtle_actor_lua.cpp`)

- `parse_placements` copia el JSON crudo de `"links"` a `s_links_store[i]`, en PSRAM, igual que `s_props_store`. Tamaño `kLinksBufSize = 256` bytes por slot: 4 enlaces con nombre de 15 chars y destino de 39 ocupan ~240. Sin campo = `"{}"`. Igual que `props`, un JSON que no entra se descarta **entero** (el actor queda sin enlaces) y se avisa por Serial.
- `sort_actors_by_z_index` mantiene `s_links_store[i]` alineado con `s_placements[i]`/`s_actors[i]`, como ya hace con `s_props_store`.
- `turtle_scene_spawn_actor` deja el slot en `"{}"`.
- Accesores nuevos en `turtle_scene.h`: `turtle_scene_actor_link_id(name, out, size)` (actor activo) y `turtle_scene_actor_link_id_at(idx, name, out, size)` (indice 0-based): extraen el destino con `json_extract_string_for_key`, sin verificar que exista.
- `turtle_actor_lua.cpp` registra `link`, `link_id` (sobre `s_lua_actor_target`) y `obj_link` (sobre `h - 1`). `link`/`obj_link` resuelven con `turtle_scene_find_actor_by_id` y devuelven `idx + 1` o `nil`.
- Play no tenia `prop()`: se agrego junto con los enlaces (misma regla de tipo que el firmware), y Play ahora fija el actor activo mientras carga cada script, como el firmware, para que `prop()`/`link()` a nivel de modulo lean la instancia correcta.

## Fuera de alcance de v0

- Que un enlace **haga** algo por si mismo (seguir, mostrar por distancia, destruir junto al dueño): todo comportamiento va en Lua.
- Busqueda inversa (`linked_from(nombre)`, "¿quien me apunta?"). Hoy se resuelve recorriendo `find_by_tag` + `obj_link`.
- Enlaces a actores creados con `spawn()` y enlaces entre escenas.

## Trabajo futuro (compatible con este formato)

1. **`owner()` para actores de `spawn()`**: el runtime recuerda que actor llamo a `spawn` y el hijo lo pide con `owner()`. Reemplaza los `find_by_id("player")` fijos de, p. ej., `player_attack.lua`. No usa `links`.
2. **Ranuras de enlace en el catalogo**: `objects/Objects/<id>.json` declara los enlaces que sus instancias esperan, p. ej. `"link_slots": {"owner": {"objects": ["robot"]}}`. Solo agrega ayuda en el editor (fila ya creada, combo filtrado por tipo de objeto, aviso si falta); el formato de escena de arriba no cambia.
3. **Enlaces de catalogo a catalogo** (`player` → `player_attack`), para validar y renombrar los nombres de objeto que hoy se pasan a `spawn()` como string.
4. **Despawn**: si se agrega, un handle puede quedar apuntando a un slot reutilizado por otro actor. Opciones: contador de generacion en el handle, o que `link()`/`owner()` devuelvan `nil` cuando el destino murio. Debe decidirse junto con el despawn, no antes.
5. **Comportamientos incorporados** (p. ej. `"show_within": 45`, `"follow": true`) en C++, solo si un patron se repite lo suficiente como para justificar sacarlo de Lua.

## Archivos relacionados

- `firmware/TurtleReader/turtle_scene.cpp`: `parse_placements`, `s_links_store`, `sort_actors_by_z_index`, `turtle_scene_spawn_actor`
- `firmware/TurtleReader/turtle_actor_lua.cpp`: `l_link`, `l_link_id`, `l_obj_link`
- `tools/turtlestudio/src/turtlestudio/project.py`: `_extract_links`, `validate_link_name`, `scene_link_problems`, `normalize_scene_objects_for_save`
- `tools/turtlestudio/src/turtlestudio/scene_editor.py`: seccion Enlaces, `_on_object_id_edited`, dibujo en el lienzo
- `tools/turtlestudio/src/turtlestudio/build.py`: avisos de enlaces rotos
- `tools/turtlestudio/src/turtlestudio/play_runtime.py`, `play_lua_bridge.py`: `links` en `ActorRuntimeState`, bindings de Play
