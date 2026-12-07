import 'dart:typed_data';

import 'package:ecoplant/features/detection/detection.dart';
import 'package:ecoplant/features/detection/leaf_features.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;

void main() {
  test('half red half green fills the expected color and texture features', () {
    final source = img.Image(width: 64, height: 64);
    img.fillRect(
      source,
      x1: 0,
      y1: 0,
      x2: 63,
      y2: 63,
      color: img.ColorRgb8(255, 0, 0),
    );
    img.fillRect(
      source,
      x1: 32,
      y1: 0,
      x2: 63,
      y2: 63,
      color: img.ColorRgb8(0, 128, 0),
    );
    final features = extractHistogram(
      Uint8List.fromList(img.encodePng(source)),
    );
    expect(features.length, featureSize);
    expect(featureSize, 80);
    expect(features[0], closeTo(8, 1e-9)); // R=0, separuh kanan
    expect(features[15], closeTo(8, 1e-9)); // R=255, separuh kiri
    expect(features[16], closeTo(8, 1e-9)); // G=0
    expect(features[24], closeTo(8, 1e-9)); // G=128 -> bin 8
    expect(features[32], closeTo(16, 1e-9)); // B=0 di semua piksel
    expect(features[48], closeTo(8, 1e-9)); // H=0 untuk merah
    expect(features[53], closeTo(8, 1e-9)); // H=1/3 untuk hijau

    // GLCM(avg) berada di indeks 64..69; RGB(255,0,0) dan RGB(0,128,0) punya
    // luminansi BT.601 hampir sama (~76 vs ~75 -> level 4), sedangkan LBP
    // membaca perbedaan float64 di batas vertikal tengah.
    expect(features[66], inInclusiveRange(0.0, 1.0)); // homogeneity
    expect(features[68], inInclusiveRange(0.0, 1.0)); // energy

    // LBP riu2 berada di indeks 70..79 dan berjumlah 1.0.
    final lbpSum = features.sublist(70, 80).reduce((a, b) => a + b);
    expect(lbpSum, closeTo(1.0, 1e-9));
    expect(features[78], lessThan(1.0)); // ada piksel tepi di kolom tengah
  });

  test('black and white split produces positive GLCM contrast', () {
    final source = img.Image(width: 64, height: 64);
    img.fillRect(
      source,
      x1: 0,
      y1: 0,
      x2: 31,
      y2: 63,
      color: img.ColorRgb8(0, 0, 0),
    );
    img.fillRect(
      source,
      x1: 32,
      y1: 0,
      x2: 63,
      y2: 63,
      color: img.ColorRgb8(255, 255, 255),
    );
    final features = extractHistogram(
      Uint8List.fromList(img.encodePng(source)),
    );
    expect(features[64], greaterThan(0)); // contrast
    expect(features[65], greaterThan(0)); // dissimilarity
    expect(features[66], lessThan(1.0)); // homogeneity
  });

  test('single colour image peaks in the last bin and has flat texture', () {
    final source = img.Image(width: 64, height: 64);
    img.fill(source, color: img.ColorRgb8(255, 255, 255));
    final features = extractHistogram(
      Uint8List.fromList(img.encodePng(source)),
    );
    expect(features[15], closeTo(16, 1e-9));
    expect(features[31], closeTo(16, 1e-9));
    expect(features[47], closeTo(16, 1e-9));
    expect(features[48], closeTo(16, 1e-9)); // abu-abu masuk bin hue 0

    // Citra datar: contrast=0, dissimilarity=0, homogeneity=1, ASM=1, energy=1, correlation=1.
    expect(features[64], closeTo(0.0, 1e-9));
    expect(features[65], closeTo(0.0, 1e-9));
    expect(features[66], closeTo(1.0, 1e-9));
    expect(features[67], closeTo(1.0, 1e-9));
    expect(features[68], closeTo(1.0, 1e-9));
    expect(features[69], closeTo(1.0, 1e-9));

    // Semua 8 tetangga >= pusat -> kode 255 -> LBP_u8 (indeks 70 + 8 = 78) = 1.0.
    expect(features[78], closeTo(1.0, 1e-9));
  });

  test('tiny image is upscaled to 64x64', () {
    final source = img.Image(width: 2, height: 2);
    img.fill(source, color: img.ColorRgb8(10, 20, 30));
    final features = extractHistogram(
      Uint8List.fromList(img.encodePng(source)),
    );
    expect(features.length, featureSize);
    for (var channel = 0; channel < 3; channel++) {
      final sum = features
          .sublist(channel * featureBins, (channel + 1) * featureBins)
          .reduce((a, b) => a + b);
      expect(sum, closeTo(16, 1e-9));
    }
    expect(features.sublist(70, 80).reduce((a, b) => a + b), closeTo(1.0, 1e-9));
  });

  test('invalid image gives a readable failure', () {
    expect(
      () => extractHistogram(Uint8List(0)),
      throwsA(isA<ServiceFailure>()),
    );
  });
}
