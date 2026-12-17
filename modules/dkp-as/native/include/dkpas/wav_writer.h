// dkpas/wav_writer.h — minimal PCM WAV writer (16/24-bit) for offline render
#pragma once
#include <cstdint>
#include <string>
#include "dsp.h"

namespace dkpas {

// write a stereo/mono buffer to a WAV file. bit_depth: 16 or 24.
bool write_wav(const std::string& path, const Buffer& buf, int bit_depth = 24);

} // namespace dkpas
