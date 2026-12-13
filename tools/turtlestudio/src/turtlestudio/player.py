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


def player_command(player: Path, package_dir: Path, *, scale: int | None = None) -> list[str]:
    """Linea de comandos para correr un paquete exportado (carpeta con main.turtlecart)."""
    cmd = [str(player), str(package_dir)]
    if scale is not None:
        cmd += ["--scale", str(scale)]
    return cmd
