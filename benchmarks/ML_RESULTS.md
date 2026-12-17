# Smart AI Network Monitor — ML Anomaly Evaluation Results

Produced by `PYTHONPATH=. .venv/bin/python benchmarks/eval_ml.py` using consistent **online prefix evaluation** across 40 labeled 36-tick telemetry windows (10 normal, 10 benign diurnal sine waves, 10 sudden congestion spikes, 10 slow-burn bufferbloat drifts):

| Model (Online Prefix Eval) | Precision | Recall | F1 | Diurnal FPR | Mean TTD (ticks) |
|---|---|---|---|---|---|
| Legacy 10-tick Rolling Z-Score | 0.8000 | 1.0000 | 0.8889 | 0.5000 | 1.45 |
| Multivariate Ensemble (StandardScaler + IsolationForest + Page-Hinkley + Pinned Reference) | **0.8696** | **1.0000** | **0.9302** | **0.3000** | **2.00** |
