#pragma once

// Implementacion de PC de la parte de <Arduino.h> que usa firmware/TurtleReader. A diferencia
// de host_tests/arduino_shim (solo para chequeo de tipos), esta es real: reloj, espera y
// lectura de botones funcionan. Ver host_platform.cpp.

#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <string>

// Como el Arduino.h real: headers C estandar disponibles sin incluirlos aparte.
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"  // el core ESP32 de Arduino tambien lo incluye via Arduino.h
#include "host_platform.h"

struct SerialShim {
  void begin(unsigned long) {}
  void printf(const char* fmt, ...) {
    va_list args;
    va_start(args, fmt);
    vfprintf(stdout, fmt, args);
    va_end(args);
    fflush(stdout);
  }
  void println() { print("\n"); }
  void println(const char* s) {
    print(s);
    print("\n");
  }
  void print(const char* s) {
    fputs(s ? s : "", stdout);
    fflush(stdout);
  }
  void print(char c) {
    fputc(c, stdout);
    fflush(stdout);
  }
};

inline SerialShim Serial;

constexpr int LOW = 0;
constexpr int HIGH = 1;
constexpr int INPUT = 0x01;
constexpr int INPUT_PULLUP = 0x05;

inline void pinMode(int, int) {}
inline int digitalRead(int pin) { return host_pin_is_low(pin) ? LOW : HIGH; }

inline unsigned long millis() { return static_cast<unsigned long>(host_millis()); }
inline unsigned long micros() { return static_cast<unsigned long>(host_micros()); }
inline void delay(unsigned long ms) { host_delay(ms); }
inline void yield() {}

class String : public std::string {
 public:
  String() = default;
  String(const char* s) : std::string(s) {}  // NOLINT(google-explicit-constructor)
  String& operator+=(char c) {
    std::string::operator+=(c);
    return *this;
  }
};
