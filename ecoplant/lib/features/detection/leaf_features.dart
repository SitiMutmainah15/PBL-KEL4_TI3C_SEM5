import 'dart:math' as math;
import 'dart:typed_data';

import 'package:image/image.dart' as img;

import 'detection.dart';

const int featureBins = 16;
const int glcmLevels = 16;
const int glcmAvgSize = 6;
const int lbpBins = 10;
const int featureSize = featureBins * 4 + glcmAvgSize + lbpBins; // 80
const int featureSide = 64;

final Uint8List _lbpRiu2Lut = _buildLbpRiu2Lut();

Uint8List _buildLbpRiu2Lut() {
  final lut = Uint8List(256);
  for (var code = 0; code < 256; code++) {
    var transitions = 0;
    var ones = 0;
    for (var k = 0; k < 8; k++) {
      final b0 = (code >> k) & 1;
      final b1 = (code >> ((k + 1) % 8)) & 1;
      if (b0 != b1) transitions++;
      ones += b0;
    }
    lut[code] = transitions <= 2 ? ones : (lbpBins - 1);
  }
  return lut;
}

void _accumulateGlcmAngle(
  Uint8List q,
  int yStart,
  int yEnd,
  int xStart,
  int xEnd,
  int dy,
  int dx,
  Float64List mat,
  Float64List propSums,
) {
  mat.fillRange(0, mat.length, 0.0);
  var total = 0.0;
  for (var y = yStart; y < yEnd; y++) {
    final rowA = y * featureSide;
    final rowB = (y + dy) * featureSide;
    for (var x = xStart; x < xEnd; x++) {
      final a = q[rowA + x];
      final b = q[rowB + x + dx];
      mat[a * glcmLevels + b] += 1.0;
      mat[b * glcmLevels + a] += 1.0;
      total += 2.0;
    }
  }
  if (total <= 0) return;

  final invTotal = 1.0 / total;
  final px = Float64List(glcmLevels);
  var contrast = 0.0;
  var dissimilarity = 0.0;
  var homogeneity = 0.0;
  var asm = 0.0;

  for (var i = 0; i < glcmLevels; i++) {
    final rowOffset = i * glcmLevels;
    var rowSum = 0.0;
    for (var j = 0; j < glcmLevels; j++) {
      final p = mat[rowOffset + j] * invTotal;
      if (p == 0.0) continue;
      final diff = (i - j).abs();
      final diffSq = diff * diff;
      contrast += diffSq * p;
      dissimilarity += diff * p;
      homogeneity += p / (1.0 + diffSq);
      asm += p * p;
      rowSum += p;
    }
    px[i] = rowSum;
  }

  final energy = math.sqrt(asm);
  var mu = 0.0;
  for (var i = 0; i < glcmLevels; i++) {
    mu += i * px[i];
  }
  var variance = 0.0;
  for (var i = 0; i < glcmLevels; i++) {
    final d = i - mu;
    variance += d * d * px[i];
  }
  var correlation = 1.0;
  if (variance > 1e-12) {
    var cov = 0.0;
    for (var i = 0; i < glcmLevels; i++) {
      final di = i - mu;
      final rowOffset = i * glcmLevels;
      for (var j = 0; j < glcmLevels; j++) {
        final p = mat[rowOffset + j] * invTotal;
        if (p == 0.0) continue;
        cov += di * (j - mu) * p;
      }
    }
    correlation = cov / variance;
  }

  propSums[0] += contrast;
  propSums[1] += dissimilarity;
  propSums[2] += homogeneity;
  propSums[3] += asm;
  propSums[4] += energy;
  propSums[5] += correlation;
}

// Harus sama dengan leaf_features() di training/train_random_forest.py:
// RGB 64x64 nearest -> 48 RGB + 16 Hue (density=True) + 6 GLCM(avg) + 10 LBP riu2 = 80 fitur.
Float64List extractHistogram(Uint8List bytes) {
  img.Image? decoded;
  try {
    decoded = img.decodeImage(bytes);
  } catch (_) {
    throw const ServiceFailure('Foto gagal dibaca. Gunakan JPEG atau PNG.');
  }
  if (decoded == null) {
    throw const ServiceFailure('Foto gagal dibaca. Gunakan JPEG atau PNG.');
  }
  final source = img.copyResize(
    img.bakeOrientation(decoded).convert(numChannels: 3),
    width: featureSide,
    height: featureSide,
    interpolation: img.Interpolation.nearest,
  );

  final features = Float64List(featureSize);
  const hueOffset = featureBins * 3;
  const glcmOffset = featureBins * 4;
  const lbpOffset = glcmOffset + glcmAvgSize;

  final gray = Float64List(featureSide * featureSide);
  final quantized = Uint8List(featureSide * featureSide);

  var idx = 0;
  for (var y = 0; y < featureSide; y++) {
    for (var x = 0; x < featureSide; x++) {
      final pixel = source.getPixel(x, y);
      final r = pixel.r.toInt();
      final g = pixel.g.toInt();
      final b = pixel.b.toInt();

      features[r ~/ 16] += 1;
      features[featureBins + g ~/ 16] += 1;
      features[featureBins * 2 + b ~/ 16] += 1;

      // Hue 0-1 dari RGB; piksel abu-abu (delta 0) masuk bin 0 seperti numpy.
      final maxC = math.max(r, math.max(g, b));
      final delta = maxC - math.min(r, math.min(g, b));
      var hue = 0.0;
      if (delta > 0) {
        // Urutan R, G, B harus sama dengan hue_histogram() di Python.
        hue = maxC == r
            ? (g - b) / delta
            : maxC == g
            ? (b - r) / delta + 2
            : (r - g) / delta + 4;
        hue = (hue % 6) / 6;
      }
      final hueBin = math.min((hue * featureBins).floor(), featureBins - 1);
      features[hueOffset + hueBin] += 1;

      // Luminansi BT.601 identik dengan rgb_to_gray() di Python.
      final lum = 0.299 * r + 0.587 * g + 0.114 * b;
      gray[idx] = lum;
      quantized[idx] = ((lum / 256.0) * glcmLevels)
          .floor()
          .clamp(0, glcmLevels - 1);
      idx++;
    }
  }

  // density=True pada np.histogram untuk 64 fitur warna: count * 16 / 4096.
  const colorScale = featureBins / (featureSide * featureSide);
  for (var i = 0; i < glcmOffset; i++) {
    features[i] *= colorScale;
  }

  // 6 fitur GLCM rata-rata 4 arah (0, 45, 90, 135 derajat).
  final mat = Float64List(glcmLevels * glcmLevels);
  final propSums = Float64List(glcmAvgSize);
  _accumulateGlcmAngle(quantized, 0, featureSide, 0, featureSide - 1, 0, 1, mat, propSums);
  _accumulateGlcmAngle(quantized, 1, featureSide, 0, featureSide - 1, -1, 1, mat, propSums);
  _accumulateGlcmAngle(quantized, 0, featureSide - 1, 0, featureSide, 1, 0, mat, propSums);
  _accumulateGlcmAngle(quantized, 0, featureSide - 1, 0, featureSide - 1, 1, 1, mat, propSums);
  for (var i = 0; i < glcmAvgSize; i++) {
    features[glcmOffset + i] = propSums[i] / 4.0;
  }

  // 10 fitur LBP riu2 (P=8, R=1) pada piksel interior (62x62 = 3.844 piksel).
  for (var y = 1; y < featureSide - 1; y++) {
    final rowPrev = (y - 1) * featureSide;
    final rowCurr = y * featureSide;
    final rowNext = (y + 1) * featureSide;
    for (var x = 1; x < featureSide - 1; x++) {
      final center = gray[rowCurr + x];
      var code = 0;
      if (gray[rowPrev + x - 1] >= center) code |= 1 << 0;
      if (gray[rowPrev + x] >= center) code |= 1 << 1;
      if (gray[rowPrev + x + 1] >= center) code |= 1 << 2;
      if (gray[rowCurr + x + 1] >= center) code |= 1 << 3;
      if (gray[rowNext + x + 1] >= center) code |= 1 << 4;
      if (gray[rowNext + x] >= center) code |= 1 << 5;
      if (gray[rowNext + x - 1] >= center) code |= 1 << 6;
      if (gray[rowCurr + x - 1] >= center) code |= 1 << 7;
      features[lbpOffset + _lbpRiu2Lut[code]] += 1.0;
    }
  }
  const lbpScale = 1.0 / ((featureSide - 2) * (featureSide - 2));
  for (var i = 0; i < lbpBins; i++) {
    features[lbpOffset + i] *= lbpScale;
  }

  return features;
}
