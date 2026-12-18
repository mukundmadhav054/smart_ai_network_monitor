"""Quantitative ML evaluation harness with consistent online prefix boundaries."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from anomaly.detector import AnomalyDetector, MultivariateAnomalyDetector
from simulator.telemetry_generator import TelemetryGenerator


@dataclass
class ScenarioSample:
    name: str
    is_fault: bool
    latency: list[float]
    loss: list[float]
    jitter: list[float]
    util: list[float]
    drops: list[float]
    eval_start_idx: int


def build_labeled_windows() -> list[ScenarioSample]:
    cases: list[ScenarioSample] = []
    for seed in range(10):
        g = TelemetryGenerator(device="r2", seed=100 + seed, emit_prometheus=False)
        for _ in range(36):
            g.step(incident=False)
        cases.append(
            ScenarioSample(
                f"normal_{seed}",
                False,
                [s.latency_ms for s in g.samples],
                [s.loss_pct for s in g.samples],
                [s.jitter_ms for s in g.samples],
                [s.utilization_pct for s in g.samples],
                [s.queue_drops for s in g.samples],
                20,
            )
        )
    for seed in range(10):
        g = TelemetryGenerator(device="r2", seed=200 + seed, emit_prometheus=False)
        for _ in range(36):
            g.step(incident=False, diurnal_wave=True)
        cases.append(
            ScenarioSample(
                f"diurnal_{seed}",
                False,
                [s.latency_ms for s in g.samples],
                [s.loss_pct for s in g.samples],
                [s.jitter_ms for s in g.samples],
                [s.utilization_pct for s in g.samples],
                [s.queue_drops for s in g.samples],
                20,
            )
        )
    for seed in range(10):
        g = TelemetryGenerator(device="r2", seed=300 + seed, emit_prometheus=False)
        for _ in range(30):
            g.step(incident=False)
        for _ in range(6):
            g.step(incident=True)
        cases.append(
            ScenarioSample(
                f"spike_{seed}",
                True,
                [s.latency_ms for s in g.samples],
                [s.loss_pct for s in g.samples],
                [s.jitter_ms for s in g.samples],
                [s.utilization_pct for s in g.samples],
                [s.queue_drops for s in g.samples],
                30,
            )
        )
    for seed in range(10):
        g = TelemetryGenerator(device="r2", seed=400 + seed, emit_prometheus=False)
        for _ in range(22):
            g.step(incident=False)
        for k in range(1, 15):
            g.step(incident=False, drift_offset_ms=k * 8.0)
        cases.append(
            ScenarioSample(
                f"drift_{seed}",
                True,
                [s.latency_ms for s in g.samples],
                [s.loss_pct for s in g.samples],
                [s.jitter_ms for s in g.samples],
                [s.utilization_pct for s in g.samples],
                [s.queue_drops for s in g.samples],
                22,
            )
        )
    return cases


def score_model_online(cases: list[ScenarioSample], predict_fn: Callable[[ScenarioSample, int], bool]) -> dict:
    """Evaluate online detection consistently: any alert in [eval_start_idx+1 .. N] counts."""
    tp = fp = fn = tn = 0
    diurnal_fp = 0
    mttd_ticks: list[int] = []
    for c in cases:
        first_alert_tick: int | None = None
        for t in range(c.eval_start_idx + 1, len(c.latency) + 1):
            if predict_fn(c, t):
                first_alert_tick = t - c.eval_start_idx
                break
        detected = first_alert_tick is not None
        if c.is_fault:
            if detected:
                tp += 1
                mttd_ticks.append(first_alert_tick)
            else:
                fn += 1
        elif detected:
            fp += 1
            if c.name.startswith("diurnal_"):
                diurnal_fp += 1
        else:
            tn += 1
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = (2 * prec * rec) / max(1e-9, prec + rec)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "diurnal_fpr": round(diurnal_fp / 10.0, 4),
        "mean_ttd_ticks": round(sum(mttd_ticks) / max(1, len(mttd_ticks)), 2),
    }


def main() -> None:
    cases = build_labeled_windows()
    legacy = AnomalyDetector(window=10, z_threshold=3.0)
    ensemble = MultivariateAnomalyDetector(contamination=0.06, baseline_window=20)

    legacy_scores = score_model_online(cases, lambda c, n: legacy.detect(c.latency[:n]).is_anomaly)
    ensemble_scores = score_model_online(
        cases,
        lambda c, n: ensemble.detect_multivariate(
            c.latency[:n], c.loss[:n], c.jitter[:n], c.util[:n], c.drops[:n]
        ).is_anomaly,
    )
    print(json.dumps({"legacy_zscore": legacy_scores, "multivariate_ensemble": ensemble_scores}, indent=2))


if __name__ == "__main__":
    main()
