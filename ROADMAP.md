# Roadmap: consola 2D (sprites + parallax) y cartuchos v1

Estado: **borrador para discusion** (2026-11-27). Nada de esto esta implementado todavia.

## Alcance

FantasyConsole es una consola **2D**: sprites, tiles, capas de fondo con parallax, capa GUI y
logica en Lua. El 3D **no** es parte de este repo: una consola basada en Jet/JetStudio sera un
proyecto separado, con otro nombre y otro repo.

De la revision de JetStudio (`References not mine/JetStudio`, MIT) se toman solo **ideas de
empaquetado**, que aplican igual a un juego 2D: paquete binario autocontenido y validado, scripts
precompilados con huella del build, mapa de input al principio de la cabecera, y "el paquete queda
mapeado en flash, solo la escena activa se decodifica en RAM".

Reglas que no cambian (ver `spec/scene-v2.md`): 32 colores con el indice 31 transparente,
un cartucho = dos placas (S3/P4), un cartucho **nunca requiere** un `GFX_TIER` para cargar.
Resolucion real del S3: framebuffer **164×124** (`turtle_gpu.cpp`, `SCENE_PIXEL_W/H` en
TurtleStudio). 264×198 es el viewport del P4; `spec/scene-v2.md` todavia lo nombra como si fuera
de todas las placas y hay que corregirlo.

## Fases

Cada fase termina con un **criterio de salida** medible. No se cierra una fase sin cumplirlo.

### Fase 0: Medir la linea base (S3N16R8 + ILI9488)

Objetivo: tener numeros reales antes de tocar el render.

- Contador de tiempo por frame en serial: `_update` de actores, composicion, envio SPI.
- Escenarios: (a) escena estatica con N actores, (b) capas 1-4 + `parallax_bands` activas (donde
  los tiles se redibujan en vivo cada frame), (c) pantalla completa (todo el panel sucio).
- Medir el costo de un frame completo por SPI. El ILI9488 en SPI recibe RGB666 (3 bytes/px), asi
  que probablemente sea el cuello de botella cuando el fondo scrollea.

**Herramienta:** `firmware/TurtleReader/turtle_perf.h` (`TURTLE_PERF 1`). Instrucciones y tabla en
`docs/perf-baseline.md`.

**Salida:** tabla de ms/frame por escenario, completada en `docs/perf-baseline.md`. Esa tabla decide la Fase 1.

### Fase 1: Endurecer el nucleo 2D (sprites + parallax)

Objetivo: parallax de varias capas al FPS objetivo sin perder nitidez (frames completos, progresivos,
a resolucion completa).

- Si la Fase 0 muestra que el redibujo de tiles en vivo es caro: componer por scanline o por bandas
  (cada fila resuelve capa 1 → capas 2-4 → tiles → sprites), en vez de pintar capa por capa en el
  framebuffer completo.
- Revisar la estrategia de dirty-rects cuando el fondo scrollea: si todo esta sucio, enviar el
  frame completo por DMA es mejor que muchos rects.
- **Hecho y medido:** envio al panel en segundo plano (`TURTLE_ASYNC_FLIP`, tarea en el otro
  core + doble buffer): el frame cuesta max(CPU, SPI) en vez de CPU + SPI. `Lvl_1` paso de 15.2 a
  21.3 fps, el techo del panel a 40 MHz (`docs/perf-baseline.md`).
- Definir y documentar los limites: sprites por escena, sprites por linea (si aplica), capas
  activas.
- Avisos de rendimiento en TurtleStudio basados en los numeros reales (extiende "Avisos de
  rendimiento por tier" de `spec/scene-v2.md`).

**Salida:** `demo_platformer` con 4 capas de parallax activas al FPS objetivo, medido con el mismo
contador de la Fase 0.

### Fase 2: `TURTLECART:1`, el cartucho binario (paralela a la Fase 1)

Objetivo: un juego = un archivo, validado, sin las fragilidades de la carpeta `build/`. Ya estaba
previsto en "Evolucion sugerida" de `spec/turtlecart-v0.md`.

- Spec nueva `spec/turtlecart-v1.md`: magic + version, nombre, mapa de input al principio,
  **tabla de archivos** (ruta, offset, tamano, tipo), CRC32 por archivo y global.
- Los assets binarios actuales (`.tbg`, `.tsp`, `.tts`, `.tfn`, `objects`, scripts, bundle) van
  como entradas de la tabla, sin cambiar su formato interno (`spec/asset-bin-v0.md`).
- **Lua precompilado opcional:** TurtleStudio corre `luac` y guarda el bytecode junto con una
  huella (`LUA_VERSION_NUM`, `sizeof(lua_Integer)`, `sizeof(lua_Number)`, endianness, version del
  firmware). Si la huella no coincide, el firmware carga el fuente (si viene incluido) o rechaza
  el cartucho con un mensaje claro, nunca un crash.
- El firmware lee **v0 y v1**. TurtleStudio exporta v1 por defecto y v0 como opcion.
- Validar todo al cargar (longitudes, offsets dentro del archivo, CRC).

**Salida:** `demo_platformer` exportado como un unico `.turtlecart` v1 que bootea igual que la
carpeta v0. Un cartucho corrupto o truncado se rechaza con un error en pantalla.

### Fase 3: Seleccion de cartuchos y "slot"

Objetivo: varios juegos en la SD, elegibles al encender, sin reflashear.

- Menu de arranque: lista `/carts/*.turtlecart` (titulo leido de la cabecera v1).
- **Slot de cartucho:** particion de datos de varios MB en un `partitions.csv` propio del sketch.
  El menu copia el cartucho elegido de la SD a la particion y lo mapea con `esp_partition_mmap()`.
  Los assets se leen directo de flash mapeada (sin copiarlos a RAM). Si el cartucho ya esta en el
  slot (mismo CRC), no se copia de nuevo.
- Alternativa mas simple si el slot da problemas con Arduino IDE: cargar el cartucho entero en
  PSRAM.
- Partidas guardadas por cartucho (por CRC/nombre), basadas en `spec/lua/state-v0.md`.

**Salida:** dos juegos distintos en la SD, elegibles desde el menu. Volver al menu sin reflashear.

### Linea paralela: ESP32-P4 (`GFX_TIER 1`)

Sigue su propio plan (`spec/scene-v2.md`, `spec/rca-composite-driver-v0.md`), sin depender de este
roadmap. Puntos de contacto:

- El cartucho v1 de la Fase 2 debe cargar igual en el P4 (mismo lector, mismo slot o PSRAM).
- Los limites de la Fase 1 se documentan **por tier**: el P4 puede dar mas margen, nunca otras
  reglas de juego.

## Orden y dependencias

```
Fase 0 ──► Fase 1
   │
   └────► Fase 2 ──► Fase 3

Linea P4: independiente, consume el formato de la Fase 2.
```

## Decisiones abiertas

1. **Cartucho de un archivo vs carpeta:** v1 propone un archivo. ¿Se mantiene la carpeta v0 como
   modo de desarrollo (iterar sin reempaquetar)?
2. **Bytecode Lua:** ¿obligatorio, opcional o nunca? (Ahorra RAM y tiempo de carga, pero ata el
   cartucho a la build de Lua.)
3. **FPS objetivo** para la Fase 1 (¿60 fijo o "60 en escenas simples, 30 garantizado"?).
