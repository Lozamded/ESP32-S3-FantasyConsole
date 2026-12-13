#include "host_platform.h"

#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

#if defined(_WIN32)
#include <windows.h>
#elif defined(__APPLE__)
#include <mach-o/dyld.h>
#else
#include <unistd.h>
#endif

namespace {

std::string g_sd_root = ".";
constexpr int kMaxPins = 64;
bool g_pin_low[kMaxPins] = {};
void (*g_delay_hook)(void) = nullptr;
const auto g_start = std::chrono::steady_clock::now();

}  // namespace

void host_set_sd_root(const char* dir) {
  g_sd_root = dir ? dir : ".";
  while (g_sd_root.size() > 1 && (g_sd_root.back() == '/' || g_sd_root.back() == '\\')) {
    g_sd_root.pop_back();
  }
}

const char* host_sd_path(const char* sd_path, char* out, unsigned out_len) {
  const char* rel = sd_path ? sd_path : "";
  while (*rel == '/') rel++;
  snprintf(out, out_len, "%s/%s", g_sd_root.c_str(), rel);
  return out;
}

bool host_pin_is_low(int pin) { return pin >= 0 && pin < kMaxPins && g_pin_low[pin]; }

void host_set_pin_low(int pin, bool low) {
  if (pin >= 0 && pin < kMaxPins) g_pin_low[pin] = low;
}

uint64_t host_millis(void) {
  return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                   std::chrono::steady_clock::now() - g_start)
                                   .count());
}

uint64_t host_micros(void) {
  return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::microseconds>(
                                   std::chrono::steady_clock::now() - g_start)
                                   .count());
}

void host_delay(unsigned long ms) {
  // Esperas largas (p. ej. el delay(1000) de setup) en tramos cortos, para que la ventana
  // siga respondiendo mientras tanto.
  const uint64_t until = host_millis() + ms;
  do {
    if (g_delay_hook) g_delay_hook();
    const uint64_t now = host_millis();
    if (now >= until) break;
    const uint64_t step = until - now < 10 ? until - now : 10;
    std::this_thread::sleep_for(std::chrono::milliseconds(step));
  } while (host_millis() < until);
}

void host_set_delay_hook(void (*hook)(void)) { g_delay_hook = hook; }

// -- juego embebido -----------------------------------------------------------------------

// Marca de capacidad: el export de TurtleStudio la busca en el binario antes de embeber un
// juego, para no generar un ejecutable con un player viejo que no sabe leerlo.
extern const char kTurtleEmbedSupport[];
const char kTurtleEmbedSupport[] = "TURTLPAK-SUPPORT:1";

namespace {

constexpr char kPakMagic[8] = {'T', 'U', 'R', 'T', 'L', 'P', 'A', 'K'};
constexpr uint32_t kPakVersion = 1;
constexpr size_t kPakFooterSize = 32;

bool g_pak_mounted = false;
std::vector<uint8_t> g_pak;  // [datos][indice] tal cual estan en el ejecutable
std::unordered_map<std::string, std::pair<size_t, size_t>> g_pak_index;  // ruta -> (offset, tamano)

uint32_t read_u32(const uint8_t* p) {
  return static_cast<uint32_t>(p[0]) | static_cast<uint32_t>(p[1]) << 8 |
         static_cast<uint32_t>(p[2]) << 16 | static_cast<uint32_t>(p[3]) << 24;
}

uint64_t read_u64(const uint8_t* p) {
  return static_cast<uint64_t>(read_u32(p)) | static_cast<uint64_t>(read_u32(p + 4)) << 32;
}

/** El propio ejecutable, abierto para lectura (rutas no ASCII incluidas en Windows). */
FILE* open_self(void) {
#if defined(_WIN32)
  wchar_t path[32768];
  const DWORD n = GetModuleFileNameW(nullptr, path, sizeof path / sizeof path[0]);
  if (n == 0 || n >= sizeof path / sizeof path[0]) return nullptr;
  return _wfopen(path, L"rb");
#elif defined(__APPLE__)
  char path[4096];
  uint32_t size = sizeof path;
  if (_NSGetExecutablePath(path, &size) != 0) return nullptr;
  return fopen(path, "rb");
#else
  char path[4096];
  const ssize_t n = readlink("/proc/self/exe", path, sizeof path - 1);
  if (n <= 0) return nullptr;
  path[n] = '\0';
  return fopen(path, "rb");
#endif
}

bool parse_pak(FILE* f) {
  if (fseek(f, 0, SEEK_END) != 0) return false;
  const long file_size = ftell(f);
  if (file_size < static_cast<long>(kPakFooterSize)) return false;
  uint8_t footer[kPakFooterSize];
  if (fseek(f, file_size - static_cast<long>(kPakFooterSize), SEEK_SET) != 0 ||
      fread(footer, 1, kPakFooterSize, f) != kPakFooterSize) {
    return false;
  }
  if (memcmp(footer + 24, kPakMagic, sizeof kPakMagic) != 0) return false;  // sin juego embebido
  const uint64_t data_start = read_u64(footer);
  const uint64_t index_start = read_u64(footer + 8);
  const uint32_t count = read_u32(footer + 16);
  const uint32_t version = read_u32(footer + 20);
  const uint64_t footer_start = static_cast<uint64_t>(file_size) - kPakFooterSize;
  if (version != kPakVersion || data_start > index_start || index_start > footer_start) {
    fprintf(stderr, "juego embebido: pie invalido (version %u)\n", static_cast<unsigned>(version));
    return false;
  }
  g_pak.resize(static_cast<size_t>(footer_start - data_start));
  if (fseek(f, static_cast<long>(data_start), SEEK_SET) != 0 ||
      fread(g_pak.data(), 1, g_pak.size(), f) != g_pak.size()) {
    return false;
  }
  const size_t data_size = static_cast<size_t>(index_start - data_start);
  size_t pos = data_size;
  for (uint32_t i = 0; i < count; i++) {
    if (pos + 4 > g_pak.size()) return false;
    const uint32_t path_len = read_u32(&g_pak[pos]);
    pos += 4;
    if (pos + path_len + 16 > g_pak.size()) return false;
    std::string path(reinterpret_cast<const char*>(&g_pak[pos]), path_len);
    pos += path_len;
    const uint64_t offset = read_u64(&g_pak[pos]);
    const uint64_t size = read_u64(&g_pak[pos + 8]);
    pos += 16;
    if (offset > data_size || size > data_size - offset) return false;
    g_pak_index[path] = {static_cast<size_t>(offset), static_cast<size_t>(size)};
  }
  return true;
}

}  // namespace

bool host_mount_embedded_game(void) {
  if (g_pak_mounted) return true;
  (void)kTurtleEmbedSupport;
  FILE* f = open_self();
  if (!f) return false;
  const bool ok = parse_pak(f);
  fclose(f);
  if (!ok) {
    g_pak.clear();
    g_pak_index.clear();
    return false;
  }
  g_pak_mounted = true;
  return true;
}

bool host_embedded_game_mounted(void) { return g_pak_mounted; }

bool host_embedded_lookup(const char* sd_path, const uint8_t** data, size_t* size) {
  if (!g_pak_mounted || !sd_path) return false;
  while (*sd_path == '/') sd_path++;
  const auto it = g_pak_index.find(sd_path);
  if (it == g_pak_index.end()) return false;
  if (data) *data = g_pak.data() + it->second.first;
  if (size) *size = it->second.second;
  return true;
}
