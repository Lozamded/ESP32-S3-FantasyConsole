#pragma once

// Implementacion de PC de la parte de la libreria SD de Arduino que usa el firmware:
// SD.begin/end/exists/open y File.size/read/available/close. Solo lectura: el firmware nunca
// escribe en la SD. Dos origenes (ver host_platform.h):
//   - una carpeta del PC (host_set_sd_root): el paquete exportado, o game/ junto al ejecutable;
//   - el juego embebido al final del propio ejecutable (host_mount_embedded_game): en memoria.

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <sys/stat.h>

#include "host_platform.h"

constexpr int FILE_READ = 0;

class File {
 public:
  File() = default;
  explicit File(FILE* fp) : fp_(fp) {}
  File(const uint8_t* data, size_t size) : mem_(data), mem_size_(size), is_mem_(true) {}
  explicit operator bool() const { return is_mem_ || fp_ != nullptr; }

  size_t size() {
    if (is_mem_) return mem_size_;
    if (!fp_) return 0;
    const long pos = ftell(fp_);
    fseek(fp_, 0, SEEK_END);
    const long end = ftell(fp_);
    fseek(fp_, pos, SEEK_SET);
    return end < 0 ? 0 : static_cast<size_t>(end);
  }
  size_t read(uint8_t* buf, size_t len) {
    if (is_mem_) {
      const size_t n = len < mem_size_ - mem_pos_ ? len : mem_size_ - mem_pos_;
      memcpy(buf, mem_ + mem_pos_, n);
      mem_pos_ += n;
      return n;
    }
    return fp_ ? fread(buf, 1, len, fp_) : 0;
  }
  int read() {
    if (is_mem_) return mem_pos_ < mem_size_ ? mem_[mem_pos_++] : -1;
    return fp_ ? fgetc(fp_) : -1;
  }
  int available() {
    if (is_mem_) return static_cast<int>(mem_size_ - mem_pos_);
    if (!fp_) return 0;
    const long pos = ftell(fp_);
    const size_t total = size();
    return pos < 0 ? 0 : static_cast<int>(total - static_cast<size_t>(pos));
  }
  void close() {
    if (fp_) fclose(fp_);
    fp_ = nullptr;
    is_mem_ = false;
  }

 private:
  FILE* fp_ = nullptr;
  const uint8_t* mem_ = nullptr;
  size_t mem_size_ = 0;
  size_t mem_pos_ = 0;
  bool is_mem_ = false;
};

struct SDClass {
  template <typename... Args>
  bool begin(Args&&...) {
    return true;
  }
  void end() {}
  bool exists(const char* path) {
    if (host_embedded_game_mounted()) {
      return host_embedded_lookup(path, nullptr, nullptr);
    }
    char full[1024];
    struct stat st;
    return stat(host_sd_path(path, full, sizeof full), &st) == 0;
  }
  File open(const char* path, int /*mode*/ = FILE_READ) {
    if (host_embedded_game_mounted()) {
      const uint8_t* data = nullptr;
      size_t size = 0;
      return host_embedded_lookup(path, &data, &size) ? File(data, size) : File();
    }
    char full[1024];
    return File(fopen(host_sd_path(path, full, sizeof full), "rb"));
  }
};

inline SDClass SD;
