#pragma once

// En PC no hay bus SPI: TurtleReader.ino lo usa solo para montar la microSD (ver SD.h).

enum { FSPI = 0, HSPI = 1, VSPI = 2 };

class SPIClass {
 public:
  explicit SPIClass(int) {}
  void begin(int, int, int, int) {}
};
