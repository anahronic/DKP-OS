/* dkpas/audio_shm.h — DKP OS audio device broker protocol, version 1 (DKP-DEV-011-R1, stage B).
 *
 * The trusted DKP OS audio broker (dkp_audio_broker, outside the module sandbox) owns the sound device; the
 * Audio Studio engine (inside the sandbox) exchanges PCM with it through one memory-mapped file in the module's
 * data directory: a header followed by a playback ring (engine -> broker) and a capture ring (broker -> engine).
 * Both rings are single-producer/single-consumer with 64-bit monotonic frame counters (no wrap-around in
 * practice: 2^64 frames). Lock-free 64-bit atomics are address-free on the supported platforms (x86-64,
 * AArch64), so they are valid across processes. The engine validates every field it reads (magic, version,
 * sizes, format) before mapping the rings; counters are never trusted to be within bounds.
 *
 * The same file is kept byte-identical at dkpreadeditor/native/audio_broker/dkp_audio_shm.h (a test compares
 * them): the broker is DKP OS code and does not include module headers.
 */
#ifndef DKP_AUDIO_SHM_H
#define DKP_AUDIO_SHM_H
#include <atomic>
#include <cstdint>

namespace dkp_audio {

constexpr char MAGIC[8] = {'D', 'K', 'P', 'A', 'U', 'D', '0', '1'};
constexpr std::uint32_t VERSION = 1;
constexpr std::uint32_t MAX_CHANNELS = 8;
constexpr std::uint32_t MAX_CAPACITY = 1u << 20;      /* frames per ring */
constexpr std::uint32_t FLAG_PLAYBACK = 1, FLAG_CAPTURE = 2;

enum State : std::uint32_t { STARTING = 0, RUNNING = 1, STOPPED = 2, LOST = 3, FAILED = 4 };

struct Header {
    char magic[8];
    std::uint32_t version;
    std::uint32_t header_size;          /* sizeof(Header) */
    std::uint32_t sample_rate;
    std::uint32_t channels;             /* interleaved float32 in both rings */
    std::uint32_t period;               /* device period in frames */
    std::uint32_t capacity;             /* frames per ring */
    std::uint32_t flags;                /* FLAG_PLAYBACK | FLAG_CAPTURE */
    std::uint32_t reserved0;
    std::atomic<std::uint64_t> pb_write;      /* engine: frames written to the playback ring */
    std::atomic<std::uint64_t> pb_read;       /* broker: frames sent to the device */
    std::atomic<std::uint64_t> cap_write;     /* broker: frames received from the device */
    std::atomic<std::uint64_t> cap_read;      /* engine: frames taken from the capture ring */
    std::atomic<std::uint64_t> underruns;     /* broker: callbacks that found the playback ring short */
    std::atomic<std::uint64_t> overruns;      /* broker: capture blocks dropped on a full ring (whole blocks) */
    std::atomic<std::uint64_t> dropped_frames;/* broker: capture frames dropped */
    std::atomic<std::uint64_t> callbacks;     /* broker heartbeat: device callbacks */
    std::atomic<std::uint64_t> engine_beat;   /* engine heartbeat: pump iterations */
    std::atomic<std::uint32_t> state;         /* State, written by the broker */
    std::atomic<std::uint32_t> stop;          /* 1 = the engine asks the broker to stop */
    char device_name[256];                    /* NUL-terminated, informational */
    char reserved[128];
};
static_assert(std::atomic<std::uint64_t>::is_always_lock_free, "64-bit atomics must be lock-free across processes");
static_assert(std::atomic<std::uint32_t>::is_always_lock_free, "32-bit atomics must be lock-free across processes");

inline std::uint64_t ring_bytes(std::uint32_t capacity, std::uint32_t channels) {
    return (std::uint64_t)capacity * channels * sizeof(float);
}
inline std::uint64_t file_size(std::uint32_t capacity, std::uint32_t channels) {
    return sizeof(Header) + 2 * ring_bytes(capacity, channels);
}
inline float* playback_ring(Header* h) { return reinterpret_cast<float*>(reinterpret_cast<char*>(h) + sizeof(Header)); }
inline float* capture_ring(Header* h) {
    return reinterpret_cast<float*>(reinterpret_cast<char*>(h) + sizeof(Header) + ring_bytes(h->capacity, h->channels));
}

/* copy `frames` interleaved frames into a ring at frame counter `pos` (wraps at capacity) */
inline void ring_put(float* ring, std::uint32_t capacity, std::uint32_t ch, std::uint64_t pos, const float* src,
                     std::uint32_t frames) {
    for (std::uint32_t i = 0; i < frames; ++i) {
        const std::uint64_t k = (pos + i) % capacity;
        for (std::uint32_t c = 0; c < ch; ++c) ring[k * ch + c] = src ? src[(std::uint64_t)i * ch + c] : 0.0f;
    }
}
inline void ring_get(const float* ring, std::uint32_t capacity, std::uint32_t ch, std::uint64_t pos, float* dst,
                     std::uint32_t frames) {
    for (std::uint32_t i = 0; i < frames; ++i) {
        const std::uint64_t k = (pos + i) % capacity;
        for (std::uint32_t c = 0; c < ch; ++c) dst[(std::uint64_t)i * ch + c] = ring[k * ch + c];
    }
}

/* Memory-mapped file shared by the broker and the engine (create: broker; open: engine). */
class Mapping {
public:
    Mapping() = default;
    Mapping(const Mapping&) = delete;
    Mapping& operator=(const Mapping&) = delete;
    ~Mapping() { close(); }
    bool create(const char* path, std::uint64_t size) { return open_impl(path, size, true); }
    bool open(const char* path) { return open_impl(path, 0, false); }
    void* data() const { return ptr_; }
    std::uint64_t size() const { return size_; }
    void close();
private:
    bool open_impl(const char* path, std::uint64_t size, bool create);
    void* ptr_ = nullptr;
    std::uint64_t size_ = 0;
#ifdef _WIN32
    void* file_ = nullptr;
    void* map_ = nullptr;
#else
    int fd_ = -1;
#endif
};

}  // namespace dkp_audio

#ifdef DKP_AUDIO_SHM_IMPLEMENTATION
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <string>
namespace dkp_audio {
static std::wstring widen(const char* s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, nullptr, 0);
    std::wstring w(n > 0 ? n : 1, L'\0');
    if (n > 0) MultiByteToWideChar(CP_UTF8, 0, s, -1, &w[0], n);
    return w;
}
bool Mapping::open_impl(const char* path, std::uint64_t size, bool create) {
    close();
    std::wstring w = widen(path);
    HANDLE f = CreateFileW(w.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                           create ? CREATE_NEW : OPEN_EXISTING, FILE_ATTRIBUTE_TEMPORARY, nullptr);
    if (f == INVALID_HANDLE_VALUE) return false;
    if (!create) {
        LARGE_INTEGER li;
        if (!GetFileSizeEx(f, &li) || li.QuadPart <= 0) { CloseHandle(f); return false; }
        size = (std::uint64_t)li.QuadPart;
    }
    HANDLE m = CreateFileMappingW(f, nullptr, PAGE_READWRITE, (DWORD)(size >> 32), (DWORD)(size & 0xffffffffu), nullptr);
    if (!m) { CloseHandle(f); return false; }
    void* p = MapViewOfFile(m, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0, (SIZE_T)size);
    if (!p) { CloseHandle(m); CloseHandle(f); return false; }
    file_ = f; map_ = m; ptr_ = p; size_ = size;
    return true;
}
void Mapping::close() {
    if (ptr_) UnmapViewOfFile(ptr_);
    if (map_) CloseHandle((HANDLE)map_);
    if (file_) CloseHandle((HANDLE)file_);
    ptr_ = nullptr; map_ = nullptr; file_ = nullptr; size_ = 0;
}
}  // namespace dkp_audio
#else
#include <cstring>
#include <fcntl.h>
#include <string>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
namespace dkp_audio {
bool Mapping::open_impl(const char* path, std::uint64_t size, bool create) {
    close();
    int fd = -1;
    if (create) {
        // A new file only, in a folder that is not a link (the folder is writable by the sandboxed module, which could
        // put a link there; audit DKP-DEV-011-R1-2, L4): the folder is opened without following a link, the file is
        // created inside it exclusively and without following one.
        const char* slash = std::strrchr(path, '/');
        std::string dir = slash ? std::string(path, (size_t)(slash - path)) : std::string(".");
        const char* name = slash ? slash + 1 : path;
        int dfd = ::open(dir.empty() ? "/" : dir.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
        if (dfd < 0) return false;
        fd = ::openat(dfd, name, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
        ::close(dfd);
    } else {
        fd = ::open(path, O_RDWR | O_NOFOLLOW);
    }
    if (fd < 0) return false;
    if (create) {
        if (ftruncate(fd, (off_t)size) != 0) { ::close(fd); return false; }
    } else {
        struct stat st;
        if (fstat(fd, &st) != 0 || st.st_size <= 0) { ::close(fd); return false; }
        size = (std::uint64_t)st.st_size;
    }
    void* p = mmap(nullptr, (size_t)size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (p == MAP_FAILED) { ::close(fd); return false; }
    fd_ = fd; ptr_ = p; size_ = size;
    return true;
}
void Mapping::close() {
    if (ptr_) munmap(ptr_, (size_t)size_);
    if (fd_ >= 0) ::close(fd_);
    ptr_ = nullptr; fd_ = -1; size_ = 0;
}
}  // namespace dkp_audio
#endif
#endif  /* DKP_AUDIO_SHM_IMPLEMENTATION */
#endif
