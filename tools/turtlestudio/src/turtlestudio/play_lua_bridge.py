"""Ejecucion real de Lua 5.4 para PlaySession, via lupa compilado contra el Lua 5.4.6
vendorizado en firmware/libraries/lua54 (ver tools/turtlestudio/README.md, seccion
"Play" -- el wheel de PyPI trae Lua 5.5 y NO sirve para esto).

Unico modulo de play_runtime/play_lua_bridge/play_widget que importa lupa: play_widget.py
atrapa ImportError al construirlo y desactiva el tab en vez de romper el arranque de la
app; play_runtime.py no depende de esto y es testeable sin lupa instalado. (lua_bytecode.py
tambien importa lupa, con el mismo criterio de guardia, para compilar bytecode en `build`
-- ver ese modulo; no comparte runtime con este, ver el comentario ahi del porque.)

Reproduce fielmente firmware/TurtleReader/turtle_actor_lua.cpp: UN solo lua_State
compartido por todos los actores con script de la escena (no un runtime por actor) --
cada script se ejecuta una vez al bind (turtle_actor_lua_bind_actors_from_scene /
load_script_update_ref), capturando su `_update` global como referencia propia; los
`local` de nivel de chunk quedan aislados por actor (nuevo chunk = nuevos upvalues en
cada ejecucion), pero variables verdaderamente globales SI se comparten entre actores
que usan el mismo state -- reproducido a proposito, no es un bug de esta capa.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

try:
    import lupa
except ImportError as _exc:  # pragma: no cover - entorno sin build de lupa
    lupa = None  # type: ignore[assignment]
    _IMPORT_ERROR: Exception | None = _exc
else:
    _IMPORT_ERROR = None

from turtlestudio.palette_policy import PALETTE_SIZE
from turtlestudio.play_runtime import ActorRuntimeState, PlaySession, _wrap_int32, build_actor_states, move_actor

# Topes del firmware: kMaxActors (turtle_actor_lua.cpp) == kMaxPlacements (turtle_scene.cpp),
# y kMaxSpawnArgs / kSpawnArgKeyMax (snprintf a char[24] -> 23 chars utiles).
MAX_ACTORS = 96
MAX_ACTOR_VARS = 8
ACTOR_VAR_KEY_MAX = 23


def lupa_available() -> bool:
    return lupa is not None


def lupa_import_error() -> str:
    return str(_IMPORT_ERROR) if _IMPORT_ERROR is not None else ""


def _require_lupa() -> None:
    if lupa is None:
        raise RuntimeError(f"lupa no disponible: {lupa_import_error()}")


def _lua_type_name(value: Any) -> str:
    if value is None:
        return "no value"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (str, bytes)):
        return "string"
    return "table" if hasattr(value, "keys") else type(value).__name__


def _check_string(value: Any, argn: int, fname: str) -> str:
    """luaL_checkstring: acepta strings y numeros (convertidos); otra cosa es error Lua."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise TypeError(f"bad argument #{argn} to '{fname}' (string expected, got {_lua_type_name(value)})")


def _check_integer(value: Any, argn: int, fname: str) -> int:
    """luaL_checkinteger: enteros, floats sin parte decimal y strings que los representen."""
    original = value
    if isinstance(value, (str, bytes)):
        try:
            value = float(value)
        except ValueError:
            value = None
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"bad argument #{argn} to '{fname}' (number expected, got {_lua_type_name(original)})")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"bad argument #{argn} to '{fname}' (number has no integer representation)")
        value = int(value)
    return value


def _register_state_and_lang(g: Any, session: PlaySession) -> None:
    """state_* (turtle_state.cpp) y tr/set_lang/get_lang: los registran tanto la VM ENTRY
    (TurtleReader.ino) como la de actores/escena (turtle_actor_lua.cpp), con el mismo
    almacen y el mismo idioma (los de la PlaySession)."""

    def state_set(key: Any, value: Any) -> int:
        k = _check_string(key, 1, "state_set")
        v = _wrap_int32(_check_integer(value, 2, "state_set"))
        session.state.set(k, v)
        return v

    def state_get(key: Any, *_ignored: Any) -> int | None:
        # Solo la clave: un 2do argumento (p. ej. state_get("x", 0)) se ignora tambien en
        # el firmware, y una clave inexistente devuelve nil, no ese "default".
        return session.state.get(_check_string(key, 1, "state_get"))

    def state_add(key: Any, delta: Any) -> int:
        return session.state.add(
            _check_string(key, 1, "state_add"), _wrap_int32(_check_integer(delta, 2, "state_add"))
        )

    g.state_set = state_set
    g.state_get = state_get
    g.state_add = state_add
    g.tr = lambda key: session.translate(_check_string(key, 1, "tr"))
    g.set_lang = lambda code: session.set_language(_check_string(code, 1, "set_lang"))
    g.get_lang = lambda: session.language


def _round_half_away_from_zero(v: float) -> int:
    """lua_round_to_int (turtle_actor_lua.cpp) -- NO es round() de Python (banker's)."""
    if v >= 0.0:
        return int(v + 0.5)
    return int(v - 0.5)


# ----------------------------------------------------------------------
# VM de actores: un lua_State compartido, contexto "actor activo" mutable
# (equivalente a turtle_scene_actor_set_lua_target)
# ----------------------------------------------------------------------


class ActorLuaBridge:
    def __init__(self, session: PlaySession) -> None:
        _require_lupa()
        self.session = session
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)  # type: ignore[union-attr]
        self.current_actor: ActorRuntimeState | None = None
        self._update_refs: dict[int, Any] = {}  # id(actor) -> _update
        # spec/lua/scene-script-v0.md: _update capturada del script de escena, o None.
        # Comparte el mismo lua_State que los actores (mismo trade-off que el firmware
        # -- ver turtle_actor_lua.cpp `s_scene_update_ref`).
        self._scene_update_ref: Any = None
        self._register()

    def _register(self) -> None:
        g = self.lua.globals()
        g.print = self._l_print
        g.btn = self._l_btn
        g.btnp = self._l_btnp
        g.axis = self._l_axis
        g.posx = self._l_posx
        g.posy = self._l_posy
        g.move = self._l_move
        g.on_ground = self._l_on_ground
        g.set_anim = self._l_set_anim
        g.play_anim = self._l_play_anim
        g.flip_h = self._l_flip_h
        g.flip_v = self._l_flip_v
        g.set_visible = self._l_set_visible
        g.set_solid = self._l_set_solid
        g.set_pos = self._l_set_pos
        g.text = self._l_text
        g.text_width = self._l_text_width
        g.goto_scene = self._l_goto_scene
        g.find_by_id = self._l_find_by_id
        g.find_by_tag = self._l_find_by_tag
        g.obj_posx = self._l_obj_posx
        g.obj_posy = self._l_obj_posy
        g.obj_id = self._l_obj_id
        g.obj_has_tag = self._l_obj_has_tag
        g.obj_anim = self._l_obj_anim
        g.obj_flip_h = self._l_obj_flip_h
        g.obj_flip_v = self._l_obj_flip_v
        g.obj_visible = self._l_obj_visible
        g.self_id = self._l_self_id
        g.prop = self._l_prop
        g.anim_done = self._l_anim_done
        g.restart_scene = self._l_restart_scene
        _register_state_and_lang(g, self.session)
        g.spawn = self._l_spawn
        g.spawn_arg = self._l_spawn_arg
        g.actor_set = self._l_actor_set
        g.actor_get = self._l_actor_get
        g.obj_set = self._l_obj_set
        g.obj_get = self._l_obj_get
        g.link = self._l_link
        g.link_id = self._l_link_id
        g.obj_link = self._l_obj_link

    # -- puente, firmas verificadas contra turtle_actor_lua.cpp -----------

    def _l_print(self, *args: Any) -> None:
        self.session.log.append("\t".join(str(a) for a in args))

    def _l_btn(self, i: Any) -> bool:
        return self.session.input.held(int(i))

    def _l_btnp(self, i: Any) -> bool:
        return self.session.input.pressed(int(i))

    def _l_axis(self, neg: Any, pos: Any) -> int:
        v = 0
        if self.session.input.held(int(neg)):
            v -= 1
        if self.session.input.held(int(pos)):
            v += 1
        return v

    def _l_posx(self) -> int:
        a = self.current_actor
        return int(a.x) if a is not None else 0

    def _l_posy(self) -> int:
        a = self.current_actor
        return int(a.y) if a is not None else 0

    def _l_move(self, dx: Any, dy: Any) -> tuple[int, int]:
        a = self.current_actor
        if a is None or self.session.tile_index is None:
            return 0, 0
        idx = _round_half_away_from_zero(float(dx))
        idy = _round_half_away_from_zero(float(dy))
        return move_actor(
            a, idx, idy, self.session.tile_index, self.session.fw, self.session.fh,
            self.session.actors,
        )

    def _l_on_ground(self) -> bool:
        a = self.current_actor
        return bool(a.grounded) if a is not None else False

    def _l_set_anim(self, name: Any) -> None:
        a = self.current_actor
        if a is not None:
            self.session.set_anim(a, str(name))

    def _l_play_anim(self, name: Any, speed: Any = 1.0, repeat: Any = True) -> None:
        a = self.current_actor
        if a is not None:
            self.session.play_anim(a, str(name), float(speed), bool(repeat))

    def _l_flip_h(self, value: Any = False) -> None:
        a = self.current_actor
        if a is not None:
            a.flip_h = bool(value)

    def _l_flip_v(self, value: Any = False) -> None:
        a = self.current_actor
        if a is not None:
            a.flip_v = bool(value)

    def _l_set_visible(self, value: Any = False) -> None:
        a = self.current_actor
        if a is not None:
            a.visible = bool(value)

    def _l_set_solid(self, value: Any = False) -> None:
        a = self.current_actor
        if a is not None:
            a.solid = bool(value)

    def _l_set_pos(self, x: Any, y: Any) -> None:
        """Teleport puro sin colision ni clamp -- misma semantica que
        turtle_scene_actor_set_pos en firmware (ver player_attack.lua)."""
        a = self.current_actor
        if a is not None:
            a.x = int(x)
            a.y = int(y)

    def _l_text(self, s: Any, font_id: Any = "", dx: Any = 0, dy: Any = 0, color_index: Any = -1) -> None:
        a = self.current_actor
        if a is not None:
            self.session.set_text(a, str(s), int(dx), int(dy), str(font_id), int(color_index))

    def _l_text_width(self, s: Any, font_id: Any) -> int:
        return self.session.measure_text(str(font_id), str(s))

    def _l_anim_done(self) -> bool:
        # turtle_scene_actor_anim_done: true si la animacion es de un solo ciclo
        # (play_anim repeat=false) y esta en el ultimo fotograma; sin actor activo, true.
        a = self.current_actor
        if a is None:
            return True
        return (not a.anim_repeat) and (a.frame_index + 1 >= a.frame_count)

    def _l_restart_scene(self) -> None:
        # turtle_scene_restart: un goto_scene diferido a la escena activa.
        if self.session.scene_id:
            self.session.request_scene_switch(self.session.scene_id)

    def _l_goto_scene(self, scene_id: Any) -> None:
        """spec/lua/object-script-v0.md "Cambio de escena": mismo diferido que
        turtle_scene_request_switch en firmware -- solo guarda el pedido, play_widget.py lo
        aplica despues de terminar el tick de este fotograma."""
        self.session.request_scene_switch(str(scene_id))

    # -- spec/scene-object-identity-v0.md: buscar/consultar otros actores -----------
    # Handle = indice 1-based en session.actors (equivalente al indice de s_actors en
    # turtle_scene.cpp, ver turtle_scene_find_actor_by_id/turtle_scene_actor_pos_at).

    def _actor_at_handle(self, handle: Any) -> ActorRuntimeState | None:
        try:
            idx = int(handle) - 1
        except (TypeError, ValueError):
            return None
        if 0 <= idx < len(self.session.actors):
            return self.session.actors[idx]
        return None

    def _l_find_by_id(self, oid: Any) -> int | None:
        oid_s = str(oid)
        for i, a in enumerate(self.session.actors):
            if a.id == oid_s:
                return i + 1
        return None

    def _l_find_by_tag(self, tag: Any) -> Any:
        tag_s = str(tag)
        handles = [i + 1 for i, a in enumerate(self.session.actors) if tag_s in a.tags]
        return self.lua.table_from(handles)

    def _l_obj_posx(self, handle: Any) -> int | None:
        a = self._actor_at_handle(handle)
        return int(a.x) if a is not None else None

    def _l_obj_posy(self, handle: Any) -> int | None:
        a = self._actor_at_handle(handle)
        return int(a.y) if a is not None else None

    def _l_obj_id(self, handle: Any) -> str | None:
        a = self._actor_at_handle(handle)
        return a.id if a is not None else None

    def _l_obj_has_tag(self, handle: Any, tag: Any) -> bool:
        a = self._actor_at_handle(handle)
        return a is not None and str(tag) in a.tags

    def _l_obj_anim(self, handle: Any) -> str | None:
        a = self._actor_at_handle(handle)
        if a is None or not a.anim_name:
            return None
        return a.anim_name

    def _l_obj_flip_h(self, handle: Any) -> bool:
        a = self._actor_at_handle(handle)
        return a is not None and a.flip_h

    def _l_obj_flip_v(self, handle: Any) -> bool:
        a = self._actor_at_handle(handle)
        return a is not None and a.flip_v

    def _l_obj_visible(self, handle: Any) -> bool:
        a = self._actor_at_handle(handle)
        return a is not None and a.visible

    def _l_self_id(self) -> str | None:
        a = self.current_actor
        return a.id if a is not None else None

    def _l_prop(self, key: Any, default: Any = None) -> Any:
        # turtle_actor_lua.cpp l_prop: el TIPO del default decide la lectura (numero -> float,
        # si no -> string truncado a 63 bytes); sin la clave, devuelve el default tal cual.
        a = self.current_actor
        value = a.props.get(str(key)) if a is not None else None
        if isinstance(default, (int, float)) and not isinstance(default, bool):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
            try:
                return float(str(value)) if value is not None else default
            except ValueError:
                return default
        if value is None:
            return default
        if isinstance(value, bool):
            text = "true" if value else "false"
        else:
            text = str(value)
        return text.encode("utf-8")[:63].decode("utf-8", "ignore")

    # -- spawn y variables por actor (turtle_actor_lua.cpp l_spawn / l_spawn_arg / ...) ---

    @staticmethod
    def _var_set(a: ActorRuntimeState, key: Any, value: Any) -> None:
        # turtle_scene_spawn_arg_set: clave truncada a 23 chars; si ya existe se pisa, si
        # la tabla esta llena (8) la clave nueva se ignora en silencio.
        k = str(key)[:ACTOR_VAR_KEY_MAX]
        if not k:
            return
        if k in a.vars or len(a.vars) < MAX_ACTOR_VARS:
            a.vars[k] = float(value)

    @staticmethod
    def _lua_number(value: Any) -> float | None:
        # lua_isnumber: numeros y strings numericos.
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, (str, bytes)):
            try:
                return float(value)
            except ValueError:
                return None
        return None

    def _l_spawn(self, obj_id: Any, x: Any, y: Any, *args: Any) -> int:
        """Actor nuevo al final de la lista (id de instancia = id de objeto, sin tags/props/
        enlaces, visible, z 0), con su script cargado en el acto. Devuelve handle o 0. No se
        tickea hasta el frame siguiente (tick() toma una foto de la lista)."""
        oid = str(obj_id)
        actors = self.session.actors
        if not oid or len(actors) >= MAX_ACTORS:
            self.session.log.append(f'spawn("{oid}"): sin slots libres' if oid else "spawn: id vacio")
            return 0
        placement = {
            "object": oid,
            "id": oid,
            "x": _round_half_away_from_zero(float(x)),
            "y": _round_half_away_from_zero(float(y)),
        }
        built = build_actor_states(self.session.project_root, [placement])
        if not built:
            self.session.log.append(f'spawn("{oid}"): objeto o sprite invalido')
            return 0
        a = built[0]
        # Pares (clave, valor) desde el arg 4; un par con clave no-string o valor no
        # numerico se salta, igual que el loop de l_spawn.
        for i in range(0, len(args) - 1, 2):
            key, value = args[i], self._lua_number(args[i + 1])
            if isinstance(key, (str, bytes)) and value is not None:
                self._var_set(a, key.decode() if isinstance(key, bytes) else key, value)
        actors.append(a)
        self._load_actor_script(a)
        return len(actors)

    def _var_get(self, a: ActorRuntimeState | None, key: Any, default: Any) -> Any:
        if a is None:
            return default
        value = a.vars.get(str(key)[:ACTOR_VAR_KEY_MAX])
        return default if value is None else value

    def _l_spawn_arg(self, key: Any, default: Any = None) -> Any:
        return self._var_get(self.current_actor, key, default)

    def _l_actor_set(self, key: Any, value: Any) -> None:
        a = self.current_actor
        if a is not None:
            self._var_set(a, key, float(value))

    def _l_actor_get(self, key: Any, default: Any = None) -> Any:
        return self._var_get(self.current_actor, key, default)

    def _l_obj_set(self, handle: Any, key: Any, value: Any) -> None:
        a = self._actor_at_handle(handle)
        if a is not None:
            self._var_set(a, key, float(value))

    def _l_obj_get(self, handle: Any, key: Any, default: Any = None) -> Any:
        return self._var_get(self._actor_at_handle(handle), key, default)

    def _resolve_link(self, a: ActorRuntimeState | None, name: Any) -> int | None:
        if a is None:
            return None
        target = a.links.get(str(name))
        return self._l_find_by_id(target) if target else None

    def _l_link(self, name: Any) -> int | None:
        return self._resolve_link(self.current_actor, name)

    def _l_link_id(self, name: Any) -> str | None:
        a = self.current_actor
        return a.links.get(str(name)) if a is not None else None

    def _l_obj_link(self, handle: Any, name: Any) -> int | None:
        return self._resolve_link(self._actor_at_handle(handle), name)

    # -- bind / tick --------------------------------------------------

    def bind_actors(self, actors: list[ActorRuntimeState]) -> None:
        """Equivalente a turtle_actor_lua_bind_actors_from_scene + load_script_update_ref:
        carga y ejecuta /scripts/<stem>.lua una vez por actor con script, capturando su
        `_update` global inmediatamente despues (antes de que el siguiente actor lo
        pise, si comparte stem)."""
        self._update_refs.clear()
        for a in actors:
            self._load_actor_script(a)

    def _load_actor_script(self, a: ActorRuntimeState) -> bool:
        """Ejecuta scripts/<stem>.lua con `a` como actor activo y guarda su `_update`.
        Las refs se indexan por el objeto actor, no por id: los actores de spawn() comparten
        id (= id de objeto), y dos turtle_soul no deben pisarse el _update."""
        stem = a.script_stem
        if not stem:
            return False
        path = self.session.project_root / "scripts" / f"{stem}.lua"
        if not path.is_file():
            self.session.log.append(f'falta scripts/{stem}.lua (actor "{a.id}")')
            return False
        # Actor activo durante el cuerpo del modulo, para que prop()/link()/spawn_arg() a
        # nivel de modulo lean ESTE actor (instance-props-v0.md). Se restaura despues: un
        # spawn() ocurre dentro del _update del creador, que sigue corriendo.
        previous = self.current_actor
        self.current_actor = a
        try:
            src = path.read_text(encoding="utf-8")
            self.lua.execute(src)
        except Exception as exc:  # lupa.LuaError u otro error de sintaxis
            self.session.log.append(f'error cargando scripts/{stem}.lua: {exc}')
            return False
        finally:
            self.current_actor = previous
        update_fn = self.lua.globals()["_update"]
        if update_fn is None or not callable(update_fn):
            self.session.log.append(f'scripts/{stem}.lua sin funcion _update(dt) (actor "{a.id}")')
            return False
        self._update_refs[id(a)] = update_fn
        return True

    def bind_scene_script(self, stem: str | None) -> None:
        """spec/lua/scene-script-v0.md: equivalente a turtle_actor_lua_bind_scene_script.
        Debe llamarse DESPUES de bind_actors -- cada execute pisa la global `_update`, y
        aca capturamos la del script de escena al final para no colisionar. Un `stem` None
        (o script inexistente) desactiva la VM de escena limpiamente."""
        self._scene_update_ref = None
        if not stem:
            return
        path = self.session.project_root / "scripts" / f"{stem}.lua"
        if not path.is_file():
            self.session.log.append(f'falta scripts/{stem}.lua (escena)')
            return
        try:
            src = path.read_text(encoding="utf-8")
            self.lua.execute(src)
        except Exception as exc:  # lupa.LuaError u otro error de sintaxis
            self.session.log.append(f'error cargando scripts/{stem}.lua (escena): {exc}')
            return
        update_fn = self.lua.globals()["_update"]
        if update_fn is None or not callable(update_fn):
            self.session.log.append(f'scripts/{stem}.lua sin funcion _update(dt) (escena)')
            return
        self._scene_update_ref = update_fn

    def tick(self, actors: list[ActorRuntimeState], dt_seconds: float) -> None:
        # spec/lua/scene-script-v0.md: la VM de escena tickea ANTES de los actores. Sin
        # actor activo (current_actor = None), los bindings actor-scoped que la escena
        # invoque no-opean con seguridad -- mismo patron que target=-1 en firmware.
        if self._scene_update_ref is not None:
            self.current_actor = None
            try:
                self._scene_update_ref(dt_seconds)
            except Exception as exc:
                self.session.log.append(f'_update escena: {exc}')
        # Foto de la lista: los actores creados con spawn() durante este tick no corren hasta
        # el frame siguiente (actor_count_snap en turtle_actor_lua_tick_all).
        for a in list(actors):
            update_fn = self._update_refs.get(id(a))
            if update_fn is None:
                continue
            self.current_actor = a
            try:
                update_fn(dt_seconds)
            except Exception as exc:  # lupa.LuaError -- log y seguir, como lua_pcall
                self.session.log.append(f'_update actor "{a.id}": {exc}')
        self.current_actor = None


# ----------------------------------------------------------------------
# VM de ENTRY: corre una sola vez en begin(), igual que runCartEntryLua() en setup().
# Su dibujo queda invisible en cuanto arranca la escena (turtle_scene_begin_runtime hace
# cls + snapshot_static), asi que aca cls/pix/spix/flip son no-op deliberados -- Play
# mode siempre tiene una escena, nunca el caso "cartucho de solo splash" donde ENTRY
# persistiria en hardware real.
# ----------------------------------------------------------------------


class EntryLuaBridge:
    def __init__(self, session: PlaySession) -> None:
        _require_lupa()
        self.session = session
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)  # type: ignore[union-attr]
        self._register()

    def _register(self) -> None:
        g = self.lua.globals()
        g.print = lambda *a: self.session.log.append("\t".join(str(x) for x in a))
        g.cls = lambda *a: None
        g.pix = lambda *a: None
        g.spix = lambda *a: None
        g.flip = lambda: None
        g.W = self.session.viewport_w
        g.H = self.session.viewport_h
        g.COLORS = PALETTE_SIZE
        g.btn = lambda i: self.session.input.held(int(i))
        g.btnp = lambda i: False  # sin poll() antes de ENTRY en hardware real -- fuera de alcance v0
        g.text = lambda sx, sy, s, font_id, color_index=-1: self.session.measure_text(str(font_id), str(s))
        g.text_width = lambda s, font_id: self.session.measure_text(str(font_id), str(s))
        _register_state_and_lang(g, self.session)

    def run(self, entry_relpath: str) -> None:
        path = (self.session.project_root / entry_relpath).resolve()
        if not path.is_file():
            return
        try:
            src = path.read_text(encoding="utf-8")
            self.lua.execute(src)
        except Exception as exc:  # lupa.LuaError u otro error de sintaxis
            self.session.log.append(f"error en ENTRY ({entry_relpath}): {exc}")


# ----------------------------------------------------------------------
# Fabrica: enlaza un ActorLuaBridge a session.tick() sin que play_runtime.py
# importe lupa.
# ----------------------------------------------------------------------


def make_run_actor_scripts(session: PlaySession) -> tuple[Callable[[list[ActorRuntimeState], float], None], ActorLuaBridge]:
    bridge = ActorLuaBridge(session)
    bridge.bind_actors(session.actors)
    # spec/lua/scene-script-v0.md: bind_scene_script DESPUES de bind_actors -- ambos
    # ejecutan chunks Lua que pisan la global _update; capturamos la de escena al final
    # para que la ref sobreviva. Mismo orden que turtle_scene_begin_runtime en firmware.
    bridge.bind_scene_script(session.scene_script_stem)
    return bridge.tick, bridge
