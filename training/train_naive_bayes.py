"""Train Gaussian Naive Bayes on OriginalSet and export its parameters as JSON.

Example:
    python training/train_naive_bayes.py --copy-to ecoplant/assets/models
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import sklearn
from PIL import Image
from sklearn.impute import SimpleImputer
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.model_selection import train_test_split
from sklearn.naive_bayes import GaussianNB
from sklearn.pipeline import make_pipeline

BASE_DIR = Path(__file__).resolve().parent
MODEL_NAME = "Naive Bayes Classification"
IMAGE_SIZE = (64, 64)
BINS_PER_CHANNEL = 16
RANDOM_STATE = 42
VAR_SMOOTHING = 1e-9
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def _resolve_dataset(dataset_dir):
    if dataset_dir is not None:
        dataset = Path(dataset_dir).expanduser().resolve()
    else:
        dataset = BASE_DIR / "OriginalSet"
    if not dataset.is_dir():
        raise FileNotFoundError(
            f"Folder dataset tidak ditemukan: {dataset}. "
            "Gunakan --dataset untuk menentukan folder OriginalSet."
        )
    return dataset


def _load_features(dataset_dir):
    class_files = {}
    for path in dataset_dir.rglob("*"):
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
            class_files.setdefault(path.parent.name, []).append(path)
    class_names = sorted(class_files)
    if len(class_names) < 2:
        raise ValueError("Dataset harus memiliki sedikitnya dua folder kelas.")

    image_paths = [
        path for name in class_names for path in sorted(class_files[name])
    ]
    labels = [
        label
        for label, name in enumerate(class_names)
        for _ in sorted(class_files[name])
    ]
    print("Sumber dataset:", dataset_dir)
    print("Nama kelas:", class_names)
    print("Jumlah gambar per kelas:", {
        name: len(class_files[name]) for name in class_names
    })

    images, valid_paths, valid_labels = [], [], []
    for path, label in zip(image_paths, labels):
        try:
            with Image.open(path) as image:
                pixels = np.asarray(
                    image.convert("RGB").resize(IMAGE_SIZE), dtype=np.float32
                ) / 255.0
        except (OSError, ValueError) as error:
            print(f"Lewati gambar bermasalah: {path} | {error}")
            continue
        images.append(pixels)
        valid_paths.append(path)
        valid_labels.append(label)

    if not images:
        raise ValueError("Tidak ada gambar valid yang dapat diproses.")
    y = np.asarray(valid_labels, dtype=np.int64)
    counts = np.bincount(y, minlength=len(class_names))
    if (counts < 2).any():
        raise ValueError("Setiap kelas harus memiliki sedikitnya dua gambar valid.")

    features = []
    for pixels in images:
        features.append(np.concatenate([
            np.histogram(
                pixels[:, :, channel],
                bins=BINS_PER_CHANNEL,
                range=(0, 1),
                density=True,
            )[0]
            for channel in range(3)
        ]))
    X = np.asarray(features, dtype=np.float64)
    if X.shape != (len(y), BINS_PER_CHANNEL * 3) or not np.isfinite(X).all():
        raise ValueError("Ekstraksi harus menghasilkan 48 fitur finite per gambar.")

    feature_names = [
        f"{channel}_bin_{index:02d}"
        for channel in ("R", "G", "B")
        for index in range(1, BINS_PER_CHANNEL + 1)
    ]
    print("Jumlah citra valid:", len(valid_paths))
    print("Bentuk matriks fitur:", X.shape)
    return X, y, class_names, valid_paths, feature_names


def export_model(pipeline, class_names, feature_names, var_smoothing):
    classifier = pipeline.named_steps["gaussiannb"]
    imputer = pipeline.named_steps["simpleimputer"]
    payload = {
        "model_name": MODEL_NAME,
        "algorithm": "GaussianNB",
        "features": len(feature_names),
        "feature_names": feature_names,
        "labels": class_names,
        "class_prior": classifier.class_prior_.tolist(),
        "theta": classifier.theta_.tolist(),
        "var": classifier.var_.tolist(),
        "imputer_statistics": imputer.statistics_.tolist(),
        "var_smoothing": float(var_smoothing),
        "epsilon": float(classifier.epsilon_),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    payload["version"] = f"banana-gnb-{digest[:12]}"
    return payload


def predict_json(model, features):
    """Return class probabilities from the exported JSON parameters."""
    values = np.asarray(features, dtype=np.float64)
    if values.shape != (model["features"],):
        raise ValueError(f"Expected {model['features']} features.")
    if np.isinf(values).any():
        raise ValueError("Features cannot contain infinity.")

    imputer_statistics = np.asarray(model["imputer_statistics"], dtype=np.float64)
    values = np.where(np.isnan(values), imputer_statistics, values)
    means = np.asarray(model["theta"], dtype=np.float64)
    variances = np.asarray(model["var"], dtype=np.float64)
    priors = np.asarray(model["class_prior"], dtype=np.float64)
    expected_shape = (len(model["labels"]), model["features"])
    if means.shape != expected_shape or variances.shape != expected_shape:
        raise ValueError("Invalid Gaussian parameter dimensions in model JSON.")
    if imputer_statistics.shape != (model["features"],):
        raise ValueError("Invalid imputer dimensions in model JSON.")
    if not np.isfinite(values).all() or not np.isfinite(means).all():
        raise ValueError("Input or model contains non-finite values.")
    if not np.isfinite(variances).all() or (variances <= 0).any():
        raise ValueError("Model variances must be finite and positive.")
    if (priors <= 0).any() or not np.isclose(priors.sum(), 1):
        raise ValueError("Model class priors must be positive and sum to one.")

    joint_log_likelihood = np.log(priors) - 0.5 * np.sum(
        np.log(2 * np.pi * variances) + ((values - means) ** 2) / variances,
        axis=1,
    )
    shifted = joint_log_likelihood - joint_log_likelihood.max()
    probabilities = np.exp(shifted)
    return probabilities / probabilities.sum()


def train_model(dataset_dir=None, output_dir=None, copy_to=None,
                var_smoothing=VAR_SMOOTHING):
    if var_smoothing <= 0:
        raise ValueError("var_smoothing must be greater than zero.")
    dataset = _resolve_dataset(dataset_dir)
    output = Path(output_dir or BASE_DIR / "artifacts_nb").expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)

    X, y, class_names, image_paths, feature_names = _load_features(dataset)
    train_indices, test_indices = train_test_split(
        np.arange(len(y)),
        test_size=0.20,
        stratify=y,
        random_state=RANDOM_STATE,
    )
    X_train, X_test = X[train_indices], X[test_indices]
    y_train, y_test = y[train_indices], y[test_indices]
    print("Data latih:", X_train.shape, "| Data uji:", X_test.shape)

    pipeline = make_pipeline(
        SimpleImputer(strategy="median"),
        GaussianNB(var_smoothing=var_smoothing),
    )
    pipeline.fit(X_train, y_train)
    model = export_model(pipeline, class_names, feature_names, var_smoothing)

    probabilities = np.asarray(
        [predict_json(model, row) for row in X_test], dtype=np.float64
    )
    predictions = probabilities.argmax(axis=1)
    classifier = pipeline.named_steps["gaussiannb"]
    sklearn_probabilities = pipeline.predict_proba(X_test)
    if not np.allclose(
        probabilities, sklearn_probabilities, rtol=1e-10, atol=1e-12
    ):
        raise AssertionError("JSON probabilities differ from scikit-learn.")
    if not np.array_equal(predictions, pipeline.predict(X_test)):
        raise AssertionError("JSON predictions differ from scikit-learn.")

    accuracy = float(accuracy_score(y_test, predictions))
    precision_macro = float(
        precision_score(y_test, predictions, average="macro", zero_division=0)
    )
    recall_macro = float(
        recall_score(y_test, predictions, average="macro", zero_division=0)
    )
    f1_macro = float(f1_score(y_test, predictions, average="macro", zero_division=0))
    evaluation = {
        "model": MODEL_NAME,
        "features": len(feature_names),
        "labels": class_names,
        "random_state": RANDOM_STATE,
        "test_size": 0.20,
        "metrics": {
            "accuracy": accuracy,
            "precision_macro": precision_macro,
            "recall_macro": recall_macro,
            "f1_macro": f1_macro,
        },
        "classification_report": classification_report(
            y_test,
            predictions,
            labels=np.arange(len(class_names)),
            target_names=class_names,
            output_dict=True,
            zero_division=0,
        ),
        "confusion_matrix": confusion_matrix(
            y_test, predictions, labels=np.arange(len(class_names))
        ).tolist(),
    }
    metadata = {
        "version": model["version"],
        "model_name": MODEL_NAME,
        "algorithm": model["algorithm"],
        "features": len(feature_names),
        "feature_names": feature_names,
        "image_size": list(IMAGE_SIZE),
        "color_space": "RGB",
        "histogram_bins_per_channel": BINS_PER_CHANNEL,
        "normalization": "pixel values divided by 255",
        "labels": class_names,
        "random_state": RANDOM_STATE,
        "test_size": 0.20,
        "var_smoothing": float(var_smoothing),
        "test_metrics": evaluation["metrics"],
        "sklearn_version": sklearn.__version__,
    }
    files = {
        "naive_bayes.json": json.dumps(model, separators=(",", ":")),
        "labels.json": json.dumps(class_names, indent=2),
        "model_metadata.json": json.dumps(metadata, indent=2),
        "evaluation.json": json.dumps(evaluation, indent=2),
    }
    for name, content in files.items():
        (output / name).write_text(content, encoding="utf-8")
        print("Menulis", output / name, f"({len(content) / 1e6:.2f} MB)")

    if copy_to:
        target = Path(copy_to).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        copied_files = {
            "naive_bayes.json": files["naive_bayes.json"],
            "naive_bayes_metadata.json": files["model_metadata.json"],
            "naive_bayes_labels.json": files["labels.json"],
        }
        for name, content in copied_files.items():
            (target / name).write_text(content, encoding="utf-8")
        print("Disalin ke", target)

    print("Model:", MODEL_NAME)
    print("Akurasi:", accuracy)
    print(classification_report(
        y_test,
        predictions,
        labels=np.arange(len(class_names)),
        target_names=class_names,
        zero_division=0,
    ))
    sample_index = 0
    print("File contoh:", image_paths[int(test_indices[sample_index])])
    print("Kelas aktual:", class_names[int(y_test[sample_index])])
    print("Kelas prediksi:", class_names[int(predictions[sample_index])])
    print("Skor model per kelas:", probabilities[sample_index].round(4).tolist())

    return {
        "model": model,
        "metadata": metadata,
        "evaluation": evaluation,
        "output_dir": output,
        "test_predictions": predictions,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Train Gaussian Naive Bayes on OriginalSet and export JSON."
    )
    parser.add_argument("--dataset", default=str(BASE_DIR / "OriginalSet"))
    parser.add_argument("--output", default=str(BASE_DIR / "artifacts_nb"))
    parser.add_argument("--copy-to", default=None)
    parser.add_argument("--var-smoothing", type=float, default=VAR_SMOOTHING)
    args = parser.parse_args()
    train_model(
        args.dataset,
        args.output,
        copy_to=args.copy_to,
        var_smoothing=args.var_smoothing,
    )


if __name__ == "__main__":
    main()
