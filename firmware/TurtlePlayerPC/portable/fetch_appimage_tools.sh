#!/usr/bin/env bash
# Descarga (una vez) el runtime de AppImage para el export AppImage de TurtleStudio, en una
# version fija y verificada por SHA-256, a firmware/TurtlePlayerPC/portable/tools/:
#   runtime-x86_64   cabecera ejecutable del AppImage (type2-runtime). TurtleStudio arma el
#                    .AppImage como runtime + imagen squashfs del AppDir (mksquashfs del
#                    sistema); no hace falta appimagetool.
set -euo pipefail

TOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/tools"
mkdir -p "$TOOLS"

fetch() {  # nombre url sha256
  local name="$1" url="$2" sha="$3" dst="$TOOLS/$1"
  if [[ -f "$dst" ]] && echo "$sha  $dst" | sha256sum -c --status; then
    echo "ya esta: $name"
    return
  fi
  echo "descargando $name ..."
  curl -fL --retry 3 -o "$dst.part" "$url"
  if ! echo "$sha  $dst.part" | sha256sum -c --status; then
    rm -f "$dst.part"
    echo "Error: SHA-256 de $name no coincide (descarga corrupta o archivo cambiado)." >&2
    exit 1
  fi
  mv "$dst.part" "$dst"
}

fetch runtime-x86_64 \
  https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
  2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

echo "OK: $TOOLS"
