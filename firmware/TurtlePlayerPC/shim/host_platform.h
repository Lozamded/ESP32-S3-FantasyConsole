#pragma once

// Servicios del PC que usan los shims de Arduino/SD (implementados en host_platform.cpp).
// El frontend (main.cpp) configura la raiz "SD", el estado de los pines y el gancho de espera.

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
