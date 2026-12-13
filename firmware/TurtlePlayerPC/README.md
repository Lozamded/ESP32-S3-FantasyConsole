# TurtlePlayerPC

Player de escritorio: corre **el mismo firmware** de `firmware/TurtleReader/` (escena, actores, colision, Lua 5.4.6 de 32 bits, capas GUI) en el PC, sin reescribir nada en Python. La carpeta del paquete exportado por TurtleStudio hace de microSD, y SDL2 hace de pantalla y botones.

Base para el **export a PC** y el futuro **modo Play** de TurtleStudio.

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
```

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

## Limites

- Sin audio (el firmware todavia no lo tiene).
- El PC es mucho mas rapido que el ESP32-S3: el ritmo de juego es el mismo (`target_fps` del proyecto), pero un juego que en la placa pierde fotogramas aqui no los pierde.
- La memoria no se limita: los consultores de memoria libre reportan 8 MiB fijos.
