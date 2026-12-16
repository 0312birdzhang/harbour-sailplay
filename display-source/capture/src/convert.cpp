/*
 * harbour-imira — RGBA -> YUV420 conversion (BT.601 limited range),
 * nearest-neighbour scaling with letterbox and optional 90/270 degree
 * rotation (lipstick always delivers the native portrait framebuffer,
 * landscape content arrives rotated inside it). Plain C++; fast enough
 * for 720p30 on the Xperia 10 III.
 */
#include "convert.h"

#include <cstdlib>
#include <cstring>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

namespace imira {

void FrameConverter::configure(int dstWidth, int dstHeight, bool nv12, int sliceHeight)
{
    m_dw = dstWidth & ~1;
    m_dh = dstHeight & ~1;
    m_sliceH = (sliceHeight >= m_dh) ? (sliceHeight & ~1) : m_dh;
    m_nv12 = nv12;
    m_lastSrcW = m_lastSrcH = 0;
    m_lastRot = -1;
}

void FrameConverter::updateMaps(int srcW, int srcH, int rot)
{
    // Effective content size after rotation.
    int cw = (rot == 90 || rot == 270) ? srcH : srcW;
    int ch = (rot == 90 || rot == 270) ? srcW : srcH;
    int boxW = m_dw;
    int boxH = (int)((int64_t)m_dw * ch / cw);
    if (boxH > m_dh) {
        boxH = m_dh;
        boxW = (int)((int64_t)m_dh * cw / ch);
    }
    m_boxW = boxW & ~1;
    m_boxH = boxH & ~1;
    m_boxX = ((m_dw - m_boxW) / 2) & ~1;
    m_boxY = ((m_dh - m_boxH) / 2) & ~1;
    m_lastSrcW = srcW;
    m_lastSrcH = srcH;
    m_lastRot = rot;
}

uint8_t *FrameConverter::convert(const uint8_t *src, int srcW, int srcH,
                                 int srcStride, bool yInverted, int rotation,
                                 size_t *outSize)
{
    if (srcW != m_lastSrcW || srcH != m_lastSrcH || rotation != m_lastRot)
        updateMaps(srcW, srcH, rotation);

    const size_t ySize = (size_t)m_dw * m_sliceH;
    const size_t size = ySize * 3 / 2;
    uint8_t *dst = static_cast<uint8_t *>(malloc(size));
    if (!dst)
        return nullptr;

    uint8_t *dstY = dst;
    uint8_t *dstC = dst + ySize;                 // NV12: interleaved UV
    uint8_t *dstU = dst + ySize;                 // I420: U then V
    uint8_t *dstV = dst + ySize + ySize / 4;

#if defined(__aarch64__)
    // Projection shm already has the encoder's dimensions. Skip the letterbox
    // memset and process 16 RGBA pixels at a time with 128-bit NEON.
    if (rotation == 0 && srcW == m_dw && srcH == m_dh && (m_dw % 16) == 0) {
        const uint8x8_t c66 = vdup_n_u8(66);
        const uint8x8_t c129 = vdup_n_u8(129);
        const uint8x8_t c25 = vdup_n_u8(25);
        const uint16x8_t c128u = vdupq_n_u16(128);
        const uint8x16_t c16 = vdupq_n_u8(16);
        const int16x8_t c128s = vdupq_n_s16(128);
        const uint8x8_t c128b = vdup_n_u8(128);

        for (int y = 0; y < m_dh; ++y) {
            const uint8_t *row = src + (size_t)(yInverted ? srcH - 1 - y : y) * srcStride;
            uint8_t *outY = dstY + (size_t)y * m_dw;
            const bool chromaRow = ((y & 1) == 0);
            uint8_t *outC = dstC + (size_t)(y / 2) * m_dw;
            uint8_t *outU = dstU + (size_t)(y / 2) * (m_dw / 2);
            uint8_t *outV = dstV + (size_t)(y / 2) * (m_dw / 2);

            for (int x = 0; x < m_dw; x += 16) {
                const uint8x16x4_t rgba = vld4q_u8(row + x * 4);
                // Luma for low 8 and high 8 pixels
                uint16x8_t ylo = vmull_u8(vget_low_u8(rgba.val[0]), c66);
                ylo = vmlal_u8(ylo, vget_low_u8(rgba.val[1]), c129);
                ylo = vmlal_u8(ylo, vget_low_u8(rgba.val[2]), c25);
                ylo = vaddq_u16(ylo, c128u);

                uint16x8_t yhi = vmull_high_u8(rgba.val[0], vdupq_n_u8(66));
                yhi = vmlal_high_u8(yhi, rgba.val[1], vdupq_n_u8(129));
                yhi = vmlal_high_u8(yhi, rgba.val[2], vdupq_n_u8(25));
                yhi = vaddq_u16(yhi, c128u);

                const uint8x16_t y8 = vaddq_u8(vcombine_u8(vshrn_n_u16(ylo, 8), vshrn_n_u16(yhi, 8)), c16);
                vst1q_u8(outY + x, y8);

                if (chromaRow) {
                    // Subsample even pixels first: 16 -> 8 pixels before chroma math
                    const uint8x8_t r8 = vget_low_u8(vuzp1q_u8(rgba.val[0], rgba.val[0]));
                    const uint8x8_t g8 = vget_low_u8(vuzp1q_u8(rgba.val[1], rgba.val[1]));
                    const uint8x8_t b8 = vget_low_u8(vuzp1q_u8(rgba.val[2], rgba.val[2]));
                    const int16x8_t r = vreinterpretq_s16_u16(vmovl_u8(r8));
                    const int16x8_t g = vreinterpretq_s16_u16(vmovl_u8(g8));
                    const int16x8_t b = vreinterpretq_s16_u16(vmovl_u8(b8));

                    int16x8_t u = vmulq_n_s16(b, 112);
                    u = vmlsq_n_s16(u, r, 38);
                    u = vmlsq_n_s16(u, g, 74);
                    int16x8_t v = vmulq_n_s16(r, 112);
                    v = vmlsq_n_s16(v, g, 94);
                    v = vmlsq_n_s16(v, b, 18);

                    const uint8x8_t u8 = vadd_u8(vreinterpret_u8_s8(vshrn_n_s16(vaddq_s16(u, c128s), 8)), c128b);
                    const uint8x8_t v8 = vadd_u8(vreinterpret_u8_s8(vshrn_n_s16(vaddq_s16(v, c128s), 8)), c128b);

                    if (m_nv12) {
                        uint8x8x2_t uv = {{ u8, v8 }};
                        vst2_u8(outC + x, uv);
                    } else {
                        vst1_u8(outU + x / 2, u8);
                        vst1_u8(outV + x / 2, v8);
                    }
                }
            }
        }
        if (m_sliceH > m_dh) {
            memset(dstY + (size_t)m_dh * m_dw, 16, (size_t)(m_sliceH - m_dh) * m_dw);
            if (m_nv12) {
                memset(dstC + (size_t)(m_dh / 2) * m_dw, 128, (size_t)((m_sliceH - m_dh) / 2) * m_dw);
            } else {
                memset(dstU + (size_t)(m_dh / 2) * (m_dw / 2), 128, (size_t)((m_sliceH - m_dh) / 2) * (m_dw / 2));
                memset(dstV + (size_t)(m_dh / 2) * (m_dw / 2), 128, (size_t)((m_sliceH - m_dh) / 2) * (m_dw / 2));
            }
        }
        if (outSize) *outSize = size;
        return dst;
    }
#endif

    // Black in YUV limited range: Y=16, U=V=128 (needed for letterboxed/scaled path).
    memset(dst, 16, ySize);
    memset(dst + ySize, 128, size - ySize);

    const int cw = (rotation == 90 || rotation == 270) ? srcH : srcW;
    const int ch = (rotation == 90 || rotation == 270) ? srcW : srcH;

    // Box filter: averaging the source region per output pixel. A single
    // nearest-neighbour tap turns Silica's fine dither texture into coarse
    // visible moiré on the TV; averaging cancels it. Sample counts are
    // capped to keep the cost bounded at high downscale factors.
    // Round UP: a scale factor of e.g. 1.97 (landscape) must still average
    // 2x2 — truncating to 1 silently degenerates to nearest neighbour and
    // the dither moiré returns.
    int sxN = (cw + m_boxW - 1) / (m_boxW > 0 ? m_boxW : 1);
    int syN = (ch + m_boxH - 1) / (m_boxH > 0 ? m_boxH : 1);
    if (sxN < 1) sxN = 1;
    if (sxN > 4) sxN = 4;
    if (syN < 1) syN = 1;
    if (syN > 4) syN = 4;
    const int nSamples = sxN * syN;

    for (int y = 0; y < m_boxH; y++) {
        // Position inside the rotated content raster.
        int ry = (int)((int64_t)y * ch / m_boxH);
        uint8_t *outY = dstY + (size_t)(m_boxY + y) * m_dw + m_boxX;
        const bool chromaRow = ((y & 1) == 0);
        for (int x = 0; x < m_boxW; x++) {
            int rx = (int)((int64_t)x * cw / m_boxW);
            int r = 0, g = 0, b = 0;
            for (int j = 0; j < syN; j++) {
                for (int i = 0; i < sxN; i++) {
                    int crx = rx + i;
                    int cry = ry + j;
                    if (crx >= cw) crx = cw - 1;
                    if (cry >= ch) cry = ch - 1;
                    int sx, sy;
                    switch (rotation) {
                    case 90: // content rotated CW in buffer -> rotate CCW
                        sx = cry;
                        sy = srcH - 1 - crx;
                        break;
                    case 270:
                        sx = srcW - 1 - cry;
                        sy = crx;
                        break;
                    default:
                        sx = crx;
                        sy = cry;
                        break;
                    }
                    if (yInverted)
                        sy = srcH - 1 - sy;
                    const uint8_t *p =
                        src + (size_t)sy * srcStride + (size_t)sx * 4;
                    r += p[0];
                    g += p[1];
                    b += p[2];
                }
            }
            r /= nSamples;
            g /= nSamples;
            b /= nSamples;
            outY[x] = (uint8_t)(((66 * r + 129 * g + 25 * b + 128) >> 8) + 16);
            if (chromaRow && ((x & 1) == 0)) {
                int u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128;
                int v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128;
                int cy2 = (m_boxY + y) / 2;
                int cx2 = (m_boxX + x) / 2;
                if (m_nv12) {
                    uint8_t *c = dstC + (size_t)cy2 * m_dw + cx2 * 2;
                    c[0] = (uint8_t)u;
                    c[1] = (uint8_t)v;
                } else {
                    dstU[(size_t)cy2 * (m_dw / 2) + cx2] = (uint8_t)u;
                    dstV[(size_t)cy2 * (m_dw / 2) + cx2] = (uint8_t)v;
                }
            }
        }
    }

    if (outSize)
        *outSize = size;
    return dst;
}

} // namespace imira
