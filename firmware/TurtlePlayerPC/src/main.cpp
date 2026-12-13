// TurtlePlayerPC: corre el firmware real de la consola (firmware/TurtleReader) en el PC.
// SDL2 hace de pantalla (framebuffer 164x124 escalado) y de botones (teclado / mando); la
// carpeta del paquete exportado (build/) hace de microSD.
//
//   turtleplayer [carpeta_del_paquete] [--scale N] [--title TEXTO]
//
// Sin carpeta usa el juego embebido al final del propio ejecutable (export con "embeber"), o si
// no hay, `game/` junto al ejecutable: asi quedan los exports a PC/Windows de TurtleStudio, que
// se abren con doble clic. Titulo de ventana: --title, si no la primera linea de
// <paquete>/title.txt (lo escribe el export a PC), si no "TurtlePlayer".
//
// Opciones para pruebas automaticas (sin teclado ni pantalla, p. ej. SDL_VIDEODRIVER=dummy):
//   --exit-after MS        sale sola tras MS milisegundos
//   --screenshot FILE.bmp  al salir guarda el ultimo fotograma (164x124)
//   --hold BTN:DESDE:HASTA mantiene pulsado BTN (LEFT..R, ver kButtonNames) entre esos ms

#include <SDL.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "SD.h"
#include "host_platform.h"
#include "turtle_gpu.h"
#include "turtle_input.h"

void setup();
void loop();

namespace {

constexpr int kW = 164;
constexpr int kH = 124;
constexpr uint32_t kPresentIntervalMs = 16;

SDL_Window* g_window = nullptr;
SDL_Renderer* g_renderer = nullptr;
SDL_Texture* g_texture = nullptr;
SDL_GameController* g_pad = nullptr;
bool g_running = true;
uint32_t g_frame[kW * kH];

struct ScriptedHold {
  int pin;
  uint64_t from_ms;
  uint64_t to_ms;
};
constexpr int kMaxHolds = 64;
ScriptedHold g_holds[kMaxHolds];
int g_hold_count = 0;

struct ButtonName {
  const char* name;
  int pin;
};

const ButtonName kButtonNames[] = {
    {"LEFT", TURTLE_BTN_PIN_LEFT}, {"RIGHT", TURTLE_BTN_PIN_RIGHT}, {"UP", TURTLE_BTN_PIN_UP},
    {"DOWN", TURTLE_BTN_PIN_DOWN}, {"A", TURTLE_BTN_PIN_A},         {"B", TURTLE_BTN_PIN_B},
    {"C", TURTLE_BTN_PIN_C},       {"D", TURTLE_BTN_PIN_D},         {"START", TURTLE_BTN_PIN_START},
    {"BACK", TURTLE_BTN_PIN_BACK}, {"L", TURTLE_BTN_PIN_L},         {"R", TURTLE_BTN_PIN_R},
};

bool parse_hold(const char* spec) {
  char name[16];
  unsigned long from = 0, to = 0;
  if (g_hold_count >= kMaxHolds || sscanf(spec, "%15[^:]:%lu:%lu", name, &from, &to) != 3) {
    return false;
  }
  for (const ButtonName& b : kButtonNames) {
    if (strcmp(b.name, name) == 0) {
      g_holds[g_hold_count++] = {b.pin, from, to};
      return true;
    }
  }
  return false;
}

struct KeyBinding {
  SDL_Scancode key;
  int pin;
};

// Teclado -> pin del boton en la placa (mismos TURTLE_BTN_PIN_* que lee turtle_input.cpp).
const KeyBinding kKeys[] = {
    {SDL_SCANCODE_LEFT, TURTLE_BTN_PIN_LEFT},    {SDL_SCANCODE_RIGHT, TURTLE_BTN_PIN_RIGHT},
    {SDL_SCANCODE_UP, TURTLE_BTN_PIN_UP},        {SDL_SCANCODE_DOWN, TURTLE_BTN_PIN_DOWN},
    {SDL_SCANCODE_Z, TURTLE_BTN_PIN_A},          {SDL_SCANCODE_X, TURTLE_BTN_PIN_B},
    {SDL_SCANCODE_C, TURTLE_BTN_PIN_C},          {SDL_SCANCODE_V, TURTLE_BTN_PIN_D},
    {SDL_SCANCODE_RETURN, TURTLE_BTN_PIN_START}, {SDL_SCANCODE_BACKSPACE, TURTLE_BTN_PIN_BACK},
    {SDL_SCANCODE_A, TURTLE_BTN_PIN_L},          {SDL_SCANCODE_S, TURTLE_BTN_PIN_R},
};

struct PadBinding {
  SDL_GameControllerButton button;
  int pin;
};

const PadBinding kPad[] = {
    {SDL_CONTROLLER_BUTTON_DPAD_LEFT, TURTLE_BTN_PIN_LEFT},
    {SDL_CONTROLLER_BUTTON_DPAD_RIGHT, TURTLE_BTN_PIN_RIGHT},
    {SDL_CONTROLLER_BUTTON_DPAD_UP, TURTLE_BTN_PIN_UP},
    {SDL_CONTROLLER_BUTTON_DPAD_DOWN, TURTLE_BTN_PIN_DOWN},
    {SDL_CONTROLLER_BUTTON_A, TURTLE_BTN_PIN_A},
    {SDL_CONTROLLER_BUTTON_B, TURTLE_BTN_PIN_B},
    {SDL_CONTROLLER_BUTTON_X, TURTLE_BTN_PIN_C},
    {SDL_CONTROLLER_BUTTON_Y, TURTLE_BTN_PIN_D},
    {SDL_CONTROLLER_BUTTON_START, TURTLE_BTN_PIN_START},
    {SDL_CONTROLLER_BUTTON_BACK, TURTLE_BTN_PIN_BACK},
    {SDL_CONTROLLER_BUTTON_LEFTSHOULDER, TURTLE_BTN_PIN_L},
    {SDL_CONTROLLER_BUTTON_RIGHTSHOULDER, TURTLE_BTN_PIN_R},
};

void open_first_pad() {
  if (g_pad) return;
  for (int i = 0; i < SDL_NumJoysticks(); i++) {
    if (SDL_IsGameController(i) && (g_pad = SDL_GameControllerOpen(i)) != nullptr) return;
  }
}

void update_pins() {
  // Varias fuentes pueden pulsar el mismo pin: se acumula antes de escribir.
  bool low[64] = {};
  const Uint8* keys = SDL_GetKeyboardState(nullptr);
  for (const KeyBinding& k : kKeys) {
    if (keys[k.key]) low[k.pin] = true;
  }
  if (g_pad) {
    for (const PadBinding& p : kPad) {
      if (SDL_GameControllerGetButton(g_pad, p.button)) low[p.pin] = true;
    }
    const int dead = 16000;
    const int ax = SDL_GameControllerGetAxis(g_pad, SDL_CONTROLLER_AXIS_LEFTX);
    const int ay = SDL_GameControllerGetAxis(g_pad, SDL_CONTROLLER_AXIS_LEFTY);
    if (ax < -dead) low[TURTLE_BTN_PIN_LEFT] = true;
    if (ax > dead) low[TURTLE_BTN_PIN_RIGHT] = true;
    if (ay < -dead) low[TURTLE_BTN_PIN_UP] = true;
    if (ay > dead) low[TURTLE_BTN_PIN_DOWN] = true;
  }
  const uint64_t now = host_millis();
  for (int i = 0; i < g_hold_count; i++) {
    if (now >= g_holds[i].from_ms && now < g_holds[i].to_ms) low[g_holds[i].pin] = true;
  }
  for (const KeyBinding& k : kKeys) host_set_pin_low(k.pin, low[k.pin]);
}

void toggle_fullscreen() {
  const bool full = (SDL_GetWindowFlags(g_window) & SDL_WINDOW_FULLSCREEN_DESKTOP) != 0;
  SDL_SetWindowFullscreen(g_window, full ? 0 : SDL_WINDOW_FULLSCREEN_DESKTOP);
}

void pump_events() {
  SDL_Event e;
  while (SDL_PollEvent(&e)) {
    switch (e.type) {
      case SDL_QUIT:
        g_running = false;
        break;
      case SDL_KEYDOWN:
        if (e.key.keysym.scancode == SDL_SCANCODE_ESCAPE) g_running = false;
        if (e.key.keysym.scancode == SDL_SCANCODE_F11 && !e.key.repeat) toggle_fullscreen();
        break;
      case SDL_CONTROLLERDEVICEADDED:
        open_first_pad();
        break;
      case SDL_CONTROLLERDEVICEREMOVED:
        if (g_pad && !SDL_GameControllerGetAttached(g_pad)) {
          SDL_GameControllerClose(g_pad);
          g_pad = nullptr;
          open_first_pad();
        }
        break;
      default:
        break;
    }
  }
  update_pins();
}

void present() {
  // RGB565 (lo mismo que recibe el panel) -> ARGB8888.
  const uint8_t* fb = turtle_gpu_fb_data();
  const uint16_t* pal565 = turtle_gpu_palette_data();
  uint32_t pal[32];
  for (int i = 0; i < 32; i++) {
    const uint16_t c = pal565[i];
    const uint32_t r = ((c >> 11) & 0x1F) * 255 / 31;
    const uint32_t g = ((c >> 5) & 0x3F) * 255 / 63;
    const uint32_t b = (c & 0x1F) * 255 / 31;
    pal[i] = 0xFF000000u | (r << 16) | (g << 8) | b;
  }
  for (int i = 0; i < kW * kH; i++) g_frame[i] = pal[fb[i] & 31];
  SDL_UpdateTexture(g_texture, nullptr, g_frame, kW * static_cast<int>(sizeof(uint32_t)));
  SDL_SetRenderDrawColor(g_renderer, 0, 0, 0, 255);
  SDL_RenderClear(g_renderer);
  SDL_RenderCopy(g_renderer, g_texture, nullptr, nullptr);
  SDL_RenderPresent(g_renderer);
}

bool save_screenshot(const char* path) {
  SDL_Surface* surf = SDL_CreateRGBSurfaceWithFormatFrom(
      g_frame, kW, kH, 32, kW * static_cast<int>(sizeof(uint32_t)), SDL_PIXELFORMAT_ARGB8888);
  const bool ok = surf && SDL_SaveBMP(surf, path) == 0;
  if (!ok) fprintf(stderr, "screenshot %s: %s\n", path, SDL_GetError());
  SDL_FreeSurface(surf);
  return ok;
}

void delay_hook() {
  pump_events();
  if (!g_running) std::exit(0);
}

constexpr const char* kDefaultGameDir = "game";

std::string default_package_dir() {
  char* base = SDL_GetBasePath();  // carpeta del ejecutable, con separador final
  std::string dir = base ? std::string(base) + kDefaultGameDir : std::string(kDefaultGameDir);
  SDL_free(base);
  return dir;
}

/** Primera linea de /title.txt del paquete montado (carpeta o juego embebido), o "". */
std::string title_from_package() {
  std::string title;
  File f = SD.open("/title.txt", FILE_READ);
  if (!f) return title;
  int c;
  while ((c = f.read()) >= 0 && c != '\n' && c != '\r' && title.size() < 128) {
    title += static_cast<char>(c);
  }
  f.close();
  return title;
}

void usage(const char* argv0) {
  fprintf(stderr,
          "Uso: %s [carpeta_del_paquete] [--scale N] [--title TEXTO] [--exit-after MS]\n"
          "       [--screenshot F.bmp] [--hold BTN:DESDE_MS:HASTA_MS ...]\n"
          "  La carpeta es la exportada por TurtleStudio (main.turtlecart + studio/ + ...);\n"
          "  por defecto, game/ junto al ejecutable.\n"
          "Teclas: flechas, Z/X/C/V = A/B/C/D, Enter = START, Retroceso = BACK, A/S = L/R,\n"
          "        F11 = pantalla completa, Esc = salir.\n",
          argv0);
}

}  // namespace

int main(int argc, char** argv) {
  const char* package_arg = nullptr;
  const char* title_arg = nullptr;
  int scale = 4;
  long exit_after_ms = -1;
  const char* screenshot = nullptr;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--scale") == 0 && i + 1 < argc) {
      scale = atoi(argv[++i]);
    } else if (strcmp(argv[i], "--title") == 0 && i + 1 < argc) {
      title_arg = argv[++i];
    } else if (strcmp(argv[i], "--exit-after") == 0 && i + 1 < argc) {
      exit_after_ms = atol(argv[++i]);
    } else if (strcmp(argv[i], "--screenshot") == 0 && i + 1 < argc) {
      screenshot = argv[++i];
    } else if (strcmp(argv[i], "--hold") == 0 && i + 1 < argc) {
      if (!parse_hold(argv[++i])) {
        fprintf(stderr, "--hold invalido: %s\n", argv[i]);
        return 2;
      }
    } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
      usage(argv[0]);
      return 0;
    } else if (!package_arg && argv[i][0] != '-') {
      package_arg = argv[i];
    } else {
      usage(argv[0]);
      return 2;
    }
  }
  if (scale < 1) scale = 1;
  // Origen del juego: carpeta pasada por argumento > juego embebido en el ejecutable > game/
  // junto al ejecutable.
  if (package_arg) {
    host_set_sd_root(package_arg);
  } else if (!host_mount_embedded_game()) {
    host_set_sd_root(default_package_dir().c_str());
  }
  std::string title = title_arg ? title_arg : title_from_package();
  if (title.empty()) title = "TurtlePlayer";

  if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0) {
    fprintf(stderr, "SDL_Init: %s\n", SDL_GetError());
    return 1;
  }
  g_window = SDL_CreateWindow(title.c_str(), SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                              kW * scale, kH * scale, SDL_WINDOW_RESIZABLE);
  g_renderer = g_window ? SDL_CreateRenderer(g_window, -1, 0) : nullptr;
  g_texture = g_renderer ? SDL_CreateTexture(g_renderer, SDL_PIXELFORMAT_ARGB8888,
                                             SDL_TEXTUREACCESS_STREAMING, kW, kH)
                         : nullptr;
  if (!g_texture) {
    fprintf(stderr, "SDL: %s\n", SDL_GetError());
    return 1;
  }
  SDL_SetHint(SDL_HINT_RENDER_SCALE_QUALITY, "nearest");
  SDL_RenderSetLogicalSize(g_renderer, kW, kH);
  SDL_RenderSetIntegerScale(g_renderer, SDL_TRUE);
  open_first_pad();

  host_set_delay_hook(delay_hook);
  setup();

  uint64_t last_present = 0;
  while (g_running) {
    pump_events();
    loop();
    const uint64_t now = host_millis();
    if (now - last_present >= kPresentIntervalMs) {
      present();
      last_present = now;
    }
    if (exit_after_ms >= 0 && now >= static_cast<uint64_t>(exit_after_ms)) g_running = false;
  }
  present();
  if (screenshot && !save_screenshot(screenshot)) return 1;

  if (g_pad) SDL_GameControllerClose(g_pad);
  SDL_DestroyTexture(g_texture);
  SDL_DestroyRenderer(g_renderer);
  SDL_DestroyWindow(g_window);
  SDL_Quit();
  return 0;
}
