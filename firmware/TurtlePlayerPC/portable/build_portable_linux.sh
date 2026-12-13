#!/usr/bin/env bash
# Compila turtleplayer portable (TURTLE_PORTABLE=ON) dentro de un contenedor Ubuntu 20.04, para
# que el binario corra en distros con glibc >= 2.31 y no solo en la de quien exporta. Salida:
# firmware/TurtlePlayerPC/build-portable/turtleplayer (la usa el export AppImage de TurtleStudio).
#
# Requiere podman o docker y red (la primera vez: imagen base + fuente de SDL2).
#   ./build_portable_linux.sh            # compila
#   ./build_portable_linux.sh --clean    # borra build-portable/ antes
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLAYER_DIR="$(dirname "$HERE")"          # firmware/TurtlePlayerPC
FIRMWARE_DIR="$(dirname "$PLAYER_DIR")"  # firmware/ (TurtleReader + libraries + TurtlePlayerPC)
BUILD_DIR="$PLAYER_DIR/build-portable"
IMAGE="turtleplayer-build:ubuntu20.04"

if command -v podman >/dev/null 2>&1; then
  ENGINE=podman
  USER_ARGS=()            # rootless: los archivos quedan a nombre del usuario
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
"$ENGINE" build -t "$IMAGE" -f "$HERE/Containerfile" "$HERE"

echo "== compilando turtleplayer portable =="
"$ENGINE" run --rm "${USER_ARGS[@]}" -v "$FIRMWARE_DIR:/fw:Z" -w /fw/TurtlePlayerPC "$IMAGE" \
  bash -c 'cmake -S . -B build-portable -DTURTLE_PORTABLE=ON -DCMAKE_BUILD_TYPE=Release \
           && cmake --build build-portable --parallel \
           && strip build-portable/turtleplayer \
           && echo "glibc requerida: $(objdump -T build-portable/turtleplayer | grep -o "GLIBC_[0-9.]*" | sort -uV | tail -1)" \
           && echo "dependencias:" && (ldd build-portable/turtleplayer || true)'

echo "OK: $BUILD_DIR/turtleplayer"
