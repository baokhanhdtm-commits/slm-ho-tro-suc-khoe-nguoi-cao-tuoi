#pragma once

#include "ppg_realtime_core.h"

struct SensorFrame;

bool ppgRuntimeBegin();
bool ppgRuntimeStart(ppg::Mode mode);
void ppgRuntimeStop();
void ppgRuntimeFrame(const SensorFrame &frame);
void ppgRuntimeSensorState(bool ready);
void ppgRuntimePoll();
