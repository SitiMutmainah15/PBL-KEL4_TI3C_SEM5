"""Latih Random Forest 80 fitur (RGB + Hue + GLCM_avg + LBP riu2) dan ekspor ke forest.json.

Contoh:
    python training/train_random_forest.py --copy-to ecoplant/assets/models
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import sklearn
from PIL import Image, ImageOps
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.pipeline import make_pipeline

BASE_DIR = Path(__file__).resolve().parent
CLASSES = ["Cordana", "Healthy", "Pestalotiopsis", "Sigatoka"]
IMAGE_SIZE = (64, 64)
BINS = 16
GLCM_LEVELS = 16
GLCM_PROPS = (
    "contrast",
    "dissimilarity",
    "homogeneity",
    "ASM",
    "energy",
    "correlation",
)
LBP_BINS = 10
FEATURE_NAMES = (
    [f"{ch}_{b}" for ch in ("R", "G", "B", "H") for b in range(BINS)]
    + [f"GLCM_avg_{prop}" for prop in GLCM_PROPS]
    + [f"LBP_u{b}" for b in range(LBP_BINS - 1)]
    + ["LBP_non_uniform"]
)
N_FEATURES = len(FEATURE_NAMES)  # 48 RGB + 16 Hue + 6 GLCM(avg) + 10 LBP = 80
SCENARIO = "rgb_hue_glcm_avg_lbp"
SCENARIO_TITLE = "RGB + Hue + GLCM(avg) + LBP"
CATEGORY = "Warna + Tekstur"

SEED = 42
N_TREES = 413
MAX_DEPTH = 14
MIN_SAMPLES_SPLIT = 2
MIN_SAMPLES_LEAF = 1
EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

_GLCM_I, _GLCM_J = np.indices((GLCM_LEVELS, GLCM_LEVELS), dtype=np.float64)
_GLCM_DIFF = np.abs(_GLCM_I - _GLCM_J)
_GLCM_DIFF_SQ = (_GLCM_I - _GLCM_J) ** 2
_GLCM_HOMO_W = 1.0 / (1.0 + _GLCM_DIFF_SQ)
_GLCM_LEVEL_VALS = np.arange(GLCM_LEVELS, dtype=np.float64)


def _build_lbp_riu2_lut():
    lut = np.empty(256, dtype=np.int64)
    for code in range(256):
        bits = [(code >> k) & 1 for k in range(8)]
        transitions = sum(bits[k] != bits[(k + 1) % 8] for k in range(8))
        lut[code] = sum(bits) if transitions <= 2 else (LBP_BINS - 1)
    return lut


_LBP_RIU2_LUT = _build_lbp_riu2_lut()


def rgb_to_gray(pixels):
    """Konversi RGB uint8 ke grayscale float64 (0-255) dengan bobot luminansi BT.601."""
    return (
        0.299 * pixels[..., 0].astype(np.float64)
        + 0.587 * pixels[..., 1].astype(np.float64)
        + 0.114 * pixels[..., 2].astype(np.float64)
    )


def hue_histogram(pixels):
    """Hue 0-1 dari RGB uint8, aturan sama dengan leaf_features.dart."""
    rgb = pixels.astype(np.int32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    maxc = rgb.max(axis=2)
    delta = (maxc - rgb.min(axis=2)).astype(np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        # Urutan cabang R, G, B harus sama dengan hue di Dart.
        hue = np.where(
            maxc == r,
            ((g - b) / delta) % 6,
            np.where(maxc == g, (b - r) / delta + 2, (r - g) / delta + 4),
        )
    hue[delta == 0] = 0
    bins = np.minimum((hue / 6 * BINS).astype(np.int64), BINS - 1)
    return (np.bincount(bins.ravel(), minlength=BINS) * BINS / maxc.size).astype(np.float64)


def glcm_avg_features(gray):
    """Ekstrak 6 fitur GLCM rata-rata 4 arah (0, 45, 90, 135) identik dengan Dart."""
    q = np.clip((gray / 256.0 * GLCM_LEVELS).astype(np.int64), 0, GLCM_LEVELS - 1)
    pairs = (
        (q[:, :-1], q[:, 1:]),       # 0 derajat (horizontal)
        (q[1:, :-1], q[:-1, 1:]),    # 45 derajat (diagonal kanan-atas)
        (q[:-1, :], q[1:, :]),       # 90 derajat (vertikal)
        (q[:-1, :-1], q[1:, 1:]),    # 135 derajat (diagonal kanan-bawah)
    )
    props_by_name = {name: [] for name in GLCM_PROPS}
    for a, b in pairs:
        idx = a.ravel() * GLCM_LEVELS + b.ravel()
        mat = np.bincount(idx, minlength=GLCM_LEVELS * GLCM_LEVELS).reshape(
            GLCM_LEVELS, GLCM_LEVELS
        ).astype(np.float64)
        mat = mat + mat.T
        total = mat.sum()
        p = mat / total if total > 0 else mat

        contrast = float(np.sum(_GLCM_DIFF_SQ * p))
        dissimilarity = float(np.sum(_GLCM_DIFF * p))
        homogeneity = float(np.sum(_GLCM_HOMO_W * p))
        asm = float(np.sum(p * p))
        energy = float(np.sqrt(asm))

        px = p.sum(axis=1)
        mu = float(np.sum(_GLCM_LEVEL_VALS * px))
        var = float(np.sum(((_GLCM_LEVEL_VALS - mu) ** 2) * px))
        if var > 1e-12:
            correlation = float(np.sum((_GLCM_I - mu) * (_GLCM_J - mu) * p) / var)
        else:
            correlation = 1.0

        props_by_name["contrast"].append(contrast)
        props_by_name["dissimilarity"].append(dissimilarity)
        props_by_name["homogeneity"].append(homogeneity)
        props_by_name["ASM"].append(asm)
        props_by_name["energy"].append(energy)
        props_by_name["correlation"].append(correlation)

    return np.asarray(
        [float(np.mean(props_by_name[name])) for name in GLCM_PROPS],
        dtype=np.float64,
    )


def lbp_features(gray):
    """Ekstrak 10 fitur Local Binary Pattern (P=8, R=1, riu2) identik dengan Dart."""
    center = gray[1:-1, 1:-1]
    neighbors = (
        gray[0:-2, 0:-2],  # kiri-atas
        gray[0:-2, 1:-1],  # atas
        gray[0:-2, 2:],    # kanan-atas
        gray[1:-1, 2:],    # kanan
        gray[2:, 2:],      # kanan-bawah
        gray[2:, 1:-1],    # bawah
        gray[2:, 0:-2],    # kiri-bawah
        gray[1:-1, 0:-2],  # kiri
    )
    codes = np.zeros(center.shape, dtype=np.int64)
    for bit_idx, nb in enumerate(neighbors):
        codes |= (nb >= center).astype(np.int64) << bit_idx
    mapped = _LBP_RIU2_LUT[codes]
    hist = np.bincount(mapped.ravel(), minlength=LBP_BINS).astype(np.float64)
    return hist / hist.sum()


def leaf_features(image):
    """PIL image -> 80 angka (48 RGB + 16 Hue + 6 GLCM_avg + 10 LBP riu2)."""
    pixels = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
    rows = np.arange(IMAGE_SIZE[1]) * pixels.shape[0] // IMAGE_SIZE[1]
    cols = np.arange(IMAGE_SIZE[0]) * pixels.shape[1] // IMAGE_SIZE[0]
    pixels = pixels[np.ix_(rows, cols)]
    scaled = pixels.astype(np.float32) / 255.0
    gray = rgb_to_gray(pixels)
    return np.concatenate(
        [
            np.histogram(scaled[:, :, ch], bins=BINS, range=(0, 1), density=True)[0]
            for ch in range(3)
        ]
        + [hue_histogram(pixels), glcm_avg_features(gray), lbp_features(gray)]
    ).astype(np.float64)


def load_split(split_dir):
    X, y = [], []
    for folder in sorted(p for p in split_dir.iterdir() if p.is_dir()):
        label = folder.name.capitalize()
        if label not in CLASSES:
            raise ValueError(f"Folder kelas tidak dikenal: {folder}")
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in EXTENSIONS:
                continue
            with Image.open(path) as image:
                X.append(leaf_features(image))
            y.append(CLASSES.index(label))
    if not X:
        raise ValueError(f"Tidak ada gambar di {split_dir}")
    return np.asarray(X, dtype=np.float64), np.asarray(y, dtype=np.int64)


def load_one(path):
    with Image.open(path) as image:
        return leaf_features(image)


def export_forest(clf, labels):
    trees = []
    for estimator in clf.estimators_:
        tree = estimator.tree_
        values = tree.value.reshape(len(tree.feature), -1)
        leaf = tree.children_left == -1
        probabilities = np.zeros_like(values)
        probabilities[leaf] = values[leaf] / values[leaf].sum(axis=1, keepdims=True)
        trees.append(
            {
                "f": tree.feature.tolist(),
                # Tanpa pembulatan: threshold bisa hanya 1e-7 di bawah nilai fitur.
                "t": tree.threshold.tolist(),
                "l": tree.children_left.tolist(),
                "r": tree.children_right.tolist(),
                "p": [[round(float(v), 9) for v in row] for row in probabilities],
            }
        )
    payload = {"features": N_FEATURES, "labels": labels, "trees": trees}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    payload["version"] = f"banana-rf-{digest[:12]}"
    return payload


def predict_forest(forest, features):
    """Traversal identik dengan sklearn (float32 <= float64) dan implementasi Dart."""
    f = [float(np.float32(v)) for v in features]
    totals = np.zeros(len(forest["labels"]))
    for tree in forest["trees"]:
        node = 0
        while tree["l"][node] != -1:
            node = (
                tree["l"][node]
                if f[tree["f"][node]] <= tree["t"][node]
                else tree["r"][node]
            )
        totals += tree["p"][node]
    return totals / len(forest["trees"])


def main():
    parser = argparse.ArgumentParser(description="Train Random Forest EcoPlant (80 fitur)")
    parser.add_argument("--dataset", default=str(BASE_DIR / "dataset_retrain"))
    parser.add_argument("--output", default=str(BASE_DIR / "artifacts_rf"))
    parser.add_argument("--copy-to", default=None)
    args = parser.parse_args()

    dataset = Path(args.dataset).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)

    print(f"Dataset: {dataset}")
    X_train, y_train = load_split(dataset / "train")
    X_val, y_val = load_split(dataset / "val")
    X_test, y_test = load_split(dataset / "test")
    print(f"Train {X_train.shape} | Val {X_val.shape} | Test {X_test.shape}")

    pipeline = make_pipeline(
        SimpleImputer(strategy="median"),
        RandomForestClassifier(
            n_estimators=N_TREES,
            max_depth=MAX_DEPTH,
            min_samples_split=MIN_SAMPLES_SPLIT,
            min_samples_leaf=MIN_SAMPLES_LEAF,
            class_weight="balanced_subsample",
            random_state=SEED,
            n_jobs=-1,
        ),
    )
    pipeline.fit(X_train, y_train)

    for name, X, y in (("val", X_val, y_val), ("test", X_test, y_test)):
        predictions = pipeline.predict(X)
        print(f"\n[{name}] accuracy={accuracy_score(y, predictions):.4f}")
        print(
            classification_report(
                y, predictions, labels=range(len(CLASSES)),
                target_names=CLASSES, zero_division=0,
            )
        )

    val_predictions = pipeline.predict(X_val)
    test_predictions = pipeline.predict(X_test)
    clf = pipeline.named_steps["randomforestclassifier"]
    forest = export_forest(clf, CLASSES)

    for features, expected in zip(X_test, test_predictions):
        got = int(np.argmax(predict_forest(forest, features)))
        if got != expected:
            raise AssertionError("Ekspor forest.json tidak cocok dengan sklearn")

    assert forest["features"] == N_FEATURES
    assert len(forest["labels"]) == 4 and len(set(forest["labels"])) == 4
    assert len(forest["trees"]) == N_TREES
    assert all(
        abs(sum(p) - 1) < 1e-6
        for tree in forest["trees"]
        for p in tree["p"]
        if any(p)
    )

    test_acc = float(accuracy_score(y_test, test_predictions))
    test_prec = float(precision_score(y_test, test_predictions, average="macro", zero_division=0))
    test_rec = float(recall_score(y_test, test_predictions, average="macro", zero_division=0))
    test_f1 = float(f1_score(y_test, test_predictions, average="macro", zero_division=0))

    evaluation = {
        "model": "Random Forest",
        "scenario": SCENARIO,
        "scenario_title": SCENARIO_TITLE,
        "category": CATEGORY,
        "n_features": N_FEATURES,
        "metrics": {
            "val_accuracy": float(accuracy_score(y_val, val_predictions)),
            "accuracy": test_acc,
            "precision_macro": test_prec,
            "recall_macro": test_rec,
            "f1_macro": test_f1,
        },
        "labels": CLASSES,
        "confusion_matrix": confusion_matrix(
            y_test, test_predictions, labels=range(len(CLASSES))
        ).tolist(),
    }
    metadata = {
        "version": forest["version"],
        "scenario": SCENARIO,
        "scenario_title": SCENARIO_TITLE,
        "category": CATEGORY,
        "features": N_FEATURES,
        "feature_names": FEATURE_NAMES,
        "resize": list(IMAGE_SIZE),
        "interpolation": "nearest",
        "color": "RGB",
        "normalization": "outside_model",
        "pixel_range": [0, 1],
        "labels": CLASSES,
        "n_estimators": N_TREES,
        "hyperparameters": {
            "randomforestclassifier__max_depth": MAX_DEPTH,
            "randomforestclassifier__min_samples_leaf": MIN_SAMPLES_LEAF,
            "randomforestclassifier__min_samples_split": MIN_SAMPLES_SPLIT,
            "randomforestclassifier__n_estimators": N_TREES,
        },
        "test_metrics": {
            "accuracy": test_acc,
            "precision_macro": test_prec,
            "recall_macro": test_rec,
            "f1_macro": test_f1,
        },
        "sklearn_version": sklearn.__version__,
    }

    files = {
        "forest.json": json.dumps(forest, separators=(",", ":")),
        "labels.json": json.dumps(CLASSES, indent=2),
        "model_metadata.json": json.dumps(metadata, indent=2),
        "evaluation.json": json.dumps(evaluation, indent=2),
    }

    # Disimpan sebagai PNG karena decoder JPEG Dart dan Pillow tidak identik.
    parity_candidates = sorted((dataset / "test").rglob("*.jpeg"))
    if parity_candidates:
        reference = output / "parity.png"
        with Image.open(parity_candidates[0]) as image:
            ImageOps.exif_transpose(image).convert("RGB").save(reference)
        features = load_one(reference)
        probs = predict_forest(forest, features)
        expected = CLASSES[int(np.argmax(probs))]
        if expected != CLASSES[int(pipeline.predict([features])[0])]:
            raise AssertionError("Paritas fitur gagal untuk foto uji")
        files["parity.json"] = json.dumps(
            {
                "image": reference.relative_to(BASE_DIR.parent).as_posix(),
                "features": [round(float(v), 9) for v in features],
                "probabilities": [round(float(v), 9) for v in probs],
                "expected": expected,
            },
            indent=2,
        )
    for name, content in files.items():
        (output / name).write_text(content, encoding="utf-8")
        print("Menulis", output / name, f"({len(content) / 1e6:.2f} MB)")

    if args.copy_to:
        target = Path(args.copy_to).resolve()
        target.mkdir(parents=True, exist_ok=True)
        for name in ("forest.json", "labels.json", "model_metadata.json"):
            (target / name).write_text(files[name], encoding="utf-8")
        print("Disalin ke", target)


if __name__ == "__main__":
    main()
