#!/usr/bin/env bash
# Verifica que el repintado selectivo de capas GUI (turtle_gui_layer_paint_all) deja el mismo
# framebuffer que repintar todas las capas cada frame, y que los frames quietos no envian nada.
# Compila el firmware real (turtle_gpu, turtle_gui_layer, turtle_json) + Lua contra el shim de
# Arduino, sin panel. Ver test_gui_layer_repaint.cpp y README.md.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

LUA_SRC=../libraries/lua54/src

echo "== 1. compilando Lua 5.4 (lib) =="
for c in "$LUA_SRC"/*.c; do
  case "$(basename "$c")" in lua.c|luac.c|onelua.c) continue ;; esac
  gcc -std=gnu99 -O1 -c "$c" -o "$WORK/$(basename "$c" .c).o"
done

echo "== 2. compilando harness C++ (firmware real, sin panel) =="
g++ -std=c++17 -Wall -Wextra -I arduino_shim -I "$LUA_SRC" -DTURTLE_USE_DISPLAY=0 \
  -include Arduino.h \
  test_gui_layer_repaint.cpp ../TurtleReader/turtle_gpu.cpp ../TurtleReader/turtle_gui_layer.cpp \
  ../TurtleReader/turtle_json.cpp "$WORK"/*.o -lm -o "$WORK/test_gui_layer_repaint"

echo "== 3. corriendo modo old (repinta todo) y new (selectivo) =="
"$WORK/test_gui_layer_repaint" old > "$WORK/old.txt"
"$WORK/test_gui_layer_repaint" new > "$WORK/new.txt"
cat "$WORK/new.txt"

echo "== 4. comparando framebuffers frame a frame =="
if ! diff -u <(cut -d' ' -f1,2 "$WORK/old.txt") <(cut -d' ' -f1,2 "$WORK/new.txt"); then
  echo "FALLO: el repintado selectivo deja un framebuffer distinto (ver diff arriba)" >&2
  exit 1
fi

echo "== 5. frames quietos sin envio =="
# Frames donde no cambia nada (ni actor, ni texto, ni capas): deben quedar idle.
for f in F01 F02 F03 F08 F09 F12 F14 F16 F18 F20 F22 F23 F25 F28; do
  if ! grep -q "^$f .* idle$" "$WORK/new.txt"; then
    echo "FALLO: $f deberia ser idle (no enviar nada al panel)" >&2
    exit 1
  fi
done

echo "OK: mismo framebuffer que repintar todo en los 29 frames, y los frames quietos no envian nada"
