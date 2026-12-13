"""Export a PC: el paquete SD de siempre + el player (turtleplayer, el firmware de la consola
compilado para escritorio) en una carpeta lista para comprimir y compartir. Sin Qt.

    <salida>/
      <juego>[.exe]   turtleplayer renombrado; sin argumentos abre game/ (doble clic)
      game/           paquete SD identico al de la consola (+ title.txt: titulo de ventana)
      README.txt      controles y requisitos
      *.dll           (Windows) las que acompanan al player compilado

Con `embed=True` no hay game/: el paquete va pegado al final del ejecutable (un solo archivo;
formato en firmware/TurtlePlayerPC/shim/host_platform.h, ver append_embedded_game).

Exporta para el sistema donde corre TurtleStudio (export_pc_package) o para Windows desde
cualquier sistema (export_windows_package, con el .exe de portable/build_windows.sh): el binario
es siempre uno compilado aca, no se compila nada al exportar.
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import sys
import tempfile
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from turtlestudio import player
from turtlestudio.build import (
    format_cart_package_log,
    ProjectExportError,
    ProjectExportResult,
    clean_export_package_dir,
    export_project_package,
)

DEFAULT_PC_EXPORT_DIR_NAME = "build_pc"
DEFAULT_WINDOWS_EXPORT_DIR_NAME = "build_windows"
PC_GAME_DIR_NAME = "game"
PC_TITLE_FILE_NAME = "title.txt"
PC_README_NAME = "README.txt"
EMBED_MAGIC = b"TURTLPAK"
EMBED_VERSION = 1
# Marca que un player capaz de leer juegos embebidos lleva en su binario (host_platform.cpp).
EMBED_SUPPORT_MARKER = b"TURTLPAK-SUPPORT:1"
_FALLBACK_EXE_STEM = "game"


@dataclass(frozen=True)
class PcExportResult:
    output_dir: Path
    executable: Path
    portable: bool
    game: ProjectExportResult
    extra_files: tuple[Path, ...]
    target_os: str = "linux"
    archive: Path | None = None  # .zip para compartir (export Windows)
    # Juego pegado al ejecutable: el paquete se armo en una carpeta temporal que ya no existe
    # (no usar game.package para leer archivos); su log se tomo antes en game_log.
    embedded: bool = False
    game_log: tuple[str, ...] = ()
    package_summary: str = ""  # format_cart_package_log del paquete (sirve aunque ya no exista)

    def log_lines(self) -> list[str]:
        lines = list(self.game_log)
        where = "juego embebido en el ejecutable" if self.embedded else f"abre {PC_GAME_DIR_NAME}/ al hacer doble clic"
        lines += [
            "",
            "Export a PC OK:",
            f"  Carpeta: {self.output_dir}",
            f"  Ejecutable: {self.executable.name} ({where})" + (" -- portable" if self.portable else ""),
        ]
        lines += [f"  + {p.name}" for p in self.extra_files]
        if self.archive is not None:
            lines.append(f"  Zip para compartir: {self.archive}")
        return lines


def host_os() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def platform_label(target_os: str | None = None) -> str:
    return {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[target_os or host_os()]


def pc_executable_stem(manifest: dict[str, Any]) -> str:
    """Nombre del ejecutable: short_name o name del proyecto, solo [A-Za-z0-9_-]."""
    for key in ("short_name", "name"):
        raw = str(manifest.get(key, "") or "").strip()
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_-")
        if stem:
            return stem[:64]
    return _FALLBACK_EXE_STEM


def _read_manifest(root: Path) -> dict[str, Any]:
    from turtlestudio.project import manifest_path

    try:
        data = json.loads(manifest_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def append_embedded_game(executable: Path, package_dir: Path) -> int:
    """Pega todos los archivos de `package_dir` al final de `executable` (formato TURTLPAK v1,
    ver firmware/TurtlePlayerPC/shim/host_platform.h). El player los lee de ahi si no recibe
    carpeta. Devuelve la cantidad de archivos."""
    files = sorted(f for f in package_dir.rglob("*") if f.is_file())
    with executable.open("r+b") as out:
        out.seek(0, 2)
        data_start = out.tell()
        index = bytearray()
        for f in files:
            offset = out.tell() - data_start
            data = f.read_bytes()
            out.write(data)
            rel = f.relative_to(package_dir).as_posix().encode("utf-8")
            index += struct.pack("<I", len(rel)) + rel + struct.pack("<QQ", offset, len(data))
        index_start = out.tell()
        out.write(index)
        out.write(struct.pack("<QQII", data_start, index_start, len(files), EMBED_VERSION) + EMBED_MAGIC)
    return len(files)


def _readme_text(title: str, exe_name: str, *, target_os: str, portable: bool, embedded: bool = False) -> str:
    if target_os == "windows":
        deps = (
            "No hace falta instalar nada (Windows de 64 bits)."
            if portable
            else "Las DLL que acompanan al ejecutable (SDL2.dll) deben quedar en esta carpeta."
        )
    elif target_os == "macos":
        deps = "Requiere SDL2 instalado (p. ej. `brew install sdl2`)."
    else:
        deps = (
            "No hace falta instalar nada (Linux x86_64 con glibc >= 2.29)."
            if portable
            else "Requiere SDL2 instalado (paquete libsdl2 / sdl2 de tu distribucion)."
        )
    return "\n".join(
        [
            title,
            "=" * max(len(title), 1),
            "",
            f"Para jugar: abre {exe_name}.",
            (
                "El juego va dentro del ejecutable (el mismo paquete que la microSD de la consola)."
                if embedded
                else f"El juego esta en {PC_GAME_DIR_NAME}/ (el mismo paquete que la microSD de la consola)."
            ),
            "",
            "Controles (teclado):",
            "  Flechas          D-pad",
            "  Z / X / C / V    A / B / C / D",
            "  Enter            START",
            "  Retroceso        BACK",
            "  A / S            L / R",
            "  F11              pantalla completa",
            "  Esc              salir",
            "Tambien funciona con mando.",
            "",
            deps,
            "",
            "Hecho con TurtleStudio (FantasyConsole).",
            "",
        ]
    )


def export_pc_package(
    project_root: Path | str,
    output: Path | str | None = None,
    *,
    initial_scene: str | None = None,
    global_vars: Sequence[dict[str, Any]] | None = None,
    clean: bool = True,
    player_path: Path | None = None,
    target_os: str | None = None,
    embed: bool = False,
) -> PcExportResult:
    """
    Proyecto -> carpeta jugable en PC. `output` por defecto `<proyecto>/build_pc`; el resto de
    parametros como export_project_package. `target_os` (por defecto el de este sistema):
    "windows" usa player.find_windows_player(); en Linux, el player portable si esta compilado
    (no pide SDL2 y corre en distros viejas), si no player.find_player(). `embed`: el juego
    va pegado al ejecutable en vez de en game/ (un solo archivo para compartir).

    Lanza ProjectExportError (falta el player o el proyecto no se puede exportar),
    ValueError/OSError si falla la escritura.
    """
    root = Path(project_root).expanduser().resolve()
    target_os = target_os or host_os()
    portable = False
    exe_src = player_path
    if target_os == "windows":
        if exe_src is None:
            exe_src = player.find_windows_player()
        if exe_src is None or not Path(exe_src).is_file():
            script = player.windows_build_script()
            raise ProjectExportError(
                "build.windows_player_missing",
                f"Falta turtleplayer.exe: compilalo con {script or 'portable/build_windows.sh'}.",
                script=script or "firmware/TurtlePlayerPC/portable/build_windows.sh",
            )
    elif exe_src is None and target_os == "linux":
        exe_src = player.find_portable_player()
        portable = exe_src is not None
    if exe_src is None and target_os == host_os():
        exe_src = player.find_player()
    if exe_src is None or not Path(exe_src).is_file():
        raise ProjectExportError(
            "build.pc_player_missing",
            "Falta turtleplayer: compilalo desde la pestana Jugar (Compilar player) o con CMake "
            f"en firmware/TurtlePlayerPC, o indica su ruta en {player.PLAYER_ENV_VAR}.",
        )
    exe_src = Path(exe_src)

    out = Path(output).expanduser() if output is not None else root / DEFAULT_PC_EXPORT_DIR_NAME
    if clean:
        out = clean_export_package_dir(out, project_root=root)
    else:
        out.mkdir(parents=True, exist_ok=True)

    if embed and EMBED_SUPPORT_MARKER not in exe_src.read_bytes():
        raise ProjectExportError(
            "build.embed_player_too_old",
            f"{exe_src} no sabe leer juegos embebidos (player viejo): vuelve a compilarlo.",
            player=exe_src,
        )

    manifest = _read_manifest(root)
    title = str(manifest.get("name", "") or "").strip() or pc_executable_stem(manifest)
    exe_name = pc_executable_stem(manifest) + (".exe" if target_os == "windows" else exe_src.suffix)
    exe_dst = out / exe_name
    shutil.copy2(exe_src, exe_dst)
    exe_dst.chmod(exe_dst.stat().st_mode | 0o755)

    with tempfile.TemporaryDirectory(prefix="turtlestudio_embed_") as tmp:
        game = export_project_package(
            root,
            Path(tmp) / PC_GAME_DIR_NAME if embed else out / PC_GAME_DIR_NAME,
            initial_scene=initial_scene,
            global_vars=global_vars,
            clean=clean or embed,
        )
        (game.package.package_dir / PC_TITLE_FILE_NAME).write_text(title + "\n", encoding="utf-8")
        game_log = tuple(game.log_lines())
        package_summary = format_cart_package_log(game.package, initial_scene=game.initial_scene)
        if embed:
            append_embedded_game(exe_dst, game.package.package_dir)

    extra: list[Path] = []
    if target_os == "windows":
        # Build nativo con SDL2 dinamica: sus DLL viajan con el .exe. El de MinGW no tiene.
        for dll in sorted(exe_src.parent.glob("*.dll")):
            dst = out / dll.name
            shutil.copy2(dll, dst)
            extra.append(dst)
        portable = not extra
    readme = out / PC_README_NAME
    text = _readme_text(title, exe_name, target_os=target_os, portable=portable, embedded=embed)
    newline = "\r\n" if target_os == "windows" else "\n"
    readme.write_text(text, encoding="utf-8", newline=newline)
    extra.append(readme)

    return PcExportResult(
        output_dir=out,
        executable=exe_dst,
        portable=portable,
        game=game,
        extra_files=tuple(extra),
        target_os=target_os,
        embedded=embed,
        game_log=game_log,
        package_summary=package_summary,
    )


def export_windows_package(
    project_root: Path | str,
    output: Path | str | None = None,
    *,
    initial_scene: str | None = None,
    global_vars: Sequence[dict[str, Any]] | None = None,
    clean: bool = True,
    player_path: Path | None = None,
    embed: bool = False,
) -> PcExportResult:
    """
    Proyecto -> juego para Windows, desde cualquier sistema (`embed` como en export_pc_package): `<output>/<juego>/` (el .exe +
    game/ + README) y `<output>/<juego>-windows.zip` con esa carpeta, listo para compartir.
    `output` por defecto `<proyecto>/build_windows`; `player_path` por defecto
    player.find_windows_player(). Errores como export_pc_package.
    """
    root = Path(project_root).expanduser().resolve()
    out = Path(output).expanduser() if output is not None else root / DEFAULT_WINDOWS_EXPORT_DIR_NAME
    if clean:
        out = clean_export_package_dir(out, project_root=root)
    else:
        out.mkdir(parents=True, exist_ok=True)
    stem = pc_executable_stem(_read_manifest(root))
    result = export_pc_package(
        root,
        out / stem,
        initial_scene=initial_scene,
        global_vars=global_vars,
        clean=True,
        player_path=player_path,
        target_os="windows",
        embed=embed,
    )
    archive = out / f"{stem}-windows.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in sorted(result.output_dir.rglob("*")):
            if f.is_file():
                zf.write(f, Path(stem) / f.relative_to(result.output_dir))
    return replace(result, archive=archive)
