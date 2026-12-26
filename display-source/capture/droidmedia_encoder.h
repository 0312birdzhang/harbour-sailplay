/*
 * droidmedia_encoder.h — H.264 hardware encoder via libhybris + libdroidmedia.so.
 * Dynamically loaded at runtime; supports both modern (>=0.20260819) and legacy
 * DroidMediaCodecEncoderMetaData ABI layouts.
 */
#ifndef SAILPLAY_DROIDMEDIA_ENCODER_H
#define SAILPLAY_DROIDMEDIA_ENCODER_H

#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>

namespace imira {

class DroidMediaEncoder {
public:
    using OutputCallback = std::function<void(const uint8_t *data, size_t size, bool idr)>;

    ~DroidMediaEncoder() { stop(); }

    bool init(int width, int height, int fps, int bitrate, const OutputCallback &cb, bool useHevc = false);
    bool encode(const uint8_t *yuv, size_t size, bool forceIdr = false);
    // Takes ownership of malloc'd yuv buffer (freed by codec unref callback).
    bool encodeOwned(uint8_t *yuv, size_t size, bool forceIdr = false);
    void stop();

    bool wantsNV12() const { return m_nv12; }
    int sliceHeight() const { return m_sliceHeight; }
    const std::string &lastError() const { return m_error; }

private:
    bool loadLibrary();
    bool startCodec();
    void stopCodec();

    static void onDataAvailable(void *opaque, void *encoded);
    static void onError(void *opaque, int err);
    static void onEos(void *opaque);
    static int onSizeChanged(void *opaque, int32_t w, int32_t h);

    void *m_droid = nullptr;
    void *m_codec = nullptr;

    bool (*m_init)(void) = nullptr;
    void *(*m_create_encoder)(void *) = nullptr;
    bool (*m_start)(void *) = nullptr;
    void (*m_stop)(void *) = nullptr;
    void (*m_destroy)(void *) = nullptr;
    void (*m_queue)(void *, void *, void *) = nullptr;
    void (*m_set_callbacks)(void *, void *, void *) = nullptr;
    void (*m_set_data_callbacks)(void *, void *, void *) = nullptr;
    unsigned int (*m_get_color_formats)(void *, int, uint32_t *, unsigned int) = nullptr;

    OutputCallback m_cb;
    int m_width = 0;
    int m_height = 0;
    int m_sliceHeight = 0;
    int m_fps = 30;
    int m_bitrate = 4000000;
    bool m_nv12 = true;
    bool m_hevc = false;
    int64_t m_frameIndex = 0;
    std::string m_error;
    std::mutex m_mtx;
};

} // namespace imira

#endif
