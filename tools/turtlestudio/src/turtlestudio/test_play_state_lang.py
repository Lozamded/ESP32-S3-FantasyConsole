"""Play: state_*, tr/set_lang/get_lang, anim_done, restart_scene y [t[clave]] en etiquetas,
contra turtle_state.cpp / turtle_scene.cpp / turtle_actor_lua.cpp. La logica de sesion corre
siempre; los bindings Lua y la corrida del nivel real requieren lupa (se saltean si no esta).

    PYTHONPATH=src python3 src/turtlestudio/test_play_state_lang.py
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


class StateStoreTests(unittest.TestCase):
    def test_set_get_add(self) -> None:
        st = pr.PlayStateStore()
        self.assertIsNone(st.get("hp"))
        self.assertTrue(st.set("hp", 3))
        self.assertEqual(st.get("hp"), 3)
        self.assertEqual(st.add("hp", -1), 2)
        self.assertEqual(st.add("gears", 5), 5)  # add crea en 0
        self.assertFalse(st.set("", 1))
        self.assertEqual(st.add("", 1), 0)

    def test_int32_wrap_and_slot_cap(self) -> None:
        st = pr.PlayStateStore()
        st.set("big", 2**31 - 1)
        self.assertEqual(st.add("big", 1), -(2**31))
        for i in range(20):
            st.set(f"k{i}", i)
        self.assertEqual(st.get("k14"), 14)  # 16 slots: big + k0..k14
        self.assertIsNone(st.get("k15"))
        self.assertFalse(st.set("k15", 1))
        self.assertTrue(st.set("k0", 99))  # pisar una existente siempre funciona

    def test_long_key_never_found(self) -> None:
        st = pr.PlayStateStore()
        key = "x" * 40
        st.set(key, 1)
        st.set(key, 2)
        self.assertIsNone(st.get(key))
        self.assertEqual(len(st._slots), 2)  # cada set gasto un slot, como en el ESP32


@unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
class SessionTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))
        (self.root / "translations" / "zz_test.csv").write_text(
            "key,en,es\nempty_es,Hi,\nlong,%s,x\n" % ("a" * 200), encoding="utf-8"
        )
        self.data = json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))
        self.tile_px = parse_tile_px_from_manifest(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _row(self, scene_id: str) -> dict:
        return _normalize_row(next(s for s in self.data["scenes"] if s["id"] == scene_id), self.tile_px)

    def test_translate_rules(self) -> None:
        sess = pr.PlaySession(self.root)
        self.assertEqual(sess.language, "en")
        self.assertEqual(sess.translate("textyes"), "Yes")
        self.assertEqual(sess.translate("missing_key"), "missing_key")
        sess.set_language("es")
        self.assertEqual(sess.translate("textyes"), "Sí")
        self.assertEqual(sess.translate("empty_es"), "")  # columna existe, celda vacia
        sess.set_language("fr")
        self.assertEqual(sess.translate("textyes"), "textyes")  # sin columna fr -> clave
        sess.set_language("")
        self.assertEqual(sess.language, "fr")  # vacio se ignora
        sess.set_language("abcdefghij")
        self.assertEqual(sess.language, "abcdefg")  # char[8]
        sess.set_language("en")
        self.assertEqual(len(sess.translate("long").encode()), 127)
        self.assertEqual(sess.resolve_t_placeholders("[t[textyes]]/[t[textno]] [t[open"), "Yes/No [t[open")

    def test_labels_resolved_and_state_survives_scene_change(self) -> None:
        sess = pr.PlaySession(self.root)
        sess.set_language("es")
        intro = self._row("intro")
        sess.begin(intro, self.tile_px, project_target_fps=30, project_anim_fps=8)
        self.assertEqual(sess.scene_id, "intro")
        # [t[presstostart]] (etiqueta con blink, la unica que Play guarda aparte) ya traducida,
        # sin tocar la fila de escena original.
        self.assertEqual([b["lbl"]["text"] for b in sess._blinking_labels], ["presiona confirm"])
        self.assertEqual(intro["text_labels"][0]["text"], "[t[presstostart]]")
        sess.state.set("lifes", 4)
        sess.begin(self._row("Lvl_1"), self.tile_px, project_target_fps=30, project_anim_fps=8)
        self.assertEqual((sess.scene_id, sess.language, sess.state.get("lifes")), ("Lvl_1", "es", 4))
        # Una sesion nueva (= Play otra vez / cargar el cartucho) arranca limpia.
        fresh = pr.PlaySession(self.root)
        self.assertEqual((fresh.language, fresh.state.get("lifes")), ("en", None))


def _lupa_ready() -> bool:
    return plb is not None and plb.lupa_available()


@unittest.skipUnless(_lupa_ready() and (_DEMO / "turtlestudio.json").is_file(), "requires lupa + demo_platformer")
class PlayBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))
        self.data = json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))
        self.tile_px = parse_tile_px_from_manifest(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _session(self, scene_id: str, *, run_entry: bool = True):
        row = _normalize_row(next(s for s in self.data["scenes"] if s["id"] == scene_id), self.tile_px)
        sess = pr.PlaySession(self.root)
        sess.begin(row, self.tile_px, project_target_fps=30, project_anim_fps=8)
        if run_entry:
            plb.EntryLuaBridge(sess).run(self.data.get("entry", "scripts/global.lua"))
        run, bridge = plb.make_run_actor_scripts(sess)
        return sess, run, bridge

    def test_lua_bindings(self) -> None:
        sess, _run, bridge = self._session("Lvl_1", run_entry=False)
        lua = bridge.lua
        lua.execute("""
          R = {}
          R.set = state_set("score", 7.0)
          R.get_default_ignored = state_get("nope", 0)
          R.add = state_add("score", 3)
          R.lang = get_lang()
          set_lang("es")
          R.tr = tr("textyes")
          R.err_bool = select(2, pcall(state_set, "flag", false))
          R.err_frac = select(2, pcall(state_set, "flag", 1.5))
        """)
        r = lua.globals().R
        self.assertEqual((r.set, r.get_default_ignored, r.add, r.lang, r.tr), (7, None, 10, "en", "Sí"))
        self.assertIn("number expected, got boolean", str(r.err_bool))
        self.assertIn("no integer representation", str(r.err_frac))
        self.assertEqual(sess.state.get("score"), 10)

        actor = sess.actors[0]
        bridge.current_actor = actor
        actor.anim_repeat, actor.frame_count, actor.frame_index = False, 4, 2
        self.assertFalse(bridge._l_anim_done())
        actor.frame_index = 3
        self.assertTrue(bridge._l_anim_done())
        actor.anim_repeat = True
        self.assertFalse(bridge._l_anim_done())
        bridge.current_actor = None
        self.assertTrue(bridge._l_anim_done())

        bridge._l_restart_scene()
        self.assertEqual(sess.pending_scene_switch, "Lvl_1")

    def test_entry_and_actors_share_state(self) -> None:
        sess, _run, bridge = self._session("Lvl_1")
        self.assertEqual(sess.state.get("lifes"), 4)  # escrito por global.lua (ENTRY)
        bridge.lua.execute("SEEN = state_get('lifes')")
        self.assertEqual(bridge.lua.globals().SEEN, 4)

    def test_real_level_runs_without_script_errors(self) -> None:
        sess, run, _bridge = self._session("Lvl_1")
        for _ in range(60):
            sess.tick(1 / 30, run)
        errors = [line for line in sess.log if "error" in line.lower() or "attempt to" in line]
        self.assertEqual(errors, [])
        self.assertEqual(sum(a.object_id == "player_attack" for a in sess.actors), 1)
        self.assertEqual(sess.state.get("hp"), 3)


if __name__ == "__main__":
    unittest.main()
