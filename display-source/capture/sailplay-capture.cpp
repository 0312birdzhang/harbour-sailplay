/*
 * sailplay-capture — capture SailfishOS screen (lipstick-recorder), encode
 * H.264 with x264 and write Annex-B elementary stream to stdout/FIFO.
 */
#include "recorder.h"
#include "convert.h"
#include "shmsource.h"
#include "x264_encoder.h"
#include "droidmedia_encoder.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <csignal>
#include <string>
#include <thread>
#include <chrono>
#include <queue>
#include <vector>
#include <mutex>
#include <condition_variable>
#include <atomic>

using namespace imira;

static volatile sig_atomic_t g_running = 1;
static void onSig(int) { g_running = 0; }
static_assert(ATOMIC_BOOL_LOCK_FREE == 2, "signal flag must be lock-free");
static std::atomic<bool> g_forceIdr{false};
static void onKeyframe(int) { g_forceIdr.store(true, std::memory_order_relaxed); }

struct RawFrame {
    uint8_t *data;
    size_t size;
};

static std::queue<RawFrame> g_frames;
static std::mutex g_mtx;
static std::condition_variable g_cv;
static std::atomic<bool> g_quit{false};

int main(int argc, char **argv)
{
    int width = 1920, height = 720, fps = 30, bitrate = 4000000;
    int rotation = 0;
    const char *outPath = nullptr;
    const char *inputMode = "screen";
    const char *encoderMode = "x264";
    const char *codecMode = "h264";
    for (int i = 1; i < argc - 1; i++) {
        std::string a = argv[i];
        if (a == "--width") width = atoi(argv[++i]);
        else if (a == "--height") height = atoi(argv[++i]);
        else if (a == "--fps") fps = atoi(argv[++i]);
        else if (a == "--bitrate") bitrate = atoi(argv[++i]);
        else if (a == "--rotation") rotation = atoi(argv[++i]);
        else if (a == "--out") outPath = argv[++i];
        else if (a == "--input") inputMode = argv[++i];
        else if (a == "--encoder") encoderMode = argv[++i];
        else if (a == "--codec") codecMode = argv[++i];
    }
    if (fps <= 0) fps = 30;
    if (width <= 0 || height <= 0) {
        fprintf(stderr, "sailplay-capture: invalid dimensions %dx%d\n", width, height);
        return 1;
    }

    signal(SIGINT, onSig);
    signal(SIGTERM, onSig);
    signal(SIGUSR1, onKeyframe);
    // Writing to the video FIFO when no reader is attached (e.g. the car
    // disconnected between reconnects) must not kill us with SIGPIPE.
    signal(SIGPIPE, SIG_IGN);

    FILE *out = stdout;
    if (outPath && strcmp(outPath, "-") != 0) {
        out = fopen(outPath, "wb");
        if (!out) {
            fprintf(stderr, "sailplay-capture: cannot open %s\n", outPath);
            return 1;
        }
    }

    std::mutex outMtx;
    std::atomic<uint64_t> outFrames{0};
    std::atomic<uint64_t> outBytes{0};
    auto onEncoded = [&](const uint8_t *data, size_t size, bool idr) {
        (void)idr;
        std::lock_guard<std::mutex> lk(outMtx);
        if (fwrite(data, 1, size, out) != size || fflush(out) != 0) {
            clearerr(out);
            return;
        }
        outFrames.fetch_add(1, std::memory_order_relaxed);
        outBytes.fetch_add(size, std::memory_order_relaxed);
    };

    DroidMediaEncoder hwEnc;
    X264Encoder swEnc;
    bool useHw = false;
    bool useNV12 = false;
    const bool wantHevc = (strcmp(codecMode, "hevc") == 0);

    if (wantHevc || strcmp(encoderMode, "droidmedia") == 0 || strcmp(encoderMode, "auto") == 0) {
        if (hwEnc.init(width, height, fps, bitrate, onEncoded, wantHevc)) {
            useHw = true;
            useNV12 = hwEnc.wantsNV12();
            fprintf(stderr, "sailplay-capture: using droidmedia HW encoder (%s, %s)\n",
                    wantHevc ? "HEVC" : "H.264", useNV12 ? "NV12" : "I420");
        } else {
            fprintf(stderr, "sailplay-capture: droidmedia init failed (%s): %s\n",
                    wantHevc ? "HEVC" : "H.264", hwEnc.lastError().c_str());
            if (wantHevc || strcmp(encoderMode, "droidmedia") == 0) {
                if (out != stdout) fclose(out);
                return 1;
            }
            fprintf(stderr, "sailplay-capture: falling back to x264\n");
        }
    }

    if (!useHw) {
        if (!swEnc.init(width, height, fps, bitrate, onEncoded)) {
            fprintf(stderr, "sailplay-capture: x264 init failed: %s\n",
                    swEnc.lastError().c_str());
            if (out != stdout) fclose(out);
            return 1;
        }
        fprintf(stderr, "sailplay-capture: using x264 SW encoder (I420)\n");
    }

    FrameConverter conv;
    conv.configure(width, height, useNV12, useHw ? hwEnc.sliceHeight() : height);

    std::thread encThread([&]() {
        auto report = std::chrono::steady_clock::now();
        double encodeMs = 0;
        unsigned count = 0;
        while (!g_quit) {
            RawFrame f{nullptr, 0};
            {
                std::unique_lock<std::mutex> lk(g_mtx);
                g_cv.wait(lk, [] { return !g_frames.empty() || g_quit; });
                if (g_quit && g_frames.empty()) break;
                while (g_frames.size() > 1) {
                    free(g_frames.front().data);
                    g_frames.pop();
                }
                f = g_frames.front();
                g_frames.pop();
            }
            const auto before = std::chrono::steady_clock::now();
            bool forceIdr = g_forceIdr.exchange(false);
            bool ok = false;
            if (useHw) {
                ok = hwEnc.encodeOwned(f.data, f.size, forceIdr);
            } else {
                ok = swEnc.encode(f.data, f.size, forceIdr);
                free(f.data);
            }
            if (!ok)
                fprintf(stderr, "sailplay-capture: encode failed: %s\n",
                        (useHw ? hwEnc.lastError() : swEnc.lastError()).c_str());
            const auto now = std::chrono::steady_clock::now();
            encodeMs += std::chrono::duration<double, std::milli>(now - before).count();
            ++count;
            const double elapsed = std::chrono::duration<double>(now - report).count();
            if (elapsed >= 5) {
                fprintf(stderr, "capture stats: fps=%.1f encode_ms=%.1f\n", count / elapsed, encodeMs / count);
                report = now; count = 0; encodeMs = 0;
            }
        }
    });

    auto onFrame = [&](const uint8_t *pixels, int w, int h, int stride,
                       uint32_t drmFormat, int transform) {
        size_t sz = 0;
        uint8_t *frame = conv.convert(pixels, w, h, stride,
                                      transform == 2, rotation, &sz);
        if (frame) {
            {
                std::lock_guard<std::mutex> lk(g_mtx);
                while (!g_frames.empty()) {
                    free(g_frames.front().data);
                    g_frames.pop();
                }
                g_frames.push(RawFrame{frame, sz});
            }
            g_cv.notify_one();
        }
    };

    bool sourceOk = false;
    if (strcmp(inputMode, "test") == 0) {
        sourceOk = true;
        const int totalFrames = fps * 3;
        std::vector<uint8_t> rgba((size_t)width * height * 4, 0x40);
        const auto tStart = std::chrono::steady_clock::now();
        for (int n = 0; n < totalFrames && g_running; ++n) {
            // Moving vertical bar so encoder does real work each frame
            int barX = (n * 16) % width;
            for (int y = 0; y < height; ++y) {
                uint8_t *row = rgba.data() + (size_t)y * width * 4;
                for (int x = barX; x < barX + 64 && x < width; ++x) {
                    row[x * 4 + 0] = (uint8_t)((n * 7) & 0xff);
                    row[x * 4 + 1] = (uint8_t)((y * 3) & 0xff);
                    row[x * 4 + 2] = 0xc0;
                    row[x * 4 + 3] = 0xff;
                }
            }
            onFrame(rgba.data(), width, height, width * 4, 0, 0);
            auto next = tStart + std::chrono::microseconds((int64_t)(n + 1) * 1000000LL / fps);
            std::this_thread::sleep_until(next);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - tStart).count();
        fprintf(stderr, "test summary: fed=%d out_frames=%llu out_bytes=%llu wall=%.2fs\n",
                totalFrames,
                (unsigned long long)outFrames.load(),
                (unsigned long long)outBytes.load(),
                dt);
    } else if (strcmp(inputMode, "shm") == 0) {
        ShmFrameSource shmSrc;
        sourceOk = shmSrc.start(fps, onFrame);
        if (!sourceOk) {
            fprintf(stderr, "sailplay-capture: shm source start failed\n");
        } else {
            fprintf(stderr, "sailplay-capture: shm input mode\n");
            while (g_running)
                std::this_thread::sleep_for(std::chrono::milliseconds(400));
        }
        shmSrc.stop();
    } else {
        ScreenRecorder rec;
        sourceOk = rec.start(onFrame);
        if (!sourceOk) {
            fprintf(stderr, "sailplay-capture: recorder start failed\n");
        } else {
            fprintf(stderr, "sailplay-capture: streaming %dx%d@%d rot=%d -> %s\n",
                    width, height, fps, rotation, outPath ? outPath : "stdout");
            while (g_running) {
                rec.requestRepaint();
                std::this_thread::sleep_for(std::chrono::milliseconds(400));
            }
        }
        rec.stop();
    }

    if (!sourceOk) {
        g_quit = true;
        g_cv.notify_all();
        encThread.join();
        if (useHw) hwEnc.stop(); else swEnc.stop();
        if (out != stdout) fclose(out);
        return 1;
    }

    g_quit = true;
    g_cv.notify_all();
    encThread.join();
    if (useHw) hwEnc.stop(); else swEnc.stop();
    if (out != stdout) fclose(out);
    return 0;
}
