/*
 * sailplay-hal-call-audio.c
 *
 * Bidirectional cellular voice call audio bridge using Android Audio HAL
 * (libhardware.so.2 -> audio.hidl_compat -> android.hardware.audio AIDL).
 *
 * - Downlink (stdout): opens AUDIO_DEVICE_IN_VOICE_CALL (VOICE_DOWNLINK)
 *   at the requested sample rate (default 16000 Hz mono S16_LE).
 * - Uplink (stdin): opens AUDIO_DEVICE_OUT_TELEPHONY_TX with
 *   AUDIO_OUTPUT_FLAG_INCALL_MUSIC at 48000 Hz stereo S16_LE, upsampling
 *   mono stdin PCM into the cellular modem uplink path.
 */
#define _DEFAULT_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define AUDIO_FORMAT_PCM_16_BIT         0x1U
#define AUDIO_CHANNEL_OUT_STEREO        0x3U
#define AUDIO_CHANNEL_IN_MONO           0x10U
#define AUDIO_DEVICE_IN_VOICE_CALL      0x80000040U
#define AUDIO_DEVICE_OUT_TELEPHONY_TX   0x10000U
#define AUDIO_OUTPUT_FLAG_INCALL_MUSIC  0x10000U
#define AUDIO_SOURCE_VOICE_DOWNLINK     3U
#define AUDIO_SOURCE_VOICE_CALL         4U

struct hw_module_t;
struct hw_device_t;
struct audio_stream;
struct audio_stream_out;
struct audio_stream_in;

struct hw_module_methods_t {
    int (*open)(const struct hw_module_t *module, const char *id, struct hw_device_t **device);
};

struct hw_module_t {
    uint32_t tag;
    uint16_t module_api_version;
    uint16_t hal_api_version;
    const char *id;
    const char *name;
    const char *author;
    struct hw_module_methods_t *methods;
    void *dso;
    uint64_t reserved[32 - 7];
};

struct hw_device_t {
    uint32_t tag;
    uint32_t version;
    struct hw_module_t *module;
    uint64_t reserved[12];
    int (*close)(struct hw_device_t *device);
};

struct audio_offload_info {
    uint16_t version;
    uint16_t size;
    uint32_t sample_rate;
    uint32_t channel_mask;
    uint32_t format;
    int32_t stream_type;
    uint32_t bit_rate;
    int64_t duration_us;
    bool has_video;
    bool is_streaming;
    uint32_t bit_width;
    uint32_t offload_buffer_size;
    int32_t usage;
    int32_t encapsulation_mode;
    int32_t content_id;
    int32_t sync_id;
};

struct audio_config_buf {
    uint32_t sample_rate;
    uint32_t channel_mask;
    uint32_t format;
    struct audio_offload_info offload_info;
    uint32_t frame_count;
};

struct audio_stream {
    uint32_t (*get_sample_rate)(const struct audio_stream *stream);
    int (*set_sample_rate)(struct audio_stream *stream, uint32_t rate);
    size_t (*get_buffer_size)(const struct audio_stream *stream);
    uint32_t (*get_channels)(const struct audio_stream *stream);
    uint32_t (*get_format)(const struct audio_stream *stream);
    int (*set_format)(struct audio_stream *stream, uint32_t format);
    int (*standby)(struct audio_stream *stream);
    int (*dump)(const struct audio_stream *stream, int fd);
    uint32_t (*get_device)(const struct audio_stream *stream);
    int (*set_device)(struct audio_stream *stream, uint32_t device);
    int (*set_parameters)(struct audio_stream *stream, const char *kv_pairs);
    char *(*get_parameters)(const struct audio_stream *stream, const char *keys);
    int (*add_audio_effect)(const struct audio_stream *stream, void *effect);
    int (*remove_audio_effect)(const struct audio_stream *stream, void *effect);
};

struct audio_stream_in {
    struct audio_stream common;
    int (*set_gain)(struct audio_stream_in *stream, float gain);
    ssize_t (*read)(struct audio_stream_in *stream, void *buffer, size_t bytes);
    uint32_t (*get_input_frames_lost)(struct audio_stream_in *stream);
};

struct audio_stream_out {
    struct audio_stream common;
    uint32_t (*get_latency)(const struct audio_stream_out *stream);
    int (*set_volume)(struct audio_stream_out *stream, float left, float right);
    ssize_t (*write)(struct audio_stream_out *stream, const void *buffer, size_t bytes);
    int (*get_render_position)(const struct audio_stream_out *stream, uint32_t *dsp_frames);
};

struct audio_hw_device {
    struct hw_device_t common;
    uint32_t (*get_supported_devices)(const struct audio_hw_device *dev);
    int (*init_check)(const struct audio_hw_device *dev);
    int (*set_voice_volume)(struct audio_hw_device *dev, float volume);
    int (*set_master_volume)(struct audio_hw_device *dev, float volume);
    int (*get_master_volume)(struct audio_hw_device *dev, float *volume);
    int (*set_mode)(struct audio_hw_device *dev, int mode);
    int (*set_mic_mute)(struct audio_hw_device *dev, bool state);
    int (*get_mic_mute)(const struct audio_hw_device *dev, bool *state);
    int (*set_parameters)(struct audio_hw_device *dev, const char *kv_pairs);
    char *(*get_parameters)(const struct audio_hw_device *dev, const char *keys);
    size_t (*get_input_buffer_size)(const struct audio_hw_device *dev, const struct audio_config_buf *config);
    int (*open_output_stream)(struct audio_hw_device *dev, int32_t handle, uint32_t devices,
                              uint32_t flags, struct audio_config_buf *config,
                              struct audio_stream_out **stream_out, const char *address);
    void (*close_output_stream)(struct audio_hw_device *dev, struct audio_stream_out *stream_out);
    int (*open_input_stream)(struct audio_hw_device *dev, int32_t handle, uint32_t devices,
                             struct audio_config_buf *config, struct audio_stream_in **stream_in,
                             uint32_t flags, const char *address, uint32_t source);
    void (*close_input_stream)(struct audio_hw_device *dev, struct audio_stream_in *stream_in);
};

typedef int (*hw_get_module_by_class_fn)(const char *, const char *, const struct hw_module_t **);

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static uint64_t mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
}

static void init_cfg(struct audio_config_buf *cfg, uint32_t sr, uint32_t ch) {
    memset(cfg, 0, sizeof(*cfg));
    cfg->sample_rate = sr;
    cfg->channel_mask = ch;
    cfg->format = AUDIO_FORMAT_PCM_16_BIT;
    cfg->offload_info.version = 0x0102;
    cfg->offload_info.size = sizeof(struct audio_offload_info);
    cfg->offload_info.stream_type = -1;
}

static int write_all(int fd, const uint8_t *buf, size_t len) {
    size_t off = 0;
    while (off < len && !g_stop) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        off += (size_t)n;
    }
    return off == len ? 0 : -1;
}

static int16_t peak_s16(const int16_t *samples, size_t count) {
    int32_t pk = 0;
    for (size_t i = 0; i < count; i++) {
        int32_t v = samples[i];
        if (v < 0) v = -v;
        if (v > pk) pk = v;
    }
    return (int16_t)(pk > 32767 ? 32767 : pk);
}

struct uplink_ctx {
    struct audio_stream_out *out;
    uint32_t in_rate;
    uint32_t out_rate;
};

static void *uplink_worker(void *arg) {
    struct uplink_ctx *ctx = (struct uplink_ctx *)arg;
    uint32_t ratio = ctx->out_rate / ctx->in_rate;
    if (ratio < 1) ratio = 1;
    const size_t in_samples_max = 1024;
    int16_t in_buf[1024];
    int16_t *out_buf = (int16_t *)malloc(in_samples_max * ratio * 2 * sizeof(int16_t));
    if (!out_buf) return NULL;

    int16_t prev = 0;
    uint8_t rem[2];
    size_t rem_len = 0;
    uint64_t writes = 0, total_bytes = 0;
    int16_t win_peak = 0;
    uint64_t last_log = mono_ms();

    while (!g_stop) {
        struct pollfd pfd = { .fd = STDIN_FILENO, .events = POLLIN, .revents = 0 };
        int pr = poll(&pfd, 1, 200);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        if (!(pfd.revents & POLLIN)) {
            if (pfd.revents & (POLLHUP | POLLERR | POLLNVAL)) break;
            continue;
        }

        uint8_t raw[2048];
        if (rem_len > 0) memcpy(raw, rem, rem_len);
        ssize_t n = read(STDIN_FILENO, raw + rem_len, sizeof(raw) - rem_len);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        size_t total = rem_len + (size_t)n;
        rem_len = total & 1U;
        if (rem_len) rem[0] = raw[total - 1];
        size_t samples = total / 2;
        if (samples == 0) continue;

        size_t pos = 0;
        while (pos < samples && !g_stop) {
            size_t take = samples - pos;
            if (take > in_samples_max) take = in_samples_max;
            memcpy(in_buf, raw + pos * 2, take * 2);
            pos += take;

            int16_t pk = peak_s16(in_buf, take);
            if (pk > win_peak) win_peak = pk;

            size_t o = 0;
            for (size_t i = 0; i < take; i++) {
                int32_t cur = in_buf[i];
                for (uint32_t j = 1; j <= ratio; j++) {
                    int16_t s = (int16_t)((prev * (int32_t)(ratio - j) + cur * (int32_t)j) / (int32_t)ratio);
                    out_buf[o++] = s;
                    out_buf[o++] = s;
                }
                prev = (int16_t)cur;
            }
            ssize_t wr = ctx->out->write(ctx->out, out_buf, o * sizeof(int16_t));
            if (wr > 0) {
                writes++;
                total_bytes += (uint64_t)wr;
            }
        }
        uint64_t now = mono_ms();
        if (now - last_log >= 5000) {
            fprintf(stderr, "HAL uplink writes=%llu bytes=%llu peak=%d\n",
                    (unsigned long long)writes, (unsigned long long)total_bytes, (int)win_peak);
            fflush(stderr);
            win_peak = 0;
            last_log = now;
        }
    }

    free(out_buf);
    return NULL;
}

int main(int argc, char **argv) {
    uint32_t rate = 16000;
    int self_test = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--rate") == 0 && i + 1 < argc) {
            int parsed = atoi(argv[++i]);
            rate = (parsed >= 8000 && parsed <= 48000) ? (uint32_t)parsed : 16000;
        } else if (strcmp(argv[i], "--channels") == 0 && i + 1 < argc) {
            i++; /* mono telephony */
        } else if (strcmp(argv[i], "--self-test") == 0) {
            self_test = 1;
        }
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    void *lib = dlopen("/usr/lib64/libhardware.so.2", RTLD_NOW);
    if (!lib) {
        fprintf(stderr, "HAL call audio: dlopen libhardware.so.2 failed: %s\n", dlerror());
        return 1;
    }
    hw_get_module_by_class_fn get_mod = (hw_get_module_by_class_fn)dlsym(lib, "hw_get_module_by_class");
    const struct hw_module_t *mod = NULL;
    int rc = get_mod ? get_mod("audio", "primary", &mod) : -1;
    if (rc != 0 || !mod) {
        fprintf(stderr, "HAL call audio: hw_get_module_by_class failed rc=%d\n", rc);
        return 1;
    }
    struct hw_device_t *hwdev = NULL;
    rc = mod->methods->open(mod, "audio_hw_if", &hwdev);
    if (rc != 0 || !hwdev) {
        fprintf(stderr, "HAL call audio: open(audio_hw_if) failed rc=%d\n", rc);
        return 1;
    }
    struct audio_hw_device *dev = (struct audio_hw_device *)hwdev;
    int ic = dev->init_check ? dev->init_check(dev) : 0;
    fprintf(stderr, "HAL call audio: opened version=0x%x init_check=%d\n", hwdev->version, ic);
    fflush(stderr);

    struct audio_config_buf in_cfg;
    init_cfg(&in_cfg, rate, AUDIO_CHANNEL_IN_MONO);
    struct audio_stream_in *in_stream = NULL;
    rc = dev->open_input_stream(dev, 9101, AUDIO_DEVICE_IN_VOICE_CALL,
                                &in_cfg, &in_stream, 0, "", AUDIO_SOURCE_VOICE_DOWNLINK);
    if (rc != 0 || !in_stream) {
        init_cfg(&in_cfg, rate, AUDIO_CHANNEL_IN_MONO);
        rc = dev->open_input_stream(dev, 9101, AUDIO_DEVICE_IN_VOICE_CALL,
                                    &in_cfg, &in_stream, 0, "", AUDIO_SOURCE_VOICE_CALL);
    }
    if (rc != 0 || !in_stream) {
        fprintf(stderr, "HAL call audio: open_input_stream(VOICE_CALL) failed rc=%d\n", rc);
        hwdev->close(hwdev);
        return 1;
    }
    size_t in_buf_size = in_stream->common.get_buffer_size
                         ? in_stream->common.get_buffer_size(&in_stream->common)
                         : 640;
    if (in_buf_size < 320 || in_buf_size > 16384) in_buf_size = 640;
    fprintf(stderr, "HAL downlink ready sr=%u ch=0x%x buf=%zu\n",
            in_cfg.sample_rate, in_cfg.channel_mask, in_buf_size);

    struct audio_config_buf out_cfg;
    init_cfg(&out_cfg, 48000, AUDIO_CHANNEL_OUT_STEREO);
    struct audio_stream_out *out_stream = NULL;
    int out_rc = dev->open_output_stream(dev, 9102, AUDIO_DEVICE_OUT_TELEPHONY_TX,
                                         AUDIO_OUTPUT_FLAG_INCALL_MUSIC,
                                         &out_cfg, &out_stream, "");
    if (out_rc == 0 && out_stream) {
        fprintf(stderr, "HAL uplink ready sr=%u ch=0x%x\n", out_cfg.sample_rate, out_cfg.channel_mask);
    } else {
        fprintf(stderr, "HAL uplink unavailable rc=%d (downlink will still run)\n", out_rc);
        out_stream = NULL;
    }
    fflush(stderr);

    if (self_test) {
        fprintf(stderr, "HAL self-test OK\n");
        if (out_stream) dev->close_output_stream(dev, out_stream);
        dev->close_input_stream(dev, in_stream);
        hwdev->close(hwdev);
        return 0;
    }

    pthread_t ul_tid;
    int ul_started = 0;
    struct uplink_ctx ul_ctx = { .out = out_stream, .in_rate = rate, .out_rate = out_cfg.sample_rate ? out_cfg.sample_rate : 48000 };
    if (out_stream) {
        if (pthread_create(&ul_tid, NULL, uplink_worker, &ul_ctx) == 0) {
            ul_started = 1;
        }
    }

    uint8_t *dl_buf = (uint8_t *)malloc(in_buf_size);
    uint64_t reads = 0, total_bytes = 0;
    int16_t win_raw_peak = 0, win_out_peak = 0;
    float dl_gain = 16.0f;
    const float target_peak = 22000.0f;
    const float max_gain = 28.0f;
    const float min_gain = 1.0f;
    const int16_t noise_floor = 64;
    uint64_t last_log = mono_ms();
    while (!g_stop && dl_buf) {
        ssize_t n = in_stream->read(in_stream, dl_buf, in_buf_size);
        if (n < 0) {
            fprintf(stderr, "HAL downlink read err=%zd\n", n);
            fflush(stderr);
            usleep(20000);
            continue;
        }
        if (n == 0) continue;
        reads++;
        total_bytes += (uint64_t)n;
        int16_t *samples = (int16_t *)dl_buf;
        size_t scount = (size_t)n / 2;
        int16_t raw_pk = peak_s16(samples, scount);
        if (raw_pk > win_raw_peak) win_raw_peak = raw_pk;

        if (raw_pk >= noise_floor) {
            float desired = target_peak / (float)raw_pk;
            if (desired > max_gain) desired = max_gain;
            if (desired < min_gain) desired = min_gain;
            if ((float)raw_pk * dl_gain > 30000.0f) {
                dl_gain = 28000.0f / (float)raw_pk;
                if (dl_gain < min_gain) dl_gain = min_gain;
            } else if (desired < dl_gain) {
                dl_gain += (desired - dl_gain) * 0.4f;
            } else {
                dl_gain += (desired - dl_gain) * 0.15f;
            }
        }
        int16_t out_pk = 0;
        for (size_t i = 0; i < scount; i++) {
            float v = (float)samples[i] * dl_gain;
            if (v > 32767.0f) v = 32767.0f;
            else if (v < -32768.0f) v = -32768.0f;
            int16_t s = (int16_t)v;
            samples[i] = s;
            int16_t a = s == -32768 ? 32767 : (s < 0 ? -s : s);
            if (a > out_pk) out_pk = a;
        }
        if (out_pk > win_out_peak) win_out_peak = out_pk;
        if (write_all(STDOUT_FILENO, dl_buf, (size_t)n) != 0) break;

        uint64_t now = mono_ms();
        if (now - last_log >= 5000) {
            fprintf(stderr, "HAL downlink reads=%llu bytes=%llu raw_peak=%d out_peak=%d gain=%.1f\n",
                    (unsigned long long)reads, (unsigned long long)total_bytes,
                    (int)win_raw_peak, (int)win_out_peak, (double)dl_gain);
            fflush(stderr);
            win_raw_peak = 0;
            win_out_peak = 0;
            last_log = now;
        }
    }

    g_stop = 1;
    free(dl_buf);
    if (ul_started) pthread_join(ul_tid, NULL);
    if (out_stream) {
        if (out_stream->common.standby) out_stream->common.standby(&out_stream->common);
        dev->close_output_stream(dev, out_stream);
    }
    if (in_stream) {
        if (in_stream->common.standby) in_stream->common.standby(&in_stream->common);
        dev->close_input_stream(dev, in_stream);
    }
    hwdev->close(hwdev);
    fprintf(stderr, "HAL call audio stopped cleanly\n");
    fflush(stderr);
    return 0;
}
