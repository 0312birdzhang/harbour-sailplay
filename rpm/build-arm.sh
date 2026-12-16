#!/bin/bash
# Cross-build every ARM binary the RPM ships. Run INSIDE the SailfishOS SDK:
#
#   sudo ./sdk-chroot -u <sdkuser> sb2 -t SailfishOS-latest-aarch64 \
#       bash /path/to/harbour-sailplay/rpm/build-arm.sh
#
# Outputs land in rpm/payload/ (git-ignored); rpm/make-rpm.sh packs them.
# x264 is built as a static PIC lib with AArch64 NEON assembly enabled
# and linked into sailplay-capture, so the RPM carries no x264 runtime
# dependency — the SDK target repos have no x264 package.
set -e
ROOT=$(cd -- "$(dirname -- "$0")/.." && pwd)
REPO=$ROOT/display-source
PAYLOAD=$ROOT/rpm/payload
mkdir -p "$PAYLOAD"

# --- x264 static (aarch64) --------------------------------------------------
X264_SRC=$HOME/sailplay-x264-simd-src
X264_OUT=$HOME/sailplay-x264-simd-aarch64
if [ ! -f "$X264_OUT/libx264.a" ]; then
    rm -rf "$X264_SRC"
    mkdir -p "$X264_SRC" "$X264_OUT"
    tar xzf "$HOME/x264.tar.gz" -C "$X264_SRC" --strip-components=1
    cd "$X264_SRC"
    ./configure --prefix="$X264_OUT" --enable-static --enable-pic \
        --disable-cli --disable-opencl
    make -j"$(nproc)" libx264.a
    cp libx264.a x264.h x264_config.h "$X264_OUT"/
fi
ls -la "$X264_OUT/libx264.a"

# --- imira-comp (Qt5Compositor virtual 1920x720 screen) ---------------------
cd "$REPO/imira-patches"
CFLAGS=$(pkg-config --cflags Qt5Compositor Qt5Quick Qt5Gui Qt5Core Qt5Widgets)
LIBS=$(pkg-config --libs Qt5Compositor Qt5Quick Qt5Gui Qt5Core Qt5Widgets)
g++ -O2 -std=c++11 -fPIC $CFLAGS imira-comp.cpp $LIBS -lGLESv2 -lwayland-server -o "$PAYLOAD/imira-comp"
echo "imira-comp built"

# --- carui (Qt Quick launcher) ----------------------------------------------
cd "$REPO/carui"
rm -f Makefile carui
qmake carui.pro
make -j"$(nproc)"
cp carui "$PAYLOAD/carui"
mkdir -p "$PAYLOAD/translations"
for catalog in translations/*.ts; do
    lrelease "$catalog" -qm "$PAYLOAD/translations/$(basename "${catalog%.ts}").qm"
done
echo "carui built"

# --- system communication SDK adapters ------------------------------------
cd "$REPO/communication"
qmake communication.pro
make -j"$(nproc)"
cp sailplay-communication "$PAYLOAD/sailplay-communication"
gcc -O2 -Wall -Wextra launcher.c -o "$PAYLOAD/sailplay-communication-launcher"

# --- sailplay-hal-call-audio (HAL voice call downlink/uplink bridge) --------
cd "$REPO/hal-call-audio"
gcc -O2 -Wall -Wextra -pthread sailplay-hal-call-audio.c -ldl -o "$PAYLOAD/sailplay-hal-call-audio"
echo "sailplay-hal-call-audio built"

# --- sailplay-capture (shm capture + HW/x264 Annex-B encode) ----------------
# The wayland-scanner protocol .c must stay C: compiled by g++ its interface
# symbols get C++-mangled and recorder.cpp (which includes the extern "C"
# client header) cannot resolve them.
cd "$REPO/capture"
gcc -O2 -Iprotocol -c protocol/lipstick-recorder-protocol.c -o protocol.o
g++ -O2 -std=c++11 -pthread \
    -Isrc -Iprotocol -I"$X264_OUT" \
    sailplay-capture.cpp shmsource.cpp x264_encoder.cpp droidmedia_encoder.cpp \
    src/recorder.cpp src/convert.cpp \
    protocol.o \
    "$X264_OUT/libx264.a" \
    $(pkg-config --libs wayland-client) \
    -lm -ldl -o "$PAYLOAD/sailplay-capture"
rm -f protocol.o
echo "sailplay-capture built"

file "$PAYLOAD"/*
echo "BUILD_ALL_OK"
