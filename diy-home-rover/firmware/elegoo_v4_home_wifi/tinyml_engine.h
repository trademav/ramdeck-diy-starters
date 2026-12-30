#pragma once
// Zero-dependency C++11 INT8 TinyRoverCNN inference engine.
// Matches examples/diy-home-rover/07_distill_onchip_tinyml.py exactly.
// Runs directly on ESP32-S3 (zero cloud, zero Wi-Fi required) or on Mac/Linux
// for bit-accurate unit parity testing.

#include <math.h>
#include <stdint.h>

#if __has_include("tinyml_student_weights.h")
#include "tinyml_student_weights.h"
#endif

#ifndef TINYML_STUDENT_AVAILABLE
#define TINYML_STUDENT_AVAILABLE 0
#define TINYML_IMG_W 48
#define TINYML_IMG_H 36
#define TINYML_NUM_CLASSES 5
#define TINYML_WEIGHTS_BYTES 0
#define TINYML_TRAINED_SAMPLES 0
#define TINYML_FP32_VAL_ACC 0.0f
#define TINYML_INT8_VAL_ACC 0.0f
#define TINYML_TRAINED_AT "none"
#endif

static const char *const TINYML_ACTIONS[5] = {
  "forward", "left", "right", "backward", "stop"
};

// Lightweight nearest/area-safe RGB888 downsampler into 48x36 RGB.
static inline void tinyml_downsample_rgb888(
  const uint8_t *src,
  int src_w,
  int src_h,
  uint8_t *dst48x36
) {
  for (int oy = 0; oy < TINYML_IMG_H; ++oy) {
    int sy = (oy * src_h) / TINYML_IMG_H;
    if (sy >= src_h) sy = src_h - 1;
    const uint8_t *row_src = src + (sy * src_w * 3);
    uint8_t *row_dst = dst48x36 + (oy * TINYML_IMG_W * 3);
    for (int ox = 0; ox < TINYML_IMG_W; ++ox) {
      int sx = (ox * src_w) / TINYML_IMG_W;
      if (sx >= src_w) sx = src_w - 1;
      row_dst[ox * 3 + 0] = row_src[sx * 3 + 0];
      row_dst[ox * 3 + 1] = row_src[sx * 3 + 1];
      row_dst[ox * 3 + 2] = row_src[sx * 3 + 2];
    }
  }
}

static inline void tinyml_softmax5(const float logits[5], float probs[5]) {
  float m = logits[0];
  for (int i = 1; i < 5; ++i) {
    if (logits[i] > m) m = logits[i];
  }
  float sum = 0.0f;
  for (int i = 0; i < 5; ++i) {
    probs[i] = expf(logits[i] - m);
    sum += probs[i];
  }
  if (sum <= 1e-12f) sum = 1.0f;
  for (int i = 0; i < 5; ++i) {
    probs[i] /= sum;
  }
}

#if TINYML_STUDENT_AVAILABLE

static inline void _tml_conv2d_s2_p1_relu(
  const float *x,
  int in_h,
  int in_w,
  int in_c,
  const int8_t *w_q,
  const float *w_s,
  const float *b,
  int out_c,
  float *out,
  int out_h,
  int out_w
) {
  const int in_stride_c = 9;
  const int oc_stride = in_c * 9;
  for (int oy = 0; oy < out_h; ++oy) {
    const int base_y = oy * 2 - 1;
    for (int ox = 0; ox < out_w; ++ox) {
      const int base_x = ox * 2 - 1;
      float *dst = out + ((oy * out_w + ox) * out_c);
      for (int oc = 0; oc < out_c; ++oc) {
        const int8_t *w_oc = w_q + (oc * oc_stride);
        const float scale = w_s[oc];
        float acc = 0.0f;
        for (int ky = 0; ky < 3; ++ky) {
          const int iy = base_y + ky;
          if (iy < 0 || iy >= in_h) continue;
          const int krow = ky * 3;
          for (int kx = 0; kx < 3; ++kx) {
            const int ix = base_x + kx;
            if (ix < 0 || ix >= in_w) continue;
            const float *pix = x + ((iy * in_w + ix) * in_c);
            const int kidx = krow + kx;
            for (int ic = 0; ic < in_c; ++ic) {
              acc += pix[ic] * (float)w_oc[ic * in_stride_c + kidx];
            }
          }
        }
        float v = acc * scale + b[oc];
        dst[oc] = (v > 0.0f) ? v : 0.0f;
      }
    }
  }
}

// Returns argmax action index: 0=forward, 1=left, 2=right, 3=backward, 4=stop.
static inline int tinyml_infer(
  const uint8_t *rgb48x36,
  float sonar_cm,
  float out_logits[5]
) {
  // Static scratch buffers keep stack tiny on ESP32-S3 (~30 KB total BSS).
  static float buf_in[36 * 48 * 3];
  static float buf_a[18 * 24 * 16];  // 6912 floats
  static float buf_b[9 * 12 * 24];   // 2592 floats

  for (int i = 0; i < 36 * 48 * 3; ++i) {
    buf_in[i] = (float)rgb48x36[i] * (1.0f / 255.0f);
  }

  // Conv1: (36,48,3) -> (18,24,16)
  _tml_conv2d_s2_p1_relu(buf_in, 36, 48, 3, TML_CONV1_W, TML_CONV1_S, TML_CONV1_B, 16, buf_a, 18, 24);
  // Conv2: (18,24,16) -> (9,12,24)
  _tml_conv2d_s2_p1_relu(buf_a, 18, 24, 16, TML_CONV2_W, TML_CONV2_S, TML_CONV2_B, 24, buf_b, 9, 12);
  // Conv3: (9,12,24) -> (5,6,32)  (960 floats)
  _tml_conv2d_s2_p1_relu(buf_b, 9, 12, 24, TML_CONV3_W, TML_CONV3_S, TML_CONV3_B, 32, buf_a, 5, 6);
  // Conv4: (5,6,32) -> (3,3,16)   (144 floats)
  _tml_conv2d_s2_p1_relu(buf_a, 5, 6, 32, TML_CONV4_W, TML_CONV4_S, TML_CONV4_B, 16, buf_b, 3, 3);

  // 3-column horizontal spatial pooling (LEFT | CENTER | RIGHT) preserves steering geometry.
  float feat[49];
  for (int x = 0; x < 3; ++x) {
    for (int c = 0; c < 16; ++c) {
      float sum = 0.0f;
      for (int y = 0; y < 3; ++y) {
        sum += buf_b[((y * 3 + x) * 16) + c];
      }
      feat[x * 16 + c] = sum * (1.0f / 3.0f);
    }
  }
  float s = sonar_cm;
  if (s < 0.0f) s = 0.0f;
  if (s > 200.0f) s = 200.0f;
  feat[48] = s * (1.0f / 200.0f);

  float h1[32];
  for (int o = 0; o < 32; ++o) {
    const int8_t *w_o = TML_FC1_W + (o * 49);
    float acc = 0.0f;
    for (int i = 0; i < 49; ++i) {
      acc += feat[i] * (float)w_o[i];
    }
    float v = acc * TML_FC1_S[o] + TML_FC1_B[o];
    h1[o] = (v > 0.0f) ? v : 0.0f;
  }

  int best_idx = 0;
  float best_val = -1e30f;
  for (int o = 0; o < 5; ++o) {
    const int8_t *w_o = TML_FC2_W + (o * 32);
    float acc = 0.0f;
    for (int i = 0; i < 32; ++i) {
      acc += h1[i] * (float)w_o[i];
    }
    float v = acc * TML_FC2_S[o] + TML_FC2_B[o];
    out_logits[o] = v;
    if (v > best_val) {
      best_val = v;
      best_idx = o;
    }
  }
  return best_idx;
}

#else

static inline int tinyml_infer(
  const uint8_t *rgb48x36,
  float sonar_cm,
  float out_logits[5]
) {
  (void)rgb48x36;
  (void)sonar_cm;
  for (int i = 0; i < 5; ++i) out_logits[i] = 0.0f;
  return 4;  // stop
}

#endif
