# Smart AI Network Monitor — ML Anomaly Evaluation Results

Produced by `PYTHONPATH=. .venv/bin/python benchmarks/eval_ml.py` across 40 labeled 36-tick telemetry windows (10 normal, 10 benign diurnal sine waves, 10 sudden congestion spikes, 10 slow-burn bufferbloat drifts):

| Model | Precision | Recall | F1 | Diurnal FPR | Mean TTD (ticks) |
|---|---|---|---|---|---|
| Legacy 10-tick Rolling Z-Score | 0.0000 | 0.0000 | 0.0000 | 0.0000 | - |
| Multivariate Ensemble (StandardScaler + IsolationForest + Page-Hinkley + Corroboration) | **0.9524** | **1.0000** | **0.9756** | **0.1000** | **2.20** |

Key finding: short-window rolling Z-score loses recall (`0.0`) once a sustained spike or slow-burn ramp poisons the 10-sample baseline; combining a clean-reference Multivariate IsolationForest with Page-Hinkley drift detection and loss/queue-drop corroboration recovers `1.00` recall while rejecting 90% of benign diurnal waves.
