#include "host_platform.h"

#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>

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
