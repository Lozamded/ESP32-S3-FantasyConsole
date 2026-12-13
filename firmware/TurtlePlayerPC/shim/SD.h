#pragma once

// Implementacion de PC de la parte de la libreria SD de Arduino que usa el firmware:
// SD.begin/end/exists/open y File.size/read/available/close, sobre una carpeta del PC
// (host_set_sd_root). Solo lectura: el firmware nunca escribe en la SD.

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <sys/stat.h>

#include "host_platform.h"

constexpr int FILE_READ = 0;

class File {
 public:
  File() = default;
  explicit File(FILE* fp) : fp_(fp) {}
  explicit operator bool() const { return fp_ != nullptr; }

  size_t size() {
    if (!fp_) return 0;
    const long pos = ftell(fp_);
    fseek(fp_, 0, SEEK_END);
    const long end = ftell(fp_);
    fseek(fp_, pos, SEEK_SET);
    return end < 0 ? 0 : static_cast<size_t>(end);
  }
  size_t read(uint8_t* buf, size_t len) { return fp_ ? fread(buf, 1, len, fp_) : 0; }
  int read() { return fp_ ? fgetc(fp_) : -1; }
  int available() {
    if (!fp_) return 0;
    const long pos = ftell(fp_);
    const size_t total = size();
    return pos < 0 ? 0 : static_cast<int>(total - static_cast<size_t>(pos));
  }
  void close() {
    if (fp_) fclose(fp_);
    fp_ = nullptr;
  }

 private:
  FILE* fp_ = nullptr;
};

struct SDClass {
  template <typename... Args>
  bool begin(Args&&...) {
    return true;
  }
  void end() {}
  bool exists(const char* path) {
    char full[1024];
    struct stat st;
    return stat(host_sd_path(path, full, sizeof full), &st) == 0;
  }
  File open(const char* path, int /*mode*/ = FILE_READ) {
    char full[1024];
    return File(fopen(host_sd_path(path, full, sizeof full), "rb"));
  }
};

inline SDClass SD;
