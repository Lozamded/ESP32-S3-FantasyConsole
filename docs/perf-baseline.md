# Linea base de rendimiento (ROADMAP.md, Fase 0)

Hardware: ESP32-S3 N16R8 + ILI9488 por SPI a 40 MHz. Framebuffer 164×124 indexado, reescalado
al panel visible 320×240.

## Como medir

1. En `firmware/TurtleReader/turtle_perf.h` cambiar `#define TURTLE_PERF 0` a `1`.
2. Flashear como siempre (Arduino IDE, PSRAM `OPI PSRAM`) y abrir el monitor serial a 115200.
3. Al arrancar la primera escena sale **una vez** el bench de pantalla completa (escenario c):

   ```
   [perf] bench pantalla completa: panel 320x240 (fb 164x124) x20 -> conv=...us spi=...us total=...us = max ... fps | teorico SPI 40MHz RGB666: ...us
   ```

4. Despues, en cada escena, una cabecera y una linea cada ~2 s:

   ```
   [perf] scene=Lvl_1 actors=12 target=60fps budget=16666us (avg/max en us por frame)
   [perf] fps=57.9 frames=116 work=14210/19850us over=8% | lua_scene=310/420 lua_act=2100/2600 anim=120/200 draw=3400/5100 hud=90/130 gui=15/30 conv=2900/4200 spi=5200/9800 | full=0 dirty=116 rects/f=5.2 px/f=21340
   ```

5. Al terminar, volver a `TURTLE_PERF 0`.

### Que significa cada campo

| Campo | Significado |
|---|---|
| `fps` | Frames reales por segundo (intervalo entre inicios de frame, incluye la espera del loop) |
| `work` | Tiempo de trabajo por frame, promedio/maximo (input + tick + flip, sin la espera) |
| `over` | % de frames cuyo `work` supero el presupuesto (`1 / target_fps`) |
| `lua_scene` / `lua_act` | VM de escena / `_update` de todos los actores |
| `anim` | Animacion de sprites y etiquetas de texto en C++ |
| `draw` | Redibujo de actores (y tiles en vivo si hay capas 2-4) en el framebuffer indexado |
| `hud` / `gui` | `_hud(dt)` de la VM ENTRY / capas GUI |
| `conv` | Paleta → RGB565 + reescalado al panel |
| `spi` | Envio al panel (`pushImage`). Con `TURTLE_ASYNC_FLIP` (default desde el envio en segundo plano) es solo lo que el loop **espera** al envio del frame anterior, que corre en otra tarea. Con `TURTLE_ASYNC_FLIP 0` es el envio completo, como antes |
| `full` / `dirty` / `idle` | Cuantos frames enviaron la pantalla completa / solo rects sucios / nada (no cambio nada) en la ventana |
| `rects/f`, `px/f` | Rects y pixeles de panel enviados por frame |

Sin buffer PSRAM, el envio cae a linea por linea y la conversion se cuenta dentro de `spi`.

## Escenarios

| Id | Escenario | Como armarlo |
|---|---|---|
| a | Escena estatica + N actores | Escena sin `background_layers[1..3]`, probar N = 1, 8, 16 |
| b | Capas de parallax activas | `background_layers` 1-4 + `parallax_bands`, camara siguiendo al jugador en movimiento |
| c | Pantalla completa | Bench automatico al arrancar |

## Hipotesis a confirmar

- **El envio SPI de pantalla completa es el techo.** 320×240 × 3 bytes (RGB666) a 40 MHz ≈ 46 ms
  por frame, o sea unos 21 fps como maximo cuando todo el panel esta sucio (scroll, parallax).
  El bench lo confirma o lo descarta.
- **Flip sin nada sucio = pantalla completa.** `turtle_fb_flush_to_display()` envia el frame
  completo cuando `s_dirty_valid` es falso. Si una escena quieta muestra `full` alto, ese camino
  esta costando un frame completo sin necesidad. **Sin confirmar:** en `intro` siempre hay algo
  sucio (ver abajo), asi que ese camino no se ejercito (`full=0`).
  Desde el arreglo de capas GUI, el loop de escena usa `turtle_gpu_flip_changed()`, que no envia
  nada si no cambio nada; ese camino solo queda para el `flip()` de la VM ENTRY.

## Resultados

Fecha: 2026-11-27 · Commit: `9b280e83` + cambios sin commitear · Cartucho: `demo_platformer`

| Escenario | fps | work avg/max (us) | lua_act | draw | conv | spi | full/dirty | px/f |
|---|---|---|---|---|---|---|---|---|
| c (bench) | 19.7 max | 4381 + 46465 = 50846 | — | — | 4381 | 46465 (teorico 46080) | — | 76800 |
| `intro`: 0 actores, 3 capas GUI cargadas, target 30 | 30.3 | 17720 / 17900 | 4 | 156 | 2621 | 14052 | 0/61 | 24728 |
| `intro` tras arreglo GUI (mismo build) | 30.3 | 17708 / 17778 | 4 | 145 | 2620 | 14055 | 0/61 (idle 0) | 24728 |
| `Lvl_1`: 62 actores, camara scroll, target 30 (estable) | 15.2 | 65327 / 65976 | 3688 | 9289 | 4387 | 46588 | 31/0 | 76800 |
| `intro`, envio en segundo plano (core 4.0.0) | 30.3 | 2906 / 3393 | 4 | 169 | 2121 | 8 (espera) | 0/59 | 24728 |
| `Lvl_1`, envio en segundo plano (core 4.0.0) | 21.3 | 46700 / 47900 | ~5000 | ~10000 | 7775 | ~22000 (espera) | 43/0 | 76800 |
| c (bench), core 4.0.0, conversion nueva | 18.9 max | 6517 + 46508 = 53025 | — | — | 6517 | 46508 | — | 76800 |
| a, N=1 | | | | | | | | |
| a, N=8 | | | | | | | | |
| a, N=16 | | | | | | | | |
| b, quieto | | | | | | | | |
| b, scrolleando | | | | | | | | |

## Conclusiones (para decidir la Fase 1)

Parciales: solo se midio `intro` y el bench. Faltan `Lvl_1` (actores) y las escenas con parallax.

1. **El bus del panel es el techo, no la CPU.** En `intro`, el envio SPI es el 79% del frame y la
   conversion de paleta el 15%. Lua, animacion y dibujo juntos suman ~0.5 ms.
2. **El costo SPI es lineal en pixeles: ~0.6 us/px** (3 bytes RGB666 a 40 MHz; medido 0.57-0.61).
   Con la conversion (~0.06-0.11 us/px) da ~0.7 us/px. Presupuesto de pixeles de panel por frame:
   ~47k a 30 fps (61% de la pantalla), **~24k a 60 fps (31%)**.
3. **Pantalla completa = 19.7 fps maximo**, y la medicion coincide con la teoria (46.5 vs 46.1 ms).
   Ningun cambio en el compositor (scanline, bandas) puede superar eso con este panel y este reloj:
   cualquier scroll de pantalla completa queda en ~20 fps.
4. **Una escena quieta reenvia ~25k px cada frame.** Cuesta ~16.7 ms/frame en una pantalla de
   titulo sin actores, y por si solo impide los 60 fps.
   **Correccion:** primero se atribuyo a las capas GUI (que si se repintaban cada frame y ya no
   lo hacen), pero `gui=` era 5 us: en `intro` no hay capas GUI visibles. La causa real es la
   etiqueta parpadeante `startlabel` (`blink_ms: 200`): `draw_all_actors()` marca sucio el rect
   de toda etiqueta con blink **todos** los frames, aunque solo cambia cada ~6 frames a 30 fps.
5. **`Lvl_1` (el juego real) va a 15 fps y lo limita el panel.** Una escena con camara scroll
   envia la pantalla completa en **todos** los frames (aunque la camara este quieta): 46.6 ms de
   SPI + 4.4 ms de conversion = 51 ms de 65 ms. El resto (Lua 3.7 ms, dibujo 9.3 ms, GUI 0.8 ms,
   HUD 0.3 ms) suma ~14 ms. Aun con CPU infinita el techo es 19.7 fps.
6. **Tirones al cargar sprites.** `lua_act` llega a 66 ms en la primera ventana y a 13-21 ms
   despues: los sprites se cargan de la SD la primera vez que se usan (p. ej.
   `player_attack.tsp`, `shell.tsp`), en medio del frame.
7. La conversion en rects sucios cuesta ~2× por pixel que en pantalla completa (0.106 vs 0.057
   us/px) por el clamp por pixel. Es secundario frente al SPI.
8. **Envio en segundo plano (2026-11-28, core 4.0.0): `Lvl_1` paso de 15.2 a 21.3 fps**, el techo
   del panel (1 / 46.5 ms = 21.5 fps). El loop trabaja ~25 ms y espera ~22 ms al envio anterior:
   ahora manda el SPI, no la CPU. En `intro` el loop paso de 16.2 a 2.9 ms de trabajo por frame
   (los fps no cambian porque ya iba al objetivo de 30).
9. **La conversion se hizo mas lenta** (pantalla completa 4.4 → 7.8 ms): la conversion nueva
   recalcula cada fila del panel, y la anterior reutilizaba las filas repetidas del escalado
   124 → 240. Hoy no cuesta fps (corre mientras el SPI envia), pero si el SPI se acelera pasa a
   ser parte del techo de CPU. Arreglo: copiar la fila anterior ya convertida cuando dos filas
   del panel salen de la misma fila del framebuffer.
10. Siguiente techo: con el SPI mas rapido (60-80 MHz) el frame quedaria limitado por la CPU
    (~25 ms: dibujo ~10, conversion ~8, Lua ~5). Los picos de `lua_act`/`gui`/`draw` (60-185 ms)
    al entrar a `Lvl_1`/`Lvl_2` son cargas de sprites/fuentes desde la SD.
11. **Reloj del panel a 80 MHz (2026-11-28): descartado con este cableado.** El reloj SPI del S3
    es 80 MHz / n (80, 40, 26.7 MHz; 60 MHz cae en 40). A 80 MHz el bench da 23.6 ms por pantalla
    y `Lvl_1` llega a 30 fps (work 25.9 ms, sin espera), pero la imagen tiembla justo donde se
    envian pixeles: datos corruptos. Pasar la pantalla a SPI2 (pines IOMUX 12/11/13, la microSD a
    SPI3) no lo arreglo, asi que el limite es el cableado/panel (el ILI9488 esta especificado muy
    por debajo de 80 MHz). Se vuelve a 40 MHz; el cambio de bus se queda (no molesta a 40 MHz).
