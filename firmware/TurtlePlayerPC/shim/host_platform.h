#pragma once

// Servicios del PC que usan los shims de Arduino/SD (implementados en host_platform.cpp).
// El frontend (main.cpp) configura la raiz "SD", el estado de los pines y el gancho de espera.

#include <cstddef>
#include <cstdint>

/** Carpeta del PC que hace de raiz de la microSD (el paquete exportado, build/). */
void host_set_sd_root(const char* dir);
/** Ruta del PC para una ruta absoluta de la SD ("/main.turtlecart"). */
const char* host_sd_path(const char* sd_path, char* out, unsigned out_len);

/** Estado de un pin de boton: true = pulsado (el firmware lee LOW con INPUT_PULLUP). */
bool host_pin_is_low(int pin);
void host_set_pin_low(int pin, bool low);

uint64_t host_millis(void);
uint64_t host_micros(void);
/** Espera real; durante la espera llama al gancho (el frontend procesa eventos de ventana). */
void host_delay(unsigned long ms);
void host_set_delay_hook(void (*hook)(void));

// -- Juego embebido ("fused"): el export de TurtleStudio puede pegar el paquete al final del
// ejecutable. Formato (little-endian), al final del archivo:
//   [ejecutable][datos de los archivos][indice][pie de 32 bytes]
//   indice: por archivo  u32 largo_ruta, ruta UTF-8 ("studio/project_bundle.json"),
//                        u64 offset (desde el inicio de los datos), u64 tamano
//   pie:    u64 inicio_datos (absoluto), u64 inicio_indice (absoluto), u32 n_archivos,
//           u32 version (1), 8 bytes "TURTLPAK"
// Lo escribe tools/turtlestudio/src/turtlestudio/pc_export.py (append_embedded_game).

/** Busca un juego embebido en el propio ejecutable y lo carga en memoria. true si hay uno. */
bool host_mount_embedded_game(void);
bool host_embedded_game_mounted(void);
/** Ruta de la SD ("/main.turtlecart") -> datos en memoria. data/size pueden ser nullptr. */
bool host_embedded_lookup(const char* sd_path, const uint8_t** data, size_t* size);

