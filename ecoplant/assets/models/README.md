Jalankan `training/train_random_forest.py --copy-to ecoplant/assets/models` untuk menghasilkan:

- `forest.json`
- `labels.json`
- `model_metadata.json`

Model menerima 80 fitur (`RGB + Hue + GLCM(avg) + LBP`):
- RGB 64×64 (interpolasi nearest): histogram 16 bin per kanal (48 fitur) + 16 bin hue dengan `density=True`
- GLCM rata-rata 4 arah (0°, 45°, 90°, 135°, 16 level grayscale BT.601): 6 fitur (`contrast`, `dissimilarity`, `homogeneity`, `ASM`, `energy`, `correlation`)
- LBP `riu2` (P=8, R=1): 10 fitur

Ekstraksi ada di `lib/features/detection/leaf_features.dart` dan harus tetap sama dengan `leaf_features()` di skrip training. Urutan output mengikuti `labels.json`.
