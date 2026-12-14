// ipc/wav_writer.cpp — minimal PCM WAV writer (16/24-bit)
#include "dkpas/wav_writer.h"
#include <cstdio>
#include <cstring>
#include <cmath>
namespace dkpas {
bool write_wav(const std::string& path, const Buffer& buf, int bit_depth) {
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    std::uint16_t ch = (std::uint16_t)buf.channels;
    std::uint32_t sr = buf.sample_rate;
    std::uint16_t bps = (std::uint16_t)(bit_depth == 16 ? 16 : 24);
    std::uint16_t block = ch * (bps / 8);
    std::uint32_t data_bytes = (std::uint32_t)((std::size_t)buf.frames * block);
    std::uint32_t byte_rate = sr * block;
    // RIFF header
    std::fwrite("RIFF", 1, 4, f);
    std::uint32_t riff_size = 36 + data_bytes;
    std::fwrite(&riff_size, 4, 1, f);
    std::fwrite("WAVE", 1, 4, f);
    std::fwrite("fmt ", 1, 4, f);
    std::uint32_t fmt_size = 16;
    std::fwrite(&fmt_size, 4, 1, f);
    std::uint16_t pcm = 1;
    std::fwrite(&pcm, 2, 1, f);
    std::fwrite(&ch, 2, 1, f);
    std::fwrite(&sr, 4, 1, f);
    std::fwrite(&byte_rate, 4, 1, f);
    std::fwrite(&block, 2, 1, f);
    std::fwrite(&bps, 2, 1, f);
    std::fwrite("data", 1, 4, f);
    std::fwrite(&data_bytes, 4, 1, f);
    // interleaved samples
    for (std::uint32_t i = 0; i < buf.frames; ++i) {
        for (std::uint16_t c = 0; c < ch; ++c) {
            float v = buf.channel(c)[i];
            if (v > 1.0f) {
                v = 1.0f;
            }
            if (v < -1.0f) {
                v = -1.0f;
            }
            if (bps == 16) {
                std::int16_t s = (std::int16_t)(v * 32767.0f);
                std::fwrite(&s, 2, 1, f);
            } else {
                std::int32_t s = (std::int32_t)(v * 8388607.0f);
                std::uint8_t b3[3] = {(std::uint8_t)(s & 0xFF), (std::uint8_t)((s >> 8) & 0xFF), (std::uint8_t)((s >> 16) & 0xFF)};
                std::fwrite(b3, 1, 3, f);
            }
        }
    }
    std::fclose(f);
    return true;
}
} // namespace dkpas
