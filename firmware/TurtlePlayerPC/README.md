# TurtlePlayerPC

Player de escritorio: corre **el mismo firmware** de `firmware/TurtleReader/` (escena, actores, colision, Lua 5.4.6 de 32 bits, capas GUI) en el PC, sin reescribir nada en Python. La carpeta del paquete exportado por TurtleStudio hace de microSD, y SDL2 hace de pantalla y botones.

Lo usan la pestana **Jugar** de TurtleStudio y el **export a PC** (Exportar → Destino: PC).

## Como funciona

- `shim/`: implementaciones reales de PC de lo que el firmware usa de Arduino/ESP-IDF (`Serial` → stdout, `millis`/`delay`, `digitalRead`, `SD`/`File` sobre una carpeta, `heap_caps_*` → `malloc`). No es el `host_tests/arduino_shim` (ese solo chequea tipos).
- `src/sketch.cpp`: incluye `TurtleReader.ino` tal cual (`setup()`/`loop()`).
- `src/main.cpp`: ventana SDL2, teclado/mando → pines de boton (`TURTLE_BTN_PIN_*`), y convierte el framebuffer indexado 164×124 con la paleta RGB565 activa, igual que el envio al panel.
- Se compila con `TURTLE_USE_DISPLAY=0` (sin LovyanGFX) y `TURTLE_PERF=0`. Lua usa `ARDUINO` para activar `LUA_32BITS`, igual que en la placa.

El unico cambio en el firmware es `turtle_gpu_palette_data()` (lectura de la paleta).

## Compilar

Requiere CMake ≥ 3.16, un compilador C++17 y SDL2 (paquete de desarrollo).

```bash
cd firmware/TurtlePlayerPC
cmake -S . -B build
cmake --build build -j
```

## Usar

```bash
./build/turtleplayer ruta/al/paquete    # carpeta con main.turtlecart + studio/ + sprites/ ...
./build/turtleplayer ruta/al/paquete --title "Mi juego"
```

Sin carpeta, abre `game/` junto al ejecutable: es la forma del **export a PC** de TurtleStudio (el binario renombrado + `game/`), que se juega con doble clic. El titulo de la ventana sale de `--title`, si no de la primera linea de `<paquete>/title.txt`, si no "TurtlePlayer".

| Tecla | Boton |
|-------|-------|
| Flechas | D-pad |
| Z / X / C / V | A / B / C / D |
| Enter | START |
| Retroceso | BACK |
| A / S | L / R |
| F11 | pantalla completa |
| Esc | salir |

Tambien funciona con mando (SDL GameController): D-pad/stick, A/B/X/Y, Start/Back, gatillos superiores.

`print()` de Lua y el log del firmware salen por stdout.

### Pruebas automaticas (sin pantalla)

```bash
SDL_VIDEODRIVER=dummy ./build/turtleplayer paquete \
  --hold START:2000:2200 --hold RIGHT:3500:6000 \
  --exit-after 6500 --screenshot final.bmp
```

- `--exit-after MS`: sale sola (el tiempo cuenta desde el arranque; `setup()` ya espera 1 s).
- `--screenshot F.bmp`: guarda el ultimo fotograma al salir.
- `--hold BTN:DESDE:HASTA`: pulsa `LEFT RIGHT UP DOWN A B C D START BACK L R` entre esos ms. Repetible.

## Binario portable y AppImage (Linux)

El binario normal depende de la SDL2 y la glibc de quien compila. Para distribuir juegos hay un
build **portable** (`-DTURTLE_PORTABLE=ON`): SDL2 2.32.10 compilada estatica desde la fuente
oficial (fijada por SHA-256 en `CMakeLists.txt`) y libstdc++/libgcc estaticas. Solo depende de
libc/libm; SDL sigue cargando X11/Wayland/PulseAudio/ALSA del sistema al correr.

```bash
portable/build_portable_linux.sh      # compila en un contenedor Ubuntu 20.04 (podman o docker)
                                      # -> build-portable/turtleplayer, requiere glibc >= 2.29
portable/fetch_appimage_tools.sh      # baja el runtime de AppImage (version fija + SHA-256)
                                      # -> portable/tools/runtime-x86_64
```

Con ambos, TurtleStudio exporta **Linux AppImage** (Exportar → Destino, o
`turtlestudio project export <proyecto> --target appimage`): un solo archivo
`<juego>-x86_64.AppImage` = runtime + squashfs (con el `mksquashfs` del sistema, sin
appimagetool) de un AppDir con `AppRun`, `.desktop`, icono (`icon.png` del proyecto o uno por
defecto), `usr/bin/turtleplayer` y el paquete del juego en `usr/share/turtlegame/`. El export a
PC en carpeta tambien usa el binario portable si esta compilado.

## Juego embebido en el ejecutable

Sin carpeta por argumento, el player busca primero un juego pegado al final de su propio
ejecutable y, si no hay, usa `game/` junto a el. TurtleStudio lo genera con la casilla
**Meter el juego dentro del ejecutable** (o `--embed`) en los destinos PC y Windows: un solo
archivo para compartir. Formato `TURTLPAK` v1 en `shim/host_platform.h`; el juego se carga
entero en memoria y `SD.open` lo sirve desde ahi (`shim/SD.h`), el firmware no cambia. Un
player compilado antes de esto no lo sabe leer: el export lo detecta por la marca
`TURTLPAK-SUPPORT:1` y pide recompilar.

## Windows (compilado desde Linux)

```bash
portable/build_windows.sh      # MinGW-w64 en un contenedor Debian 12 (podman o docker)
                               # -> build-windows/turtleplayer.exe
```

SDL2 estatica (`TURTLE_PORTABLE`) + runtime de MinGW estatico (`-static`): un solo `.exe` que
solo importa DLLs del sistema (KERNEL32, USER32, WINMM, ...), sin `SDL2.dll`. Subsistema GUI
(sin ventana de consola al hacer doble clic; la salida igual llega por pipe a la pestana Jugar).
Toolchain: `portable/mingw-w64-x86_64.cmake`. Probado con wine (`SDL_VIDEODRIVER=dummy`).

TurtleStudio lo usa en **Exportar → Destino: Windows** (o `--target windows`): carpeta
`<juego>/` (el `.exe` renombrado + `game/` + README) y `<juego>-windows.zip` para compartir.
Un build nativo en Windows (MSVC, SDL2 dinamica) tambien sirve: sus DLL viajan con el `.exe`.

## Limites

- Sin audio (el firmware todavia no lo tiene).
- El PC es mucho mas rapido que el ESP32-S3: el ritmo de juego es el mismo (`target_fps` del proyecto), pero un juego que en la placa pierde fotogramas aqui no los pierde.
- La memoria no se limita: los consultores de memoria libre reportan 8 MiB fijos.
