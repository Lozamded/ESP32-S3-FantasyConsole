#!/usr/bin/env bash
# Compila turtleplayer.exe (Windows x86_64) desde Linux: MinGW-w64 en un contenedor Debian 12,
# SDL2 estatica (TURTLE_PORTABLE) y runtime de MinGW estatico -> un solo .exe, sin DLLs.
# Salida: firmware/TurtlePlayerPC/build-windows/turtleplayer.exe (la usa el export "Windows"
# de TurtleStudio).
#
# Requiere podman o docker y red (la primera vez: imagen base + fuente de SDL2).
#   ./build_windows.sh            # compila
#   ./build_windows.sh --clean    # borra build-windows/ antes
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLAYER_DIR="$(dirname "$HERE")"          # firmware/TurtlePlayerPC
FIRMWARE_DIR="$(dirname "$PLAYER_DIR")"  # firmware/
BUILD_DIR="$PLAYER_DIR/build-windows"
IMAGE="turtleplayer-build:mingw-debian12"

if command -v podman >/dev/null 2>&1; then
  ENGINE=podman
  USER_ARGS=()
elif command -v docker >/dev/null 2>&1; then
  ENGINE=docker
  USER_ARGS=(--user "$(id -u):$(id -g)")
else
  echo "Error: hace falta podman o docker." >&2
  exit 1
fi

if [[ "${1:-}" == "--clean" ]]; then
  rm -rf "$BUILD_DIR"
fi

echo "== imagen de compilacion ($ENGINE, $IMAGE) =="
"$ENGINE" build -t "$IMAGE" -f "$HERE/Containerfile.windows" "$HERE"

echo "== compilando turtleplayer.exe =="
"$ENGINE" run --rm "${USER_ARGS[@]}" -v "$FIRMWARE_DIR:/fw:Z" -w /fw/TurtlePlayerPC "$IMAGE" \
  bash -c 'cmake -S . -B build-windows -DTURTLE_PORTABLE=ON -DCMAKE_BUILD_TYPE=Release \
             -DCMAKE_TOOLCHAIN_FILE=portable/mingw-w64-x86_64.cmake \
           && cmake --build build-windows --parallel \
           && x86_64-w64-mingw32-strip build-windows/turtleplayer.exe \
           && echo "DLLs que importa (deben ser solo de Windows):" \
           && x86_64-w64-mingw32-objdump -p build-windows/turtleplayer.exe | grep "DLL Name" | sort'

echo "OK: $BUILD_DIR/turtleplayer.exe"
