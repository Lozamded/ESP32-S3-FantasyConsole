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

find_package(SDL2 REQUIRED)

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
target_link_libraries(turtleplayer PRIVATE lua54 SDL2::SDL2)
if(UNIX)
  target_link_libraries(turtleplayer PRIVATE m)
endif()
