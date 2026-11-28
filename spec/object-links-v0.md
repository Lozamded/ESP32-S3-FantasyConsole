# Enlaces de objeto (catalogo) y `owner()` (v0)

Complementa **`spec/scene-object-links-v0.md`** (enlaces entre instancias de una escena, ya implementado) con el nivel **global**: enlaces definidos en el **editor de objetos**, en `objects/Objects/<id>.json`, que valen para todas las instancias de ese objeto en cualquier escena. Cubre los puntos 1–3 de "Trabajo futuro" de ese documento.

**Estado**: paso 1 (`spawn` en Play) implementado; pasos 2–4 pendientes. Junto con el paso 1 se corrigio el firmware para que el cuerpo de modulo de un script corra con SU actor activo (al cargar la escena y en `spawn`): antes `prop()`/`link()`/`spawn_arg()` a nivel de modulo leian el default o al creador.

## Dos tipos de enlace de objeto

Un enlace de objeto tiene nombre y un **tipo**:

| Tipo | Apunta a | Para que | Se lee en Lua con |
|---|---|---|---|
| `object` | otro objeto del catalogo (un tipo, no una instancia) | lo que el objeto **crea**: proyectiles, hitbox, efectos (`player` → `player_attack`) | `spawn_link(nombre, x, y, ...)`, `link_object(nombre)` |
| `instance` | nada todavia: es una **ranura** que cada instancia llena en el editor de escena | lo que cada instancia **necesita**: un globo necesita un `owner` | `link(nombre)` (ya existe) |

- `object` reemplaza los nombres de objeto escritos como string en `spawn("player_attack", ...)`: el editor valida que el objeto exista.
- `instance` no cambia el formato de escena ni el runtime: solo hace que el editor de escena ofrezca la ranura ya creada (y opcionalmente filtrada por tipo de objeto) en cada instancia, y avise si quedo sin llenar.

Ademas, independiente de los enlaces: **`owner()`**, el actor que llamo a `spawn()`, para que un actor creado sepa quien lo creo.

## Formato en `objects/Objects/<id>.json`

```json
{
  "id": "player",
  "script": "character",
  "links": {
    "attack": { "kind": "object", "object": "player_attack" },
    "soul":   { "kind": "object", "object": "turtle_soul" }
  }
}
```

```json
{
  "id": "dialogue_ballown",
  "script": "dialogue_balloon",
  "links": {
    "owner": { "kind": "instance", "objects": ["robot"], "required": true }
  }
}
```

| Campo | Tipo | Nota |
|---|---|---|
| `links` | objeto `{nombre: enlace}` | Se omite si esta vacio. Mismos nombres validos que en escena (letra inicial, letras/digitos/`_`, max 15). Hasta **4** por objeto. |
| `kind` | `"object"` \| `"instance"` | Requerido. |
| `object` | string | Solo `kind: "object"`: id de otro objeto del catalogo. |
| `objects` | array de string, opcional | Solo `kind: "instance"`: tipos de objeto aceptados como destino. Vacio/ausente = cualquiera. |
| `required` | bool, opcional (default `false`) | Solo `kind: "instance"`: el editor de escena avisa si una instancia deja la ranura vacia. |

Un nombre no puede repetirse entre los dos tipos dentro del mismo objeto.

## API Lua (VM de actores)

| Firma | Retorno | Efecto |
|---|---|---|
| `spawn_link(nombre, x, y [, clave, valor, ...])` | handle \| `0` | Igual que `spawn`, pero el objeto sale del enlace `object` llamado `nombre` del objeto del actor actual. `0` si el enlace no existe o el spawn falla (mismo retorno de error que `spawn`). |
| `link_object(nombre)` | string \| `nil` | Id de objeto del enlace `object` `nombre`, p. ej. para pasarlo a `spawn` o compararlo con `obj_id`. |
| `owner()` | handle \| `nil` | Actor que creo a este con `spawn`/`spawn_link`. `nil` para actores colocados en la escena. |
| `obj_owner(h)` | handle \| `nil` | Igual, para otro actor. |

`link(nombre)`, `link_id`, `obj_link` no cambian: siguen leyendo los enlaces de **instancia** de la escena. Una ranura `instance` declarada en el objeto se llena en la escena, asi que se lee igual que hoy.

### Ejemplo: `player_attack` sin ids fijos

```lua
-- character.lua (player)
spawn_link("attack", posx(), posy())      -- antes: spawn("player_attack", ...)

-- player_attack.lua
local player_h = nil
function _update(dt)
  player_h = player_h or owner()            -- antes: find_by_id("player")
  if not player_h then return end
  ...
end
```

### Semantica de `owner()`

- Se fija en el momento del `spawn` y no cambia. Un actor creado desde el script de escena (que no es un actor) no tiene dueño: `owner()` devuelve `nil`.
- El handle es estable dentro de una ejecucion de escena porque v0 no tiene despawn (ver "Fuera de alcance").
- Un actor creado por otro actor creado tambien tiene dueño: su creador directo. No hay `owner()` transitivo.

## TurtleStudio

### Editor de objetos (`object_editor.py`)

Seccion **Enlaces**, junto a Animaciones/Colision: tabla `nombre | tipo | destino`.

- Tipo `object`: destino = combo con los objetos del catalogo (sin el propio objeto).
- Tipo `instance`: destino = lista de tipos de objeto aceptados (multi-seleccion, vacia = cualquiera) y casilla **Requerido**.
- Un destino `object` que ya no existe (objeto borrado) se marca en naranja. Los objetos no se pueden renombrar desde el editor hoy, asi que no hay reescritura por renombre.

### Editor de escena (`scene_editor.py`)

- Al seleccionar una instancia, la seccion Enlaces muestra primero las **ranuras declaradas** por su objeto (nombre fijo, sin boton −), y despues los enlaces libres que ya existen.
- El combo de destino de una ranura con `objects` lista solo instancias de esos tipos.
- La linea de avisos de la escena suma: ranura `required` vacia, y destino de un tipo no aceptado.
- El formato guardado no cambia: una ranura llena es un enlace normal en `links` de la instancia.

### Exportacion (`build.py`)

- El JSON de cada objeto ya se copia entero al paquete SD (`objects/<id>.json`), asi que `links` llega al firmware sin cambios. Tambien ya se exportan **todos** los objetos del catalogo, aunque solo se usen via `spawn_link`.
- Se agrega un `warnings.warn` por enlace `object` a un objeto inexistente y por ranura `required` vacia, sin abortar.

### Play (`play_runtime.py` / `play_lua_bridge.py`)

Play **no implementa `spawn()` hoy**. Requisito previo: agregar `spawn`/`spawn_arg` a Play con la misma semantica que el firmware (actor nuevo al final de la lista, script cargado al momento, sin props ni enlaces de instancia). Sobre eso: `spawn_link`, `link_object`, `owner`, `obj_owner`. `ActorRuntimeState` gana `owner_id: str | None` (id de instancia del creador; se resuelve a handle con la misma busqueda que `find_by_id`).

## Firmware (`turtle_scene.cpp` / `turtle_actor_lua.cpp`)

- `owner()`: `static int s_actor_owner[kMaxPlacements]` (indice del creador o `-1`). `turtle_scene_spawn_actor` recibe el indice del actor activo (`s_lua_actor_target`, o `-1` desde el script de escena) y lo guarda; los actores colocados quedan en `-1`. `sort_actors_by_z_index` corre antes de cualquier spawn, asi que no hace falta reordenar este array.
- `link_object(nombre)`: busca `links.<nombre>` con `kind == "object"` dentro del JSON del objeto del actor activo (`resolve_object_json(actor->obj_id)`, el mismo acceso que usa `init_actor_from_placement`) y devuelve su campo `object`. Si `resolve_object_json` resulta lento en runtime (lectura de SD), cachear el JSON crudo de `links` por actor al inicializarlo, en un buffer PSRAM de 256 bytes por slot como `s_links_store`.
- `spawn_link` = `link_object` + el camino actual de `l_spawn`.
- Las ranuras `instance` no necesitan nada en el firmware.

## Fuera de alcance de v0

- **Despawn**: sigue sin existir. Cuando se agregue, `owner()` y los handles de enlace pueden quedar apuntando a un slot reutilizado; se decide con el despawn (contador de generacion, o `nil` si el destino murio).
- Herencia de enlaces entre objetos, enlaces a scripts/escenas/sonidos (solo objetos).
- Renombrar objetos desde TurtleStudio (y por lo tanto reescribir enlaces por renombre).

## Orden de implementacion sugerido

1. `spawn` en Play (requisito para probar todo lo demas sin hardware).
2. `owner()` / `obj_owner()`, firmware + Play. Migrar `player_attack.lua` a `owner()`.
3. Enlaces `object` en el editor de objetos + `spawn_link`/`link_object`. Migrar `character.lua`.
4. Ranuras `instance` en el editor de objetos + su uso en el editor de escena. Declarar `owner` en `dialogue_ballown`.
