"""Localiza y compila el player de PC (firmware/TurtlePlayerPC, binario `turtleplayer`): el
firmware real de la consola compilado para escritorio, que la pestana Jugar usa para correr el
juego. Sin Qt: la pestana (play_widget.py) solo lanza los comandos que arma este modulo."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# Ruta explicita al binario (p. ej. un turtleplayer instalado fuera del repo).
PLAYER_ENV_VAR = "TURTLESTUDIO_PLAYER"
PLAYER_SOURCE_REL = Path("firmware") / "TurtlePlayerPC"
PLAYER_BUILD_DIR_NAME = "build"


def player_binary_name() -> str:
    return "turtleplayer.exe" if sys.platform == "win32" else "turtleplayer"


def player_source_dir() -> Path | None:
    """firmware/TurtlePlayerPC del repo que contiene este TurtleStudio, o None (instalado aparte)."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / PLAYER_SOURCE_REL
        if (candidate / "CMakeLists.txt").is_file():
            return candidate
    return None


def player_build_dir() -> Path | None:
    src = player_source_dir()
    return src / PLAYER_BUILD_DIR_NAME if src is not None else None


def _build_outputs(build_dir: Path) -> list[Path]:
    name = player_binary_name()
    # Generadores multi-config (Visual Studio) dejan el binario en una subcarpeta por config.
    return [build_dir / name, build_dir / "Release" / name, build_dir / "Debug" / name]


def find_player() -> Path | None:
    """Binario turtleplayer a usar: $TURTLESTUDIO_PLAYER, el compilado en el repo, o el del PATH."""
    env = os.environ.get(PLAYER_ENV_VAR, "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    build_dir = player_build_dir()
    if build_dir is not None:
        for p in _build_outputs(build_dir):
            if p.is_file():
                return p
    found = shutil.which("turtleplayer")
    return Path(found) if found else None


def player_build_commands() -> list[list[str]] | None:
    """Comandos CMake para compilar el player del repo (None si no hay fuentes o falta cmake)."""
    src = player_source_dir()
    cmake = shutil.which("cmake")
    if src is None or cmake is None:
        return None
    build_dir = src / PLAYER_BUILD_DIR_NAME
    return [
        [cmake, "-S", str(src), "-B", str(build_dir), "-DCMAKE_BUILD_TYPE=Release"],
        [cmake, "--build", str(build_dir), "--config", "Release", "--parallel"],
    ]


def player_command(
    player: Path, package_dir: Path, *, scale: int | None = None, title: str | None = None
) -> list[str]:
    """Linea de comandos para correr un paquete exportado (carpeta con main.turtlecart)."""
    cmd = [str(player), str(package_dir)]
    if scale is not None:
        cmd += ["--scale", str(scale)]
    if title:
        cmd += ["--title", title]
    return cmd


# -- export AppImage (Linux) ---------------------------------------------------------------
# Binario portable: compilado con TURTLE_PORTABLE=ON en un contenedor con glibc vieja
# (firmware/TurtlePlayerPC/portable/build_portable_linux.sh). Es el que va dentro del AppImage.
PORTABLE_PLAYER_ENV_VAR = "TURTLESTUDIO_PORTABLE_PLAYER"
PORTABLE_BUILD_DIR_NAME = "build-portable"
APPIMAGE_RUNTIME_ENV_VAR = "TURTLESTUDIO_APPIMAGE_RUNTIME"
APPIMAGE_RUNTIME_NAME = "runtime-x86_64"


def portable_build_script() -> Path | None:
    src = player_source_dir()
    script = src / "portable" / "build_portable_linux.sh" if src is not None else None
    return script if script is not None and script.is_file() else None


def appimage_fetch_script() -> Path | None:
    src = player_source_dir()
    script = src / "portable" / "fetch_appimage_tools.sh" if src is not None else None
    return script if script is not None and script.is_file() else None


def find_portable_player() -> Path | None:
    """turtleplayer portable: $TURTLESTUDIO_PORTABLE_PLAYER o el de build-portable/ del repo."""
    env = os.environ.get(PORTABLE_PLAYER_ENV_VAR, "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    src = player_source_dir()
    if src is None:
        return None
    p = src / PORTABLE_BUILD_DIR_NAME / "turtleplayer"
    return p if p.is_file() else None


def find_appimage_runtime() -> Path | None:
    """Runtime type2 de AppImage: $TURTLESTUDIO_APPIMAGE_RUNTIME o portable/tools/ del repo."""
    env = os.environ.get(APPIMAGE_RUNTIME_ENV_VAR, "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    src = player_source_dir()
    if src is None:
        return None
    p = src / "portable" / "tools" / APPIMAGE_RUNTIME_NAME
    return p if p.is_file() else None


# -- export Windows ------------------------------------------------------------------------
# turtleplayer.exe compilado desde Linux con MinGW (firmware/TurtlePlayerPC/portable/
# build_windows.sh): SDL2 y runtime estaticos, un solo .exe sin DLLs. En un TurtleStudio que
# corre en Windows tambien sirve el turtleplayer.exe nativo (find_player).
WINDOWS_PLAYER_ENV_VAR = "TURTLESTUDIO_WINDOWS_PLAYER"
WINDOWS_BUILD_DIR_NAME = "build-windows"


def windows_build_script() -> Path | None:
    src = player_source_dir()
    script = src / "portable" / "build_windows.sh" if src is not None else None
    return script if script is not None and script.is_file() else None


def find_windows_player() -> Path | None:
    """turtleplayer.exe: $TURTLESTUDIO_WINDOWS_PLAYER, el de build-windows/ o (en Windows) el nativo."""
    env = os.environ.get(WINDOWS_PLAYER_ENV_VAR, "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    src = player_source_dir()
    if src is not None:
        p = src / WINDOWS_BUILD_DIR_NAME / "turtleplayer.exe"
        if p.is_file():
            return p
    if sys.platform == "win32":
        return find_player()
    return None
