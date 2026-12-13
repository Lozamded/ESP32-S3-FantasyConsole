#pragma once

// En PC no hay PSRAM ni DRAM interna separadas: todo va a malloc. Los consultores de memoria
// libre devuelven 8 MiB (la PSRAM del ESP32-S3 N16R8) para que el firmware elija el mismo
// camino de asignacion que en la placa.

#include <cstddef>
#include <cstdint>
#include <cstdlib>

constexpr uint32_t MALLOC_CAP_8BIT = 1u << 2;
constexpr uint32_t MALLOC_CAP_SPIRAM = 1u << 10;
constexpr uint32_t MALLOC_CAP_INTERNAL = 1u << 11;

constexpr size_t kHostReportedFreeBytes = 8u * 1024u * 1024u;

inline void* heap_caps_malloc(size_t size, uint32_t) { return malloc(size); }
inline void* heap_caps_realloc(void* ptr, size_t size, uint32_t) { return realloc(ptr, size); }
inline void heap_caps_free(void* ptr) { free(ptr); }
inline size_t heap_caps_get_free_size(uint32_t) { return kHostReportedFreeBytes; }
inline size_t heap_caps_get_largest_free_block(uint32_t) { return kHostReportedFreeBytes; }
