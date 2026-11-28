"""Pruebas de spawn()/spawn_arg()/actor_set/obj_set en Play (play_lua_bridge.py), contra la
semantica de turtle_actor_lua.cpp. Requiere lupa; se saltea si no esta. Corre sobre una COPIA
temporal de demo_platformer (agrega objetos/scripts de prueba ahi, no en el proyecto real).

    PYTHONPATH=src python3 src/turtlestudio/test_play_spawn.py
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from turtlestudio import play_runtime as pr
from turtlestudio.scene_editor import _normalize_row
from turtlestudio.tiles import parse_tile_px_from_manifest

try:
    from turtlestudio import play_lua_bridge as plb
except Exception:  # pragma: no cover
    plb = None  # type: ignore[assignment]

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"

_SPAWNER = """
local n = 0
function _update(dt)
  n = n + 1
  if n == 1 then
    local h1 = spawn("t_child", posx() + 10, posy(), "speed", 7, 99, 1, "bad", "x")
    local h2 = spawn("t_child", 1.5, -2.5)
    local h3 = spawn("no_such_object", 0, 0)
    -- Tras spawn() el creador sigue siendo el actor activo.
    SPAWN_RESULT = { h1, h2, h3, self_id() }
    obj_set(h2, "from_parent", 3)
  end
end
"""

_CHILD = """
local speed = spawn_arg("speed", 1)   -- a nivel de modulo: debe leer SUS args
local ticks = 0
function _update(dt)
  ticks = ticks + 1
  actor_set("ticks", ticks)
  actor_set("speed_seen", speed)
  actor_set("parent_val", actor_get("from_parent", -1))
end
"""


def _lupa_ready() -> bool:
    return plb is not None and plb.lupa_available()


@unittest.skipUnless(_lupa_ready() and (_DEMO / "turtlestudio.json").is_file(), "requires lupa + demo_platformer")
class PlaySpawnTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))
        gear = json.loads((self.root / "objects" / "Objects" / "gear.json").read_text(encoding="utf-8"))
        for oid, script in (("t_spawner", "t_spawner"), ("t_child", "t_child")):
            obj = dict(gear, id=oid, name=oid, script=script)
            obj.pop("collision", None)
            (self.root / "objects" / "Objects" / f"{oid}.json").write_text(json.dumps(obj), encoding="utf-8")
        (self.root / "scripts" / "t_spawner.lua").write_text(_SPAWNER, encoding="utf-8")
        (self.root / "scripts" / "t_child.lua").write_text(_CHILD, encoding="utf-8")
        self.data = json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))
        self.tile_px = parse_tile_px_from_manifest(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _session(self, scene_id: str, extra_objects: list[dict] | None = None, keep_objects: bool = True):
        scenes = {s["id"]: s for s in self.data["scenes"]}
        row = dict(scenes[scene_id])
        objs = list(row.get("objects") or []) if keep_objects else []
        row["objects"] = objs + (extra_objects or [])
        row = _normalize_row(row, self.tile_px)
        sess = pr.PlaySession(self.root)
        sess.begin(row, self.tile_px, project_target_fps=30, project_anim_fps=8)
        run, bridge = plb.make_run_actor_scripts(sess)
        return sess, run, bridge

    def test_spawn_semantics(self) -> None:
        sess, run, bridge = self._session(
            "Lvl_1", [{"object": "t_spawner", "id": "spawner", "x": 40, "y": 40}], keep_objects=False
        )
        self.assertEqual([a.id for a in sess.actors], ["spawner"])
        sess.tick(1 / 30, run)

        res = bridge.lua.globals().SPAWN_RESULT
        self.assertEqual((res[1], res[2], res[3], res[4]), (2, 3, 0, "spawner"))
        self.assertEqual([a.id for a in sess.actors], ["spawner", "t_child", "t_child"])
        c1, c2 = sess.actors[1], sess.actors[2]
        # Posicion: redondeo lejos de cero, como lua_round_to_int.
        self.assertEqual((c1.x, c1.y), (50, 40))
        self.assertEqual((c2.x, c2.y), (2, -3))
        # Pares validos de spawn() (claves string + valor numerico); el resto se ignora.
        self.assertEqual(c1.vars, {"speed": 7.0})
        self.assertEqual(c2.vars, {"from_parent": 3.0})
        self.assertTrue(c1.visible)
        self.assertEqual((c1.tags, c1.props, c1.links), ((), {}, {}))
        # Los hijos no corren en el frame en que nacieron.
        self.assertNotIn("ticks", c1.vars)
        self.assertTrue(any("no_such_object" in line for line in sess.log))

        sess.tick(1 / 30, run)
        # Cada hijo tiene su propio _update (mismo id "t_child", refs no se pisan) y su
        # spawn_arg() a nivel de modulo leyo SUS args.
        self.assertEqual((c1.vars["ticks"], c2.vars["ticks"]), (1.0, 1.0))
        self.assertEqual((c1.vars["speed_seen"], c2.vars["speed_seen"]), (7.0, 1.0))
        self.assertEqual((c1.vars["parent_val"], c2.vars["parent_val"]), (-1.0, 3.0))

    def test_actor_vars_limits(self) -> None:
        sess, _run, bridge = self._session("Lvl_1", keep_objects=False)
        a = pr.ActorRuntimeState(id="a", x=0, y=0, pw=1, ph=1, origin_x=0, origin_y=0, col_x0=0,
                                 col_y0=0, col_x1=1, col_y1=1, sprite_id="s", frame_count=1)
        for i in range(10):
            bridge._var_set(a, f"k{i}", i)
        self.assertEqual(len(a.vars), plb.MAX_ACTOR_VARS)
        bridge._var_set(a, "k0", 42)  # pisar una existente siempre funciona
        self.assertEqual(a.vars["k0"], 42.0)
        bridge._var_set(a, "x" * 30, 1)
        self.assertNotIn("x" * 23, a.vars)  # tabla llena: clave nueva ignorada

    def test_spawn_cap(self) -> None:
        sess, _run, bridge = self._session("Lvl_1", keep_objects=False)
        while len(sess.actors) < plb.MAX_ACTORS:
            self.assertGreater(bridge._l_spawn("t_child", 0, 0), 0)
        self.assertEqual(bridge._l_spawn("t_child", 0, 0), 0)

    def test_demo_balloon_reacts_to_player(self) -> None:
        # Lvl_1 real: character.lua spawnea player_attack en su primer _update; despues el
        # jugador se mueve a mano para probar el globo (enlace owner -> robot_1).
        sess, run, _bridge = self._session("Lvl_1")
        sess.tick(1 / 30, run)
        self.assertEqual(sum(a.object_id == "player_attack" for a in sess.actors), 1)
        balloon = next(a for a in sess.actors if a.id == "dialogue_balloon_r1")
        robot = next(a for a in sess.actors if a.id == "robot_1")
        player = next(a for a in sess.actors if a.id == "player")
        self.assertFalse(balloon.visible)
        player.x, player.y = robot.x - 30, robot.y
        sess.tick(1 / 30, run)
        self.assertTrue(balloon.visible)
        player.x = robot.x - 60
        sess.tick(1 / 30, run)
        self.assertFalse(balloon.visible)
        self.assertFalse([line for line in sess.log if "dialogue_balloon" in line], sess.log)

if __name__ == "__main__":
    unittest.main()
