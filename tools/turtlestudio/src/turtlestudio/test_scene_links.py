"""Pruebas de enlaces entre instancias de escena (spec/scene-object-links-v0.md): modelo,
bindings de Play (sin lupa: se llaman los metodos del puente directamente) y smoke del editor
de escena sobre una COPIA temporal de demo_platformer.

    PYTHONPATH=src python3 src/turtlestudio/test_scene_links.py
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import types
import unittest
import warnings
from pathlib import Path

from turtlestudio.project import (
    _extract_links,
    rename_link_targets,
    scene_link_problems,
    validate_link_name,
)

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"


class LinkModelTests(unittest.TestCase):
    def test_extract_links_filters(self) -> None:
        raw = {"links": {"owner": "robot_1", "9bad": "x", "empty": "", "num": 3,
                         "a": "t1", "b": "t2", "c": "t3", "d": "t4"}}
        links = _extract_links(raw)
        self.assertEqual(list(links), ["owner", "a", "b", "c"])  # max 4, invalidos fuera
        self.assertEqual(_extract_links({}), {})
        self.assertEqual(_extract_links({"links": []}), {})

    def test_validate_link_name(self) -> None:
        self.assertEqual(validate_link_name(" owner "), "owner")
        for bad in ("", "1x", "a-b", "x" * 16):
            with self.assertRaises(ValueError):
                validate_link_name(bad)

    def test_problems_and_rename(self) -> None:
        objs = [
            {"id": "robot_1"},
            {"id": "balloon", "links": {"owner": "robot_1", "me": "balloon", "gone": "nope"}},
            {"id": "x" * 45},
            {"id": "far", "links": {"t": "x" * 45}},
        ]
        problems = {(i, n, r) for i, n, r in scene_link_problems(objs)}
        self.assertEqual(problems, {("balloon", "me", "self"), ("balloon", "gone", "missing"), ("far", "t", "too_long")})
        self.assertEqual(rename_link_targets(objs, "robot_1", "robot_one"), 1)
        self.assertEqual(objs[1]["links"]["owner"], "robot_one")


class PlayLinkBindingTests(unittest.TestCase):
    """Los metodos del puente no dependen de lupa; se invocan sobre un stub."""

    def _bridge(self, actors):
        from turtlestudio.play_lua_bridge import ActorLuaBridge

        stub = types.SimpleNamespace(session=types.SimpleNamespace(actors=actors), current_actor=None)
        for name in ("_l_find_by_id", "_actor_at_handle", "_resolve_link", "_l_link", "_l_link_id",
                     "_l_obj_link", "_l_prop"):
            setattr(stub, name, types.MethodType(getattr(ActorLuaBridge, name), stub))
        return stub

    def _actor(self, iid, links=None, props=None):
        from turtlestudio.play_runtime import ActorRuntimeState

        return ActorRuntimeState(id=iid, x=0, y=0, pw=8, ph=8, origin_x=0, origin_y=0, col_x0=0,
                                 col_y0=0, col_x1=8, col_y1=8, sprite_id="s", frame_count=1,
                                 links=links or {}, props=props or {})

    def test_link_bindings(self) -> None:
        robot = self._actor("robot_1")
        balloon = self._actor("balloon", {"owner": "robot_1", "gone": "nope"}, {"radius": 45, "who": "r1"})
        b = self._bridge([robot, balloon])
        b.current_actor = balloon
        self.assertEqual(b._l_link("owner"), 1)
        self.assertIsNone(b._l_link("gone"))
        self.assertIsNone(b._l_link("missing"))
        self.assertEqual(b._l_link_id("gone"), "nope")
        self.assertEqual(b._l_obj_link(2, "owner"), 1)
        self.assertIsNone(b._l_obj_link(1, "owner"))
        # prop(): el tipo del default decide la lectura, como en turtle_actor_lua.cpp.
        self.assertEqual(b._l_prop("radius", 10), 45.0)
        self.assertEqual(b._l_prop("radius", "x"), "45")
        self.assertEqual(b._l_prop("absent", 7), 7)
        self.assertEqual(b._l_prop("who", None), "r1")
        b.current_actor = robot
        self.assertIsNone(b._l_link("owner"))

    @unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
    def test_build_actor_states_carries_links(self) -> None:
        from turtlestudio.play_runtime import build_actor_states

        placements = [
            {"object": "robot", "id": "robot_1", "x": 10, "y": 10},
            {"object": "dialogue_ballown", "id": "b1", "x": 10, "y": 30,
             "props": {"radius": 45}, "links": {"owner": "robot_1"}},
        ]
        actors = {a.id: a for a in build_actor_states(_DEMO, placements)}
        self.assertEqual(actors["b1"].links, {"owner": "robot_1"})
        self.assertEqual(actors["b1"].props, {"radius": 45})
        self.assertEqual(actors["robot_1"].links, {})


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


_app = None


def _ensure_qapp():
    global _app
    if _app is not None:
        return _app
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    return _app


@unittest.skipUnless(_has_pyqt6() and (_DEMO / "turtlestudio.json").is_file(), "requires PyQt6 + demo_platformer")
class SceneEditorLinksSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_qapp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _objs(self, w):
        return w._current_row().get("objects")

    def _select(self, w, iid) -> int:
        idx = next(i for i, o in enumerate(self._objs(w)) if o.get("id") == iid)
        w.list_objects.setCurrentRow(idx)
        return idx

    def test_edit_rename_problems_save(self) -> None:
        from turtlestudio.scene_editor import SceneEditorWidget

        w = SceneEditorWidget(Path("."))
        w.set_project_root(self.root)
        w.open_scene("Lvl_1")
        self._select(w, "dialogue_balloon_r1")
        lw = w.links_widget
        lw._add_row()
        _wdg, name_ed, target_cb = lw._rows[0]
        self.assertEqual(name_ed.text(), "owner")
        target_cb.setCurrentText("robot_1")
        bal = next(o for o in self._objs(w) if o.get("id") == "dialogue_balloon_r1")
        self.assertEqual(bal.get("links"), {"owner": "robot_1"})
        self.assertTrue(w.lbl_link_problems.isHidden())
        w._refresh_canvas()  # dibuja la linea punteada sin romper

        # Renombrar el robot arrastra el enlace.
        self._select(w, "robot_1")
        w.edit_object_id.setText("robot_one")
        w._on_object_id_edited()
        self.assertEqual(bal["links"], {"owner": "robot_one"})

        # Borrar el robot deja el enlace roto, avisado.
        self._select(w, "robot_one")
        w._action_remove_object()
        self.assertEqual(bal["links"], {"owner": "robot_one"})
        self.assertFalse(w.lbl_link_problems.isHidden())
        self.assertIn("owner", w.lbl_link_problems.text())

        # Guardar conserva el enlace roto en el manifest y en el espejo de escena.
        w._action_save()
        manifest = json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))
        lvl = next(s for s in manifest["scenes"] if s["id"] == "Lvl_1")
        saved = next(o for o in lvl["objects"] if o["id"] == "dialogue_balloon_r1")
        self.assertEqual(saved["links"], {"owner": "robot_one"})
        mirror = json.loads((self.root / "scenes" / "Lvl_1.json").read_text(encoding="utf-8"))
        self.assertEqual(next(o for o in mirror["objects"] if o["id"] == "dialogue_balloon_r1")["links"],
                         {"owner": "robot_one"})

    def test_export_warns_on_broken_link(self) -> None:
        from turtlestudio.build import collect_studio_bundle_files

        manifest = json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))
        lvl = next(s for s in manifest["scenes"] if s["id"] == "Lvl_1")
        bal = next(o for o in lvl["objects"] if o["id"] == "dialogue_balloon_r1")
        bal["links"] = {"owner": "ghost"}
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            collect_studio_bundle_files(
                self.root,
                scenes=manifest["scenes"],
                active_scene="Lvl_1",
                transparent_index=int(manifest.get("transparent_index", 31)),
                entry_relpath=str(manifest.get("entry", "scripts/global.lua")),
            )
        self.assertTrue(any("dialogue_balloon_r1.owner" in str(w.message) for w in caught))


if __name__ == "__main__":
    unittest.main()
