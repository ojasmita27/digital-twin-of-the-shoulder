# ShoulderTwin P4 — Reproducibility Specification

## Deterministic Controls
- Seeded splitting (`seed=20261205`), deterministic patch center sampling, `torch.backends.cudnn.deterministic = True`.
- Every run records `capture_runtime_environment()`, `compute_config_sha256(config)`, `split_manifest_sha256`, `dataset_version`, `dataset_provenance`, and `checkpoint_sha256` inside `model_provenance.json`.
- Pinned GPU dependencies: `research/shoulder_ai_training/environment_lock.txt`.

## Verification Commands (Local Host Python 3.11)
```bash
python3 -m unittest discover -s tests/research/shoulder_ai_training -p "test_*.py" -v
python3 -m unittest discover -s tests/research/segmentation_benchmark -p "test_*.py" -v
python3 -m unittest discover -s tests/research/ct_segmentation -p "test_*.py" -v
python3 -m unittest discover -s tests/research/clinical_validation -p "test_*.py" -v
python3 -m unittest discover -s tests/research/clinical_morphometry -p "test_*.py" -v
python3 -m unittest discover -s tests/research/round9_ate_ablation -p "test_*.py" -v
```
