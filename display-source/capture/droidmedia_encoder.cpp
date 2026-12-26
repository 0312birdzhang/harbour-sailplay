/*
 * droidmedia_encoder.cpp — H.264 hardware encoder via libhybris + libdroidmedia.so.
 */
#include "droidmedia_encoder.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <dlfcn.h>

namespace imira {

namespace {

// OpenMAX IL constants
constexpr int32_t kOmxColorFormatYUV420Planar = 0x13;
constexpr int32_t kOmxColorFormatYUV420SemiPlanar = 0x15;
constexpr int32_t kOmxAvcProfileBaseline = 0x01;
constexpr int32_t kOmxAvcLevel31 = 0x200;
constexpr int32_t kOmxAvcLevel40 = 0x800;
constexpr int32_t kOmxAvcLevel42 = 0x2000;

constexpr int32_t kCodecHwOnly = 0x2;
constexpr int32_t kBitrateModeVbr = 1;
constexpr int32_t kBitrateModeCbr = 2;

struct DroidMediaData {
    void *data;
    ssize_t size;
};

using DroidMediaCallback = void (*)(void *);

struct DroidMediaBufferCallbacks {
    DroidMediaCallback ref;
    DroidMediaCallback unref;
    void *data;
};

struct DroidMediaCodecMetaData {
    const char *type;
    int32_t width;
    int32_t height;
    int32_t fps;
    int32_t channels;
    int32_t sample_rate;
    int32_t hal_format;
    int32_t flags;
};

struct DroidMediaCodecMetaDataAlt {
    const char *type;
    int32_t width;
    int32_t height;
    int32_t fps;
    int32_t channels;
    int32_t sample_rate;
    int32_t hal_format;
    int32_t flags;
    int32_t stride;
    int32_t slice_height;
};

struct DroidMediaCodecEncoderH264Settings {
    int32_t profile;
    int32_t level;
    int32_t prepend_header_to_sync_frames;
};

struct DroidMediaCodecEncoderMetaData {
    DroidMediaCodecMetaData parent;
    int32_t color_format;
    int32_t bitrate;
    int32_t meta_data;
    int32_t stride;
    int32_t slice_height;
    int32_t max_input_size;
    int32_t bitrate_mode;
    union {
        DroidMediaCodecEncoderH264Settings h264;
    } codec_specific;
};

struct DroidMediaCodecEncoderMetaDataAlt {
    DroidMediaCodecMetaDataAlt parent;
    int32_t color_format;
    int32_t bitrate;
    int32_t meta_data;
    int32_t stride;
    int32_t slice_height;
    int32_t max_input_size;
    int32_t bitrate_mode;
    union {
        DroidMediaCodecEncoderH264Settings h264;
    } codec_specific;
};

struct DroidMediaCodecData {
    DroidMediaData data;
    int64_t ts;
    int64_t decoding_ts;
    bool sync;
    bool codec_config;
};

struct DroidMediaCodecCallbacks {
    void (*signal_eos)(void *data);
    void (*error)(void *data, int err);
    int (*size_changed)(void *data, int32_t width, int32_t height);
};

struct DroidMediaCodecDataCallbacks {
    void (*data_available)(void *data, DroidMediaCodecData *encoded);
};

struct FrameCtx {
    uint8_t *buf;
};

void frameRef(void *) {}
void frameUnref(void *opaque) {
    auto *ctx = static_cast<FrameCtx *>(opaque);
    free(ctx->buf);
    delete ctx;
}

// --- Minimal H.264 SPS bit-level rewriter for frame_crop_bottom_offset ---
struct BitReader {
    const uint8_t *buf;
    size_t lenBits;
    size_t pos;
    uint32_t readBits(int n) {
        uint32_t v = 0;
        for (int i = 0; i < n && pos < lenBits; ++i, ++pos)
            v = (v << 1) | ((buf[pos >> 3] >> (7 - (pos & 7))) & 1u);
        return v;
    }
    uint32_t readUE() {
        int zeros = 0;
        while (pos < lenBits && readBits(1) == 0) ++zeros;
        if (zeros > 30) return 0;
        return ((1u << zeros) - 1u) + readBits(zeros);
    }
    int32_t readSE() {
        uint32_t u = readUE();
        return (u & 1u) ? (int32_t)((u + 1u) >> 1) : -(int32_t)(u >> 1);
    }
};

struct BitWriter {
    std::vector<uint8_t> out;
    int bitPos = 0;
    void writeBit(uint32_t b) {
        if ((bitPos & 7) == 0) out.push_back(0);
        if (b & 1u) out.back() |= (uint8_t)(1u << (7 - (bitPos & 7)));
        ++bitPos;
    }
    void writeBits(uint32_t v, int n) {
        for (int i = n - 1; i >= 0; --i) writeBit((v >> i) & 1u);
    }
    void writeUE(uint32_t v) {
        uint32_t code = v + 1u;
        int bits = 0;
        for (uint32_t t = code; t > 0; t >>= 1) ++bits;
        for (int i = 0; i < bits - 1; ++i) writeBit(0);
        writeBits(code, bits);
    }
};

bool rewriteSpsCropBottom(const uint8_t *nal, size_t nalLen, uint32_t cropBottomPixels,
                          std::vector<uint8_t> &outNal) {
    if (nalLen < 5 || (nal[0] & 0x1f) != 7) return false;
    // Strip emulation prevention bytes (00 00 03 -> 00 00)
    std::vector<uint8_t> rbsp;
    rbsp.reserve(nalLen);
    rbsp.push_back(nal[0]);
    for (size_t i = 1; i < nalLen; ++i) {
        if (i >= 2 && nal[i] == 0x03 && nal[i - 1] == 0x00 && nal[i - 2] == 0x00)
            continue;
        rbsp.push_back(nal[i]);
    }

    BitReader br{rbsp.data() + 1, (rbsp.size() - 1) * 8, 0};
    uint32_t profileIdc = br.readBits(8);
    br.readBits(8); // constraint flags
    br.readBits(8); // level_idc
    br.readUE();    // seq_parameter_set_id
    if (profileIdc == 100 || profileIdc == 110 || profileIdc == 122 || profileIdc == 244 ||
        profileIdc == 44 || profileIdc == 83 || profileIdc == 86 || profileIdc == 118 ||
        profileIdc == 128 || profileIdc == 138 || profileIdc == 139 || profileIdc == 134) {
        return false; // Only Baseline/Main expected from our HW encoder
    }
    br.readUE(); // log2_max_frame_num_minus4
    uint32_t pocType = br.readUE();
    if (pocType == 0) {
        br.readUE();
    } else if (pocType == 1) {
        br.readBits(1);
        br.readSE();
        br.readSE();
        uint32_t n = br.readUE();
        for (uint32_t i = 0; i < n; ++i) br.readSE();
    }
    br.readUE();    // max_num_ref_frames
    br.readBits(1); // gaps_in_frame_num_value_allowed_flag
    br.readUE();    // pic_width_in_mbs_minus1
    br.readUE();    // pic_height_in_map_units_minus1
    uint32_t frameMbsOnly = br.readBits(1);
    if (!frameMbsOnly) br.readBits(1); // mb_adaptive_frame_field_flag
    br.readBits(1); // direct_8x8_inference_flag

    size_t cropFlagBit = br.pos;
    uint32_t oldCrop = br.readBits(1);
    uint32_t cl = 0, cr = 0, ct = 0, cb = 0;
    if (oldCrop) {
        cl = br.readUE();
        cr = br.readUE();
        ct = br.readUE();
        cb = br.readUE();
    }
    size_t afterCropBit = br.pos;
    if (afterCropBit > br.lenBits) return false;

    // 4:2:0 progressive: CropUnitY = 2 * (2 - frameMbsOnly)
    uint32_t unitY = frameMbsOnly ? 2u : 4u;
    uint32_t newBottom = cropBottomPixels / unitY;
    if (oldCrop && cb == newBottom) return false;

    BitWriter bw;
    // Copy header + bits before frame_cropping_flag
    BitReader copyBr{rbsp.data() + 1, (rbsp.size() - 1) * 8, 0};
    for (size_t i = 0; i < cropFlagBit; ++i) bw.writeBit(copyBr.readBits(1));
    // Write new cropping
    bw.writeBit(1);
    bw.writeUE(cl);
    bw.writeUE(cr);
    bw.writeUE(ct);
    bw.writeUE(newBottom);
    // Copy remaining bits (VUI + rbsp_trailing_bits) up to last '1' bit
    size_t lastOne = br.lenBits;
    while (lastOne > afterCropBit) {
        --lastOne;
        uint8_t bit = (rbsp[1 + (lastOne >> 3)] >> (7 - (lastOne & 7))) & 1u;
        if (bit) break;
    }
    copyBr.pos = afterCropBit;
    for (size_t i = afterCropBit; i <= lastOne; ++i) bw.writeBit(copyBr.readBits(1));
    while ((bw.bitPos & 7) != 0) bw.writeBit(0);

    // Re-insert emulation prevention bytes
    outNal.clear();
    outNal.reserve(bw.out.size() + 8);
    outNal.push_back(nal[0]);
    int zeros = 0;
    for (uint8_t b : bw.out) {
        if (zeros == 2 && b <= 0x03) {
            outNal.push_back(0x03);
            zeros = 0;
        }
        outNal.push_back(b);
        zeros = (b == 0x00) ? (zeros + 1) : 0;
    }
    return true;
}

bool rewriteAnnexBSps(const uint8_t *data, size_t size, uint32_t cropBottomPixels,
                      std::vector<uint8_t> &out) {
    // Quick scan for SPS NAL (00 00 01 67 or 00 00 00 01 67)
    bool hasSps = false;
    for (size_t i = 0; i + 4 < size; ++i) {
        if (data[i] == 0 && data[i + 1] == 0 &&
            ((data[i + 2] == 1 && (data[i + 3] & 0x1f) == 7) ||
             (data[i + 2] == 0 && data[i + 3] == 1 && (data[i + 4] & 0x1f) == 7))) {
            hasSps = true;
            break;
        }
    }
    if (!hasSps) return false;

    out.clear();
    out.reserve(size + 16);
    size_t pos = 0;
    while (pos < size) {
        size_t scStart = pos;
        int scLen = 0;
        while (scStart + 3 <= size) {
            if (data[scStart] == 0 && data[scStart + 1] == 0) {
                if (data[scStart + 2] == 1) { scLen = 3; break; }
                if (scStart + 4 <= size && data[scStart + 2] == 0 && data[scStart + 3] == 1) {
                    scLen = 4; break;
                }
            }
            ++scStart;
        }
        if (scLen == 0) {
            out.insert(out.end(), data + pos, data + size);
            break;
        }
        if (scStart > pos) out.insert(out.end(), data + pos, data + scStart);
        size_t nalStart = scStart + scLen;
        size_t nalEnd = nalStart;
        while (nalEnd + 3 <= size) {
            if (data[nalEnd] == 0 && data[nalEnd + 1] == 0 &&
                (data[nalEnd + 2] == 1 ||
                 (nalEnd + 4 <= size && data[nalEnd + 2] == 0 && data[nalEnd + 3] == 1)))
                break;
            ++nalEnd;
        }
        if (nalEnd + 3 > size) nalEnd = size;

        out.insert(out.end(), data + scStart, data + nalStart);
        std::vector<uint8_t> patched;
        if (nalEnd > nalStart && (data[nalStart] & 0x1f) == 7 &&
            rewriteSpsCropBottom(data + nalStart, nalEnd - nalStart, cropBottomPixels, patched)) {
            out.insert(out.end(), patched.begin(), patched.end());
        } else {
            out.insert(out.end(), data + nalStart, data + nalEnd);
        }
        pos = nalEnd;
    }
    return true;
}

} // namespace

void DroidMediaEncoder::onDataAvailable(void *opaque, void *encodedPtr) {
    auto *self = static_cast<DroidMediaEncoder *>(opaque);
    auto *encoded = static_cast<DroidMediaCodecData *>(encodedPtr);
    if (self && self->m_cb && encoded && encoded->data.data && encoded->data.size > 0) {
        const uint8_t *ptr = static_cast<const uint8_t *>(encoded->data.data);
        size_t sz = static_cast<size_t>(encoded->data.size);
        if (self->m_sliceHeight > self->m_height) {
            std::vector<uint8_t> patched;
            if (rewriteAnnexBSps(ptr, sz, (uint32_t)(self->m_sliceHeight - self->m_height), patched)) {
                self->m_cb(patched.data(), patched.size(), encoded->sync);
                return;
            }
        }
        self->m_cb(ptr, sz, encoded->sync);
    }
}

void DroidMediaEncoder::onError(void *, int err) {
    fprintf(stderr, "droidmedia-enc: codec error %d\n", err);
}

void DroidMediaEncoder::onEos(void *) {}

int DroidMediaEncoder::onSizeChanged(void *, int32_t, int32_t) { return 0; }

bool DroidMediaEncoder::loadLibrary() {
    if (m_droid) return true;

    const char *candidates[] = {
        "libgstdroid-1.0.so.0",
        "/usr/lib64/libgstdroid-1.0.so.0",
        "/usr/lib/libgstdroid-1.0.so.0",
    };
    for (const char *path : candidates) {
        m_droid = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
        if (m_droid) break;
    }
    if (!m_droid) {
        m_error = "cannot dlopen libgstdroid-1.0.so.0";
        return false;
    }

    auto sym = [&](const char *name) { return dlsym(m_droid, name); };
    m_init = reinterpret_cast<bool (*)(void)>(sym("droid_media_init"));
    m_create_encoder = reinterpret_cast<void *(*)(void *)>(sym("droid_media_codec_create_encoder"));
    m_start = reinterpret_cast<bool (*)(void *)>(sym("droid_media_codec_start"));
    m_stop = reinterpret_cast<void (*)(void *)>(sym("droid_media_codec_stop"));
    m_destroy = reinterpret_cast<void (*)(void *)>(sym("droid_media_codec_destroy"));
    m_queue = reinterpret_cast<void (*)(void *, void *, void *)>(sym("droid_media_codec_queue"));
    m_set_callbacks = reinterpret_cast<void (*)(void *, void *, void *)>(sym("droid_media_codec_set_callbacks"));
    m_set_data_callbacks = reinterpret_cast<void (*)(void *, void *, void *)>(sym("droid_media_codec_set_data_callbacks"));
    m_get_color_formats = reinterpret_cast<unsigned int (*)(void *, int, uint32_t *, unsigned int)>(
        sym("droid_media_codec_get_supported_color_formats"));

    if (!m_init || !m_create_encoder || !m_start || !m_stop || !m_destroy ||
        !m_queue || !m_set_callbacks || !m_set_data_callbacks) {
        m_error = "missing required droid_media_* symbols";
        return false;
    }
    if (!m_init()) {
        m_error = "droid_media_init() failed";
        return false;
    }
    return true;
}

bool DroidMediaEncoder::startCodec() {
    m_sliceHeight = m_height;
    const char *mimeType = m_hevc ? "video/hevc" : "video/avc";
    int32_t level = (m_fps > 30 || (m_width * m_height > 1280 * 720))
        ? kOmxAvcLevel42 : kOmxAvcLevel31;

    // Prefer NV12 (semi-planar, most common on Qualcomm/MediaTek HW encoders)
    int32_t colorFmt = kOmxColorFormatYUV420SemiPlanar;
    m_nv12 = true;

    if (m_get_color_formats) {
        DroidMediaCodecMetaDataAlt probe;
        memset(&probe, 0, sizeof(probe));
        probe.type = mimeType;
        probe.width = m_width;
        probe.height = m_height;
        probe.fps = m_fps;
        probe.flags = kCodecHwOnly;
        uint32_t formats[32] = {};
        unsigned int n = m_get_color_formats(&probe, 1, formats, 32);
        bool hasNV12 = false, hasI420 = false;
        for (unsigned int i = 0; i < n; ++i) {
            if ((int32_t)formats[i] == kOmxColorFormatYUV420SemiPlanar) hasNV12 = true;
            if ((int32_t)formats[i] == kOmxColorFormatYUV420Planar) hasI420 = true;
        }
        if (!hasNV12 && hasI420) {
            colorFmt = kOmxColorFormatYUV420Planar;
            m_nv12 = false;
        }
        fprintf(stderr, "droidmedia-enc: reported %u color formats (NV12=%d I420=%d), using %s\n",
                n, hasNV12, hasI420, m_nv12 ? "NV12" : "I420");
    }

    // Try modern (>= 0.20260819) Alt layout first, then legacy layout.
    const int32_t modes[] = { kBitrateModeCbr, kBitrateModeVbr };
    for (int32_t mode : modes) {
        DroidMediaCodecEncoderMetaDataAlt meta;
        memset(&meta, 0, sizeof(meta));
        meta.parent.type = mimeType;
        meta.parent.width = m_width;
        meta.parent.height = m_height;
        meta.parent.fps = m_fps;
        meta.parent.flags = kCodecHwOnly;
        meta.parent.stride = m_width;
        meta.parent.slice_height = m_sliceHeight;
        meta.color_format = colorFmt;
        meta.bitrate = m_bitrate;
        meta.meta_data = 0;
        meta.stride = m_width;
        meta.slice_height = m_sliceHeight;
        meta.max_input_size = m_width * m_sliceHeight * 3 / 2;
        meta.bitrate_mode = mode;
        if (!m_hevc) {
            meta.codec_specific.h264.profile = kOmxAvcProfileBaseline;
            meta.codec_specific.h264.level = level;
            meta.codec_specific.h264.prepend_header_to_sync_frames = 1;
        }

        m_codec = m_create_encoder(&meta);
        if (m_codec) {
            fprintf(stderr, "droidmedia-enc: created HW encoder (%s, alt ABI, mode=%d)\n",
                    mimeType, mode);
            break;
        }
    }

    if (!m_codec) {
        int32_t codedH = (m_height + 31) & ~31;
        DroidMediaCodecEncoderMetaData legacy;
        memset(&legacy, 0, sizeof(legacy));
        legacy.parent.type = mimeType;
        legacy.parent.width = m_width;
        legacy.parent.height = codedH;
        legacy.parent.fps = m_fps;
        legacy.parent.flags = kCodecHwOnly;
        legacy.color_format = colorFmt;
        legacy.bitrate = m_bitrate;
        legacy.meta_data = 0;
        legacy.stride = m_width;
        legacy.slice_height = codedH;
        legacy.max_input_size = m_width * codedH * 3 / 2;
        legacy.bitrate_mode = kBitrateModeVbr;
        legacy.codec_specific.h264.profile = kOmxAvcProfileBaseline;
        legacy.codec_specific.h264.level = level;
        legacy.codec_specific.h264.prepend_header_to_sync_frames = 1;

        m_codec = m_create_encoder(&legacy);
        if (m_codec) {
            m_sliceHeight = codedH;
            fprintf(stderr, "droidmedia-enc: created HW encoder (legacy ABI, coded_h=%d crop_bottom=%d, level=0x%x)\n",
                    codedH, codedH - m_height, level);
        }
    }

    if (!m_codec) {
        m_error = "droid_media_codec_create_encoder failed";
        return false;
    }

    static DroidMediaCodecCallbacks ccb = { onEos, onError, onSizeChanged };
    m_set_callbacks(m_codec, &ccb, this);

    static DroidMediaCodecDataCallbacks dcb = {
        reinterpret_cast<void (*)(void *, DroidMediaCodecData *)>(onDataAvailable)
    };
    m_set_data_callbacks(m_codec, &dcb, this);

    if (!m_start(m_codec)) {
        m_error = "droid_media_codec_start failed";
        m_destroy(m_codec);
        m_codec = nullptr;
        return false;
    }
    return true;
}

void DroidMediaEncoder::stopCodec() {
    if (m_codec) {
        m_stop(m_codec);
        m_destroy(m_codec);
        m_codec = nullptr;
    }
}

bool DroidMediaEncoder::init(int width, int height, int fps, int bitrate, const OutputCallback &cb, bool useHevc) {
    std::lock_guard<std::mutex> lk(m_mtx);
    m_width = width;
    m_height = height;
    m_fps = fps;
    m_bitrate = bitrate;
    m_cb = cb;
    m_hevc = useHevc;
    m_frameIndex = 0;

    if (!loadLibrary()) return false;
    return startCodec();
}

bool DroidMediaEncoder::encode(const uint8_t *yuv, size_t size, bool forceIdr) {
    uint8_t *copy = static_cast<uint8_t *>(malloc(size));
    if (!copy) {
        m_error = "malloc failed";
        return false;
    }
    memcpy(copy, yuv, size);
    return encodeOwned(copy, size, forceIdr);
}

bool DroidMediaEncoder::encodeOwned(uint8_t *yuv, size_t size, bool forceIdr) {
    std::lock_guard<std::mutex> lk(m_mtx);
    if (forceIdr && m_codec) {
        stopCodec();
        if (!startCodec()) {
            free(yuv);
            return false;
        }
    }
    if (!m_codec) {
        free(yuv);
        m_error = "codec not initialized";
        return false;
    }

    auto *ctx = new FrameCtx{yuv};
    DroidMediaCodecData data;
    memset(&data, 0, sizeof(data));
    data.data.data = yuv;
    data.data.size = static_cast<ssize_t>(size);
    data.ts = (m_frameIndex++ * 1000000LL) / (m_fps > 0 ? m_fps : 30);
    data.sync = false;

    DroidMediaBufferCallbacks cb{frameRef, frameUnref, ctx};
    m_queue(m_codec, &data, &cb);
    return true;
}

void DroidMediaEncoder::stop() {
    std::lock_guard<std::mutex> lk(m_mtx);
    stopCodec();
}

} // namespace imira
