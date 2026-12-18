from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import numpy as np


@dataclass
class DetectionResult:
    is_anomaly: bool
    score: float | None
    method: str
    message: str


@dataclass
class FeatureAttribution:
    feature: str
    z_sigma: float
    importance: float


@dataclass
class MultivariateDetectionResult:
    is_anomaly: bool
    severity_score: float
    method: str
    drift_detected: bool
    message: str
    attributions: list[FeatureAttribution] = field(default_factory=list)


class AnomalyDetector:
    def __init__(
        self,
        window: int = 10,
        z_threshold: float = 3.0,
        iforest_contamination: float = 0.1,
    ) -> None:
        self.window = window
        self.z_threshold = z_threshold
        self.iforest_contamination = iforest_contamination
        self._pinned_ref: np.ndarray | None = None

    def fit_reference(self, values: Iterable[float]) -> None:
        """Pin a known-healthy univariate reference outside the rolling window."""
        arr = np.array([v for v in values if np.isfinite(v)], dtype=float)
        if arr.size >= 5:
            self._pinned_ref = arr

    def detect(self, values: Iterable[float]) -> DetectionResult:
        series = np.array(list(values), dtype=float)
        if series.size == 0:
            return DetectionResult(False, None, "insufficient_data", "Need more samples")
        if not np.isfinite(series[-1]):
            return DetectionResult(False, None, "invalid_data", "Latest sample is not finite")
        if not np.all(np.isfinite(series)):
            series = series[np.isfinite(series)]
            if series.size == 0:
                return DetectionResult(False, None, "invalid_data", "No finite samples")
        if series.size < self.window + 1:
            return self._iforest_fallback(series)

        baseline = series[-(self.window + 1):-1]
        current = float(series[-1])
        mean = float(np.mean(baseline))
        std = float(np.std(baseline))

        if std == 0.0:
            return DetectionResult(False, 0.0, "zscore", "Zero variance in baseline")

        z_score = (current - mean) / std
        if z_score >= self.z_threshold:
            return DetectionResult(True, float(z_score), "zscore", "Z-score spike detected")
        if z_score <= -self.z_threshold:
            return DetectionResult(True, float(z_score), "zscore", "Z-score drop detected")

        return DetectionResult(False, float(z_score), "zscore", "No anomaly")

    def detect_ewma_mad_drift(
        self,
        values: Iterable[float],
        *,
        baseline_len: int = 20,
        mad_threshold: float = 5.0,
        ph_delta: float = 15.0,
        ph_lambda: float = 75.0,
        reference_values: Sequence[float] | None = None,
    ) -> DetectionResult:
        """Robust EWMA + MAD + Page-Hinkley drift detector immune to baseline poisoning."""
        series = np.array(list(values), dtype=float)
        if series.size == 0:
            return DetectionResult(False, None, "insufficient_data", "Need more samples for drift check")
        if not np.isfinite(series[-1]):
            return DetectionResult(False, None, "invalid_data", "Latest sample is not finite")
        if not np.all(np.isfinite(series)):
            series = series[np.isfinite(series)]
            if series.size == 0:
                return DetectionResult(False, None, "invalid_data", "No finite samples")
        if series.size < max(8, baseline_len // 2):
            return DetectionResult(False, None, "insufficient_data", "Need more samples for drift check")

        if reference_values is not None and len(reference_values) >= 5:
            ref = np.array([v for v in reference_values if np.isfinite(v)], dtype=float)
        elif self._pinned_ref is not None and self._pinned_ref.size >= 5:
            ref = self._pinned_ref
        else:
            return DetectionResult(False, None, "insufficient_data", "Healthy reference baseline required")
        if ref.size < 5:
            return DetectionResult(False, None, "insufficient_data", "Insufficient finite reference baseline")

        med = float(np.median(ref))
        mad = float(np.median(np.abs(ref - med))) * 1.4826
        scale = max(mad, 2.0)

        cum_sum = 0.0
        min_cum = 0.0
        for val in series:
            cum_sum += float(val) - med - ph_delta
            min_cum = min(min_cum, cum_sum)
        ph_stat = cum_sum - min_cum

        robust_z = (float(series[-1]) - med) / scale
        if ph_stat > ph_lambda and robust_z > 3.5:
            return DetectionResult(True, float(ph_stat), "page_hinkley_drift", "Slow-burn drift detected")
        if abs(robust_z) >= mad_threshold:
            return DetectionResult(True, float(robust_z), "ewma_mad", "Robust MAD excursion detected")
        return DetectionResult(False, float(robust_z), "ewma_mad", "No drift or excursion")

    def _iforest_fallback(self, series: np.ndarray) -> DetectionResult:
        if series.size < 5:
            return DetectionResult(False, None, "insufficient_data", "Need more samples")

        try:
            from sklearn.ensemble import IsolationForest
        except ImportError:
            return DetectionResult(False, None, "insufficient_data", "IsolationForest unavailable")

        model = IsolationForest(
            contamination=self.iforest_contamination,
            random_state=7,
        )
        baseline = series[:-1]
        current = series[-1]
        model.fit(baseline.reshape(-1, 1))
        pred = model.predict(np.array([[current]]))[0]
        score = float(model.decision_function(np.array([[current]]))[0])
        if pred == -1:
            return DetectionResult(True, score, "isolation_forest", "Outlier detected")
        return DetectionResult(False, score, "isolation_forest", "No anomaly")


FEATURE_NAMES = (
    "latency_ms",
    "loss_pct",
    "jitter_ms",
    "utilization_pct",
    "queue_drops",
    "delta_latency",
    "rolling_std",
)


class MultivariateAnomalyDetector:
    """Multivariate StandardScaler + IsolationForest + Page-Hinkley ensemble
    with pinned healthy reference retention and SHAP-style feature attribution.
    """

    def __init__(self, contamination: float = 0.06, baseline_window: int = 20) -> None:
        self.contamination = contamination
        self.baseline_window = baseline_window
        self._univariate = AnomalyDetector()
        self._pinned_ref: np.ndarray | None = None

    @staticmethod
    def build_features(
        latency: Sequence[float],
        loss: Sequence[float],
        jitter: Sequence[float],
        utilization: Sequence[float],
        queue_drops: Sequence[float],
    ) -> np.ndarray:
        n = min(len(latency), len(loss), len(jitter), len(utilization), len(queue_drops))
        if n == 0:
            return np.empty((0, len(FEATURE_NAMES)), dtype=float)
        rows = []
        for i in range(n):
            prev_lat = latency[i - 1] if i > 0 else latency[i]
            w_start = max(0, i - 5)
            r_std = float(np.std(latency[w_start : i + 1])) if i > 0 else 0.0
            rows.append([
                float(latency[i]),
                float(loss[i]),
                float(jitter[i]),
                float(utilization[i]),
                float(queue_drops[i]),
                float(latency[i]) - float(prev_lat),
                r_std,
            ])
        return np.array(rows, dtype=float)

    def fit_reference(
        self,
        latency: Sequence[float],
        loss: Sequence[float],
        jitter: Sequence[float],
        utilization: Sequence[float],
        queue_drops: Sequence[float],
    ) -> None:
        """Pin a known-healthy baseline outside the rolling display window."""
        matrix = self.build_features(latency, loss, jitter, utilization, queue_drops)
        if matrix.shape[0] >= 12:
            self._pinned_ref = matrix.copy()

    def detect_multivariate(
        self,
        latency: Sequence[float],
        loss: Sequence[float],
        jitter: Sequence[float],
        utilization: Sequence[float],
        queue_drops: Sequence[float],
    ) -> MultivariateDetectionResult:
        matrix = self.build_features(latency, loss, jitter, utilization, queue_drops)
        if matrix.shape[0] < 12:
            return MultivariateDetectionResult(False, 0.0, "insufficient_data", False, "Need >=12 samples")

        from sklearn.ensemble import IsolationForest
        from sklearn.preprocessing import StandardScaler

        ref = (
            self._pinned_ref
            if self._pinned_ref is not None
            else matrix[: min(self.baseline_window, matrix.shape[0] - 1)]
        )
        scaler = StandardScaler()
        ref_scaled = scaler.fit_transform(ref)
        cur_scaled = scaler.transform(matrix[-1:])

        clf = IsolationForest(contamination=self.contamination, random_state=42, n_estimators=64)
        clf.fit(ref_scaled)
        pred = int(clf.predict(cur_scaled)[0])
        raw_df = float(clf.decision_function(cur_scaled)[0])

        med = np.median(ref, axis=0)
        mad = np.maximum(
            np.median(np.abs(ref - med), axis=0) * 1.4826,
            np.array([3.5, 0.15, 0.8, 4.0, 0.5, 3.0, 1.5]),
        )
        z_vec = (matrix[-1] - med) / mad

        ref_lat = ref[:, 0].tolist()
        drift_res = self._univariate.detect_ewma_mad_drift(
            latency,
            baseline_len=self.baseline_window,
            reference_values=ref_lat,
        )
        drift_detected = drift_res.method == "page_hinkley_drift" and drift_res.is_anomaly

        # IsolationForest actively decides multivariate anomaly when secondary packet/queue
        # or latency indicators depart from the pinned healthy manifold.
        secondary_shift = abs(z_vec[1]) >= 2.2 or abs(z_vec[4]) >= 2.4
        iforest_vote = (pred == -1) and (secondary_shift or abs(z_vec[0]) >= 5.5)
        extreme_spike = abs(z_vec[0]) >= 7.0
        is_anomaly = bool(iforest_vote or drift_detected or extreme_spike)

        max_primary_z = float(max(abs(z_vec[0]), abs(z_vec[1]), abs(z_vec[4])))
        severity = min(
            100.0,
            max(
                0.0,
                round(max_primary_z * 14.0 + (18.0 if drift_detected else 0.0) + max(0.0, -raw_df * 35.0), 1),
            ),
        )
        total_abs = float(np.sum(np.abs(z_vec))) or 1.0
        attributions = sorted(
            [
                FeatureAttribution(
                    feature=FEATURE_NAMES[i],
                    z_sigma=round(float(z_vec[i]), 2),
                    importance=round(abs(float(z_vec[i])) / total_abs, 2),
                )
                for i in range(len(FEATURE_NAMES))
            ],
            key=lambda a: abs(a.z_sigma),
            reverse=True,
        )[:4]

        method = (
            "page_hinkley+iforest"
            if drift_detected and iforest_vote
            else "page_hinkley_drift"
            if drift_detected
            else "multivariate_iforest"
        )
        msg = (
            f"{method}: top driver {attributions[0].feature} ({attributions[0].z_sigma:+.1f}σ)"
            if is_anomaly and attributions
            else "Baseline nominal"
        )
        return MultivariateDetectionResult(
            is_anomaly=is_anomaly,
            severity_score=severity,
            method=method,
            drift_detected=drift_detected,
            message=msg,
            attributions=attributions,
        )
