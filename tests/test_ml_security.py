from fastapi.testclient import TestClient

import api.app as api_app
from anomaly.correlator import localize_root_cause
from anomaly.detector import AnomalyDetector, MultivariateAnomalyDetector
from api.app import app
from simulator.telemetry_generator import MultiNodeTelemetrySimulator


def test_page_hinkley_catches_slow_burn_drift() -> None:
    det = AnomalyDetector()
    series = [40.0 + (i % 2) for i in range(25)] + [40.0 + k * 7.5 for k in range(1, 16)]
    # Legacy 10-point rolling z-score gets poisoned by steady ramp; drift detector catches it.
    res = det.detect_ewma_mad_drift(series)
    assert res.is_anomaly is True
    assert res.method == "page_hinkley_drift"


def test_multivariate_ensemble_rejects_diurnal_and_attributes_spike() -> None:
    sim = MultiNodeTelemetrySimulator(seed=11)
    sim.set_scenario("diurnal_burst")
    for _ in range(30):
        sim.step_all()
    gen = sim.devices["r2"]
    mv = MultivariateAnomalyDetector(baseline_window=20)
    benign = mv.detect_multivariate(
        [s.latency_ms for s in gen.samples],
        [s.loss_pct for s in gen.samples],
        [s.jitter_ms for s in gen.samples],
        [s.utilization_pct for s in gen.samples],
        [s.queue_drops for s in gen.samples],
    )
    assert benign.is_anomaly is False

    sim.set_scenario("sudden_spike")
    for _ in range(3):
        sim.step_all()
    spike = mv.detect_multivariate(
        [s.latency_ms for s in gen.samples],
        [s.loss_pct for s in gen.samples],
        [s.jitter_ms for s in gen.samples],
        [s.utilization_pct for s in gen.samples],
        [s.queue_drops for s in gen.samples],
    )
    assert spike.is_anomaly is True
    assert spike.severity_score > 40.0
    assert len(spike.attributions) >= 3


def test_root_cause_localization_upstream_vs_link() -> None:
    upstream = localize_root_cause({"r1": 88.0, "r2": 75.0})
    assert upstream is not None
    assert upstream.root_cause_node == "r1"

    link_fault = localize_root_cause({"r2": 91.0})
    assert link_fault is not None
    assert link_fault.root_cause_node == "r2"
    assert "r3" in link_fault.bypass_path


def test_live_remediate_fails_closed_without_token_and_enforces_cooldown(monkeypatch) -> None:
    monkeypatch.delenv("REMEDIATE_API_TOKEN", raising=False)
    monkeypatch.delenv("ALLOW_UNAUTHENTICATED_DEV", raising=False)
    client = TestClient(app)

    # Live mutation (dry_run=False) must fail closed 401 when token unset
    denied = client.post("/remediate", json={"symptom": "high_latency", "dry_run": False, "canary": True})
    assert denied.status_code == 401

    # With token configured, first live apply succeeds and second hits 429 cooldown
    monkeypatch.setenv("REMEDIATE_API_TOKEN", "prod-secret")
    api_app._LAST_REMEDIATED_AT.clear()
    monkeypatch.setattr(
        api_app.subprocess,
        "run",
        lambda cmd, check, capture_output, text, timeout: api_app.subprocess.CompletedProcess(cmd, 0, "ok", ""),
    )
    ok = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert ok.status_code == 200

    cooldown = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert cooldown.status_code == 429


def test_workbench_ui_and_scenario_endpoints() -> None:
    client = TestClient(app)
    ui = client.get("/")
    assert ui.status_code == 200
    assert "5-Node Diamond FRR Lab" in ui.text

    sc = client.post("/api/scenario", json={"scenario": "upstream_cascade"})
    assert sc.status_code == 200

    wb = client.get("/api/workbench")
    assert wb.status_code == 200
    data = wb.json()
    assert data["scenario"] == "upstream_cascade"
    assert data["root_cause"]["root_cause_node"] == "r1"
