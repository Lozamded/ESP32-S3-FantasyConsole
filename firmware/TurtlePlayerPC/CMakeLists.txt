cmake_minimum_required(VERSION 3.16)
project(TurtlePlayerPC C CXX)

# Player de PC: el firmware real de firmware/TurtleReader + shims de Arduino/SD (shim/) +
# frontend SDL2 (src/main.cpp). Ver README.md.

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

set(FW_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../TurtleReader)
set(LUA_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../libraries/lua54/src)

# TURTLE_PORTABLE: binario para distribuir (export AppImage de TurtleStudio). SDL2 se compila
# estatico desde la fuente oficial (fijada por hash) y libstdc++/libgcc tambien van estaticas:
# el binario solo depende de libc/libm. SDL sigue cargando X11/Wayland/audio del sistema en
# tiempo de ejecucion. Para que corra en distros viejas, compilar en un contenedor con glibc
# vieja: portable/build_portable_linux.sh.
option(TURTLE_PORTABLE "SDL2 y runtime C++ estaticos (binario distribuible)" OFF)
set(TURTLE_SDL2_URL
    "https://github.com/libsdl-org/SDL/releases/download/release-2.32.10/SDL2-2.32.10.tar.gz"
    CACHE STRING "Fuente de SDL2 para TURTLE_PORTABLE (URL o ruta local al .tar.gz)")
set(TURTLE_SDL2_SHA256 "5f5993c530f084535c65a6879e9b26ad441169b3e25d789d83287040a9ca5165"
    CACHE STRING "SHA-256 de TURTLE_SDL2_URL")

if(TURTLE_PORTABLE)
  include(FetchContent)
  set(SDL_SHARED OFF CACHE BOOL "" FORCE)
  set(SDL_STATIC ON CACHE BOOL "" FORCE)
  set(SDL_TEST OFF CACHE BOOL "" FORCE)
  set(SDL2_DISABLE_INSTALL ON CACHE BOOL "" FORCE)
  set(SDL2_DISABLE_UNINSTALL ON CACHE BOOL "" FORCE)
  FetchContent_Declare(sdl2 URL ${TURTLE_SDL2_URL} URL_HASH SHA256=${TURTLE_SDL2_SHA256})
  FetchContent_MakeAvailable(sdl2)
  set(TURTLE_SDL_TARGET SDL2::SDL2-static)
else()
  find_package(SDL2 REQUIRED)
  set(TURTLE_SDL_TARGET SDL2::SDL2)
endif()
# Windows: SDL2main aporta el WinMain que llama a nuestro main() (subsistema GUI, sin consola).
if(WIN32)
  set(TURTLE_SDL_TARGET SDL2::SDL2main ${TURTLE_SDL_TARGET})
endif()

# Lua 5.4.6 vendorizado, igual que en la placa: ARDUINO activa LUA_32BITS en luaconf.h
# (enteros y floats de 32 bits). Tiene que estar definido tambien en el C++ del firmware
# para que lua_Integer coincida a ambos lados (ver turtle_firmware abajo).
file(GLOB LUA_SOURCES ${LUA_DIR}/*.c)
list(FILTER LUA_SOURCES EXCLUDE REGEX ".*/(lua|luac|onelua)\\.c$")
add_library(lua54 STATIC ${LUA_SOURCES})
target_include_directories(lua54 PUBLIC ${LUA_DIR})
target_compile_definitions(lua54 PUBLIC ARDUINO=10800)
set_target_properties(lua54 PROPERTIES C_STANDARD 99)

add_executable(turtleplayer
  src/main.cpp
  src/host_platform.cpp
  src/sketch.cpp
  ${FW_DIR}/turtle_actor_lua.cpp
  ${FW_DIR}/turtle_asset_bin.cpp
  ${FW_DIR}/turtle_boot_font.cpp
  ${FW_DIR}/turtle_cart.cpp
  ${FW_DIR}/turtle_entry_lua.cpp
  ${FW_DIR}/turtle_font.cpp
  ${FW_DIR}/turtle_gpu.cpp
  ${FW_DIR}/turtle_gui_layer.cpp
  ${FW_DIR}/turtle_input.cpp
  ${FW_DIR}/turtle_json.cpp
  ${FW_DIR}/turtle_perf.cpp
  ${FW_DIR}/turtle_scene.cpp
  ${FW_DIR}/turtle_state.cpp
  ${FW_DIR}/turtle_tile_collision.cpp
  ${FW_DIR}/turtle_tileset.cpp
)
target_include_directories(turtleplayer PRIVATE shim ${FW_DIR})
# Sin panel (el framebuffer lo presenta SDL) y sin medidas de rendimiento de la placa.
target_compile_definitions(turtleplayer PRIVATE TURTLE_USE_DISPLAY=0 TURTLE_PERF=0)
target_link_libraries(turtleplayer PRIVATE lua54 ${TURTLE_SDL_TARGET})
if(TURTLE_PORTABLE AND UNIX AND NOT APPLE)
  target_link_options(turtleplayer PRIVATE -static-libstdc++ -static-libgcc)
endif()
if(WIN32)
  # Doble clic sin ventana de consola; la salida sigue llegando por pipe (pestana Jugar).
  set_target_properties(turtleplayer PROPERTIES WIN32_EXECUTABLE TRUE)
endif()
if(TURTLE_PORTABLE AND MINGW)
  # libstdc++, libgcc y winpthread dentro del .exe: no hace falta repartir DLLs de MinGW.
  target_link_options(turtleplayer PRIVATE -static)
endif()
if(UNIX)
  target_link_libraries(turtleplayer PRIVATE m)
endif()

# Windows con SDL2 dinamica (build nativo normal): SDL2.dll junto al .exe (el export a PC de
# TurtleStudio copia las DLL de esta carpeta). El build portable no tiene DLLs que copiar.
if(WIN32 AND NOT TURTLE_PORTABLE)
  add_custom_command(TARGET turtleplayer POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different $<TARGET_RUNTIME_DLLS:turtleplayer> $<TARGET_FILE_DIR:turtleplayer>
    COMMAND_EXPAND_LISTS)
endif()
