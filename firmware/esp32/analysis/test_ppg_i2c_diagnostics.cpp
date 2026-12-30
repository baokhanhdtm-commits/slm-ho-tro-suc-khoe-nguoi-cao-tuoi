#include <cassert>
#include <cstring>
#include "../sensor_test/i2c_registers.h"

int main() {
  TwoWire bus;
  uint8_t bytes[6]{};

  bus.status = 2;
  assert(!readRegisters(bus, 0x57, 0x07, bytes, sizeof(bytes)));
  assert(bus.requests == 0);
  assert(std::strcmp(ppgI2cFailure.phase, "address_read_register") == 0);
  assert(ppgI2cFailure.reg == 0x07 && ppgI2cFailure.status == 2);

  bus.status = 0;
  bus.bytes = 3;
  assert(!readRegisters(bus, 0x57, 0x07, bytes, sizeof(bytes)));
  assert(std::strcmp(ppgI2cFailure.phase, "read_payload") == 0);
  assert(ppgI2cFailure.expected == 6 && ppgI2cFailure.received == 3);

  bus.queue = false;
  assert(!writeRegisters(bus, 0x68, 0x19, bytes, sizeof(bytes)));
  assert(std::strcmp(ppgI2cFailure.phase, "read_payload") == 0);
  assert(!writeRegisters(bus, 0x57, 0x08, bytes, sizeof(bytes)));
  assert(std::strcmp(ppgI2cFailure.phase, "queue_write") == 0);

  bus.queue = true;
  bus.bytes = sizeof(bytes);
  assert(readRegisters(bus, 0x57, 0x07, bytes, sizeof(bytes)));
  assert(bytes[0] == 0x77 && bytes[5] == 0x77);
}
