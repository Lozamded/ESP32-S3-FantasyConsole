"""Export AppImage (Linux x86_64): un unico archivo `<juego>-x86_64.AppImage` con el player
portable y el paquete del juego adentro; se juega con doble clic en casi cualquier distro
(glibc >= 2.29, sin instalar SDL2). Sin Qt.

Un AppImage type 2 es el runtime (ELF; lo baja y verifica
firmware/TurtlePlayerPC/portable/fetch_appimage_tools.sh) seguido de una imagen squashfs del
AppDir; aca se arma con el `mksquashfs` del sistema, sin appimagetool:

    AppDir/
      AppRun                     lanza usr/bin/turtleplayer con usr/share/turtlegame
      <juego>.desktop, <juego>.png
      usr/bin/turtleplayer       compilado con TURTLE_PORTABLE (build_portable_linux.sh)
      usr/share/turtlegame/      paquete SD identico al de la consola (+ title.txt)
"""

from __future__ import annotations

import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from turtlestudio import player
from turtlestudio.build import (
    ProjectExportError,
    clean_export_package_dir,
    export_project_package,
)
from turtlestudio.pc_export import PC_TITLE_FILE_NAME, _read_manifest, pc_executable_stem

DEFAULT_APPIMAGE_EXPORT_DIR_NAME = "build_appimage"
PROJECT_ICON_NAME = "icon.png"  # opcional, en la raiz del proyecto
APPDIR_GAME_REL = Path("usr") / "share" / "turtlegame"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_APPRUN = """#!/bin/sh
# Generado por TurtleStudio: corre el juego empaquetado en este AppImage.
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/turtleplayer" "$HERE/usr/share/turtlegame" "$@"
"""

# Icono por defecto (16x16, escalado x8): caparazon de tortuga. Indices de _ICON_COLORS.
_ICON_ROWS = (
    "0000000000000000",
    "0000000000000000",
    "0000011111100000",
    "0000122332210000",
    "0001233223321000",
    "0012332332332100",
    "0123223333223210",
    "0122332222332214",
    "0123223333223214",
    "0012332332332144",
    "0001233223321000",
    "0004111111114000",
    "0004400000044000",
    "0000000000000000",
    "0000000000000000",
    "0000000000000000",
)
_ICON_COLORS = (
    (0, 0, 0, 0),
    (24, 52, 34, 255),
    (54, 128, 72, 255),
    (110, 190, 98, 255),
    (232, 196, 120, 255),
)
_ICON_SCALE = 8


@dataclass(frozen=True)
class AppImageExportResult:
    appimage: Path
    initial_scene: str
    verify_errors: tuple[str, ...]
    lua_export_notes: tuple[str, ...]
    # Log del paquete del juego, tomado antes de borrar el AppDir temporal.
    game_log: tuple[str, ...]
    icon_source: str  # "icon.png del proyecto" o "por defecto"

    def log_lines(self) -> list[str]:
        size_mb = self.appimage.stat().st_size / (1024 * 1024)
        return list(self.game_log) + [
            "",
            "Export AppImage OK:",
            f"  Archivo: {self.appimage} ({size_mb:.1f} MiB)",
            f"  Icono: {self.icon_source}",
            "  Se juega con doble clic (o ./" + self.appimage.name + ") en Linux x86_64, glibc >= 2.29.",
        ]


def appimage_supported_here() -> bool:
    return sys.platform.startswith("linux") and platform.machine().lower() in ("x86_64", "amd64")


def _png_bytes(width: int, height: int, rgba_rows: Sequence[bytes]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + row for row in rgba_rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return _PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def default_icon_png() -> bytes:
    rows = []
    for line in _ICON_ROWS:
        row = b"".join(bytes(_ICON_COLORS[int(ch)]) * _ICON_SCALE for ch in line)
        rows.extend([row] * _ICON_SCALE)
    size = len(_ICON_ROWS) * _ICON_SCALE
    return _png_bytes(size, size, rows)


def _desktop_entry(title: str, stem: str) -> str:
    name = " ".join(title.split()) or stem
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            f"Name={name}",
            "Exec=turtleplayer",
            f"Icon={stem}",
            "Categories=Game;",
            "Terminal=false",
            "",
        ]
    )


def export_appimage(
    project_root: Path | str,
    output: Path | str | None = None,
    *,
    initial_scene: str | None = None,
    global_vars: Sequence[dict[str, Any]] | None = None,
    clean: bool = True,
    player_path: Path | None = None,
    runtime_path: Path | None = None,
) -> AppImageExportResult:
    """
    Proyecto -> `<output>/<juego>-x86_64.AppImage` (por defecto `<proyecto>/build_appimage/`).
    `player_path`/`runtime_path` por defecto: player.find_portable_player()/find_appimage_runtime().

    Lanza ProjectExportError si falta algo (plataforma, player portable, runtime, mksquashfs)
    o el proyecto no se puede exportar; ValueError/OSError si falla la escritura.
    """
    if not appimage_supported_here():
        raise ProjectExportError("build.appimage_linux_only", "El export AppImage solo funciona en Linux x86_64.")
    exe = player_path if player_path is not None else player.find_portable_player()
    if exe is None or not Path(exe).is_file():
        script = player.portable_build_script()
        raise ProjectExportError(
            "build.appimage_player_missing",
            f"Falta el turtleplayer portable: compilalo con {script or 'portable/build_portable_linux.sh'}.",
            script=script or "firmware/TurtlePlayerPC/portable/build_portable_linux.sh",
        )
    runtime = runtime_path if runtime_path is not None else player.find_appimage_runtime()
    if runtime is None or not Path(runtime).is_file():
        script = player.appimage_fetch_script()
        raise ProjectExportError(
            "build.appimage_runtime_missing",
            f"Falta el runtime de AppImage: descargalo con {script or 'portable/fetch_appimage_tools.sh'}.",
            script=script or "firmware/TurtlePlayerPC/portable/fetch_appimage_tools.sh",
        )
    mksquashfs = shutil.which("mksquashfs")
    if mksquashfs is None:
        raise ProjectExportError(
            "build.appimage_mksquashfs_missing",
            "Falta mksquashfs (paquete squashfs-tools de tu distribucion).",
        )

    root = Path(project_root).expanduser().resolve()
    out = Path(output).expanduser() if output is not None else root / DEFAULT_APPIMAGE_EXPORT_DIR_NAME
    if clean:
        out = clean_export_package_dir(out, project_root=root)
    else:
        out.mkdir(parents=True, exist_ok=True)

    manifest = _read_manifest(root)
    stem = pc_executable_stem(manifest)
    title = str(manifest.get("name", "") or "").strip() or stem
    appimage = out / f"{stem}-x86_64.AppImage"

    with tempfile.TemporaryDirectory(prefix="turtlestudio_appimage_") as tmp:
        appdir = Path(tmp) / "AppDir"
        game = export_project_package(
            root, appdir / APPDIR_GAME_REL, initial_scene=initial_scene, global_vars=global_vars, clean=True
        )
        (game.package.package_dir / PC_TITLE_FILE_NAME).write_text(title + "\n", encoding="utf-8")
        game_log = tuple(game.log_lines())

        bin_dir = appdir / "usr" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(exe, bin_dir / "turtleplayer")
        (bin_dir / "turtleplayer").chmod(0o755)
        (appdir / "AppRun").write_text(_APPRUN, encoding="utf-8", newline="\n")
        (appdir / "AppRun").chmod(0o755)
        (appdir / f"{stem}.desktop").write_text(_desktop_entry(title, stem), encoding="utf-8")

        project_icon = root / PROJECT_ICON_NAME
        if project_icon.is_file() and project_icon.read_bytes()[:8] == _PNG_SIGNATURE:
            icon_bytes, icon_source = project_icon.read_bytes(), f"{PROJECT_ICON_NAME} del proyecto"
        else:
            icon_bytes, icon_source = default_icon_png(), "por defecto"
        (appdir / f"{stem}.png").write_bytes(icon_bytes)
        (appdir / ".DirIcon").symlink_to(f"{stem}.png")

        squashfs = Path(tmp) / "payload.squashfs"
        proc = subprocess.run(
            [mksquashfs, str(appdir), str(squashfs), "-root-owned", "-noappend", "-comp", "gzip", "-no-progress"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"mksquashfs fallo ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[-500:]}")

        with appimage.open("wb") as f:
            f.write(Path(runtime).read_bytes())
            f.write(squashfs.read_bytes())
    appimage.chmod(0o755)
    return AppImageExportResult(
        appimage=appimage,
        initial_scene=game.initial_scene,
        verify_errors=game.verify_errors,
        lua_export_notes=game.lua_export_notes,
        game_log=game_log,
        icon_source=icon_source,
    )
