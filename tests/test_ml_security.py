import subprocess
import threading

from fastapi.testclient import TestClient

import api.app as api_app
from anomaly.correlator import localize_root_cause
from anomaly.detector import AnomalyDetector, MultivariateAnomalyDetector
from api.app import app, get_metrics_provider
from simulator.telemetry_generator import MultiNodeTelemetrySimulator


def test_page_hinkley_catches_slow_burn_drift_and_rejects_nan() -> None:
    det = AnomalyDetector()
    healthy_ref = [40.0 + (i % 2) for i in range(20)]
    plateau = [40.0] * 10 + [120.0] * 20

    # Without an external or pinned healthy reference, must not use evaluated window
    unreferenced = det.detect_ewma_mad_drift(plateau)
    assert unreferenced.is_anomaly is False
    assert unreferenced.method == "insufficient_data"

    # With a known-healthy reference, sustained plateau drift is detected
    plateau_res = det.detect_ewma_mad_drift(plateau, reference_values=healthy_ref)
    assert plateau_res.is_anomaly is True

    series = [40.0 + (i % 2) for i in range(25)] + [40.0 + k * 7.5 for k in range(1, 16)]
    det.fit_reference(healthy_ref)
    res = det.detect_ewma_mad_drift(series)
    assert res.is_anomaly is True
    assert res.method == "page_hinkley_drift"

    nan_tail = series + [float("nan")]
    bad = det.detect_ewma_mad_drift(nan_tail)
    assert bad.is_anomaly is False
    assert bad.method == "invalid_data"


def test_alerts_rejects_nan_tail_without_500() -> None:
    class NaNProvider:
        def series(self, metric: str, device: str, lookback_minutes: int) -> list[float]:
            if metric == "network_latency_ms":
                return [40.0] * 20 + [40.0 + 7.5 * k for k in range(1, 11)] + [float("nan")]
            return [0.2] * 31

    app.dependency_overrides[get_metrics_provider] = lambda: NaNProvider()
    try:
        client = TestClient(app)
        resp = client.get("/alerts?device=r2")
        assert resp.status_code == 200
        assert resp.json() == []
    finally:
        app.dependency_overrides.clear()


def test_multivariate_pinned_reference_survives_long_incident() -> None:
    sim = MultiNodeTelemetrySimulator(seed=11)
    for _ in range(25):
        sim.step_all()
    gen = sim.devices["r2"]
    mv = MultivariateAnomalyDetector(baseline_window=20)
    mv.fit_reference(
        [s.latency_ms for s in gen.samples],
        [s.loss_pct for s in gen.samples],
        [s.jitter_ms for s in gen.samples],
        [s.utilization_pct for s in gen.samples],
        [s.queue_drops for s in gen.samples],
    )

    sim.set_scenario("diurnal_burst")
    for _ in range(30):
        sim.step_all()
    benign = mv.detect_multivariate(
        [s.latency_ms for s in gen.samples],
        [s.loss_pct for s in gen.samples],
        [s.jitter_ms for s in gen.samples],
        [s.utilization_pct for s in gen.samples],
        [s.queue_drops for s in gen.samples],
    )
    assert benign.is_anomaly is False

    sim.set_scenario("sudden_spike")
    for _ in range(40):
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


def test_live_remediate_auth_inflight_lock_and_rollback_timeout(monkeypatch) -> None:
    monkeypatch.delenv("REMEDIATE_API_TOKEN", raising=False)
    monkeypatch.delenv("ALLOW_UNAUTHENTICATED_DEV", raising=False)
    client = TestClient(app)

    denied = client.post("/remediate", json={"symptom": "high_latency", "dry_run": False, "canary": True})
    assert denied.status_code == 401

    monkeypatch.setenv("REMEDIATE_API_TOKEN", "prod-secret")
    api_app._LAST_REMEDIATED_AT.clear()
    api_app._IN_FLIGHT_INTENTS.clear()

    entered = threading.Event()
    release = threading.Event()

    def slow_run(cmd, check, capture_output, text, timeout):
        entered.set()
        release.wait(timeout=2)
        return api_app.subprocess.CompletedProcess(cmd, 0, "ok", "")

    monkeypatch.setattr(api_app.subprocess, "run", slow_run)
    results: list[int] = []

    def first_call() -> None:
        r = client.post(
            "/remediate",
            headers={"X-API-Token": "prod-secret"},
            json={"symptom": "high_latency", "dry_run": False, "canary": True},
        )
        results.append(r.status_code)

    t = threading.Thread(target=first_call)
    t.start()
    assert entered.wait(timeout=2)
    concurrent = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert concurrent.status_code == 409
    release.set()
    t.join(timeout=2)
    assert results == [200]

    cooldown = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert cooldown.status_code == 429

    # Rollback timeout during failed live apply must still return original RemediateResult
    api_app._LAST_REMEDIATED_AT.clear()
    calls = {"n": 0}

    def fail_then_timeout(cmd, check, capture_output, text, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return api_app.subprocess.CompletedProcess(cmd, 2, "", "apply err")
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(api_app.subprocess, "run", fail_then_timeout)
    rb_res = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert rb_res.status_code == 200
    assert rb_res.json()["return_code"] == 2
    assert rb_res.json()["auto_rollback_triggered"] is True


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



def test_remediate_resource_serialization_timeout_backup_skip_and_rescue(monkeypatch) -> None:
    monkeypatch.setenv("REMEDIATE_API_TOKEN", "prod-secret")
    api_app._LAST_REMEDIATED_AT.clear()
    api_app._IN_FLIGHT_INTENTS.clear()
    api_app._IN_FLIGHT_RESOURCES.clear()
    api_app.AUDIT_LOG.clear()
    client = TestClient(app)

    # 1. Overlapping router resource collision across distinct intents even with force=True
    entered = threading.Event()
    release = threading.Event()

    def slow_first(cmd, check, capture_output, text, timeout):
        entered.set()
        release.wait(timeout=2)
        return api_app.subprocess.CompletedProcess(cmd, 0, "ok", "")

    monkeypatch.setattr(api_app.subprocess, "run", slow_first)
    done: list[int] = []
    t = threading.Thread(
        target=lambda: done.append(
            client.post(
                "/remediate",
                headers={"X-API-Token": "prod-secret"},
                json={"symptom": "high_latency", "dry_run": False, "canary": True},
            ).status_code
        )
    )
    t.start()
    assert entered.wait(timeout=2)
    colliding = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "packet_loss", "dry_run": False, "canary": True, "force": True},
    )
    assert colliding.status_code == 409
    release.set()
    t.join(timeout=2)
    assert done == [200]

    # 2. Live timeout invokes automatic rollback, logs TIMEOUT in AUDIT_LOG, and returns 504
    api_app._LAST_REMEDIATED_AT.clear()
    rb_calls = {"n": 0}

    def timeout_then_rollback(cmd, check, capture_output, text, timeout):
        rb_calls["n"] += 1
        if rb_calls["n"] == 1:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return api_app.subprocess.CompletedProcess(cmd, 0, "restored", "")

    monkeypatch.setattr(api_app.subprocess, "run", timeout_then_rollback)
    t_res = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert t_res.status_code == 504
    assert rb_calls["n"] == 2
    assert api_app.AUDIT_LOG[0]["status"] == "TIMEOUT"
    assert api_app.AUDIT_LOG[0]["ok"] is False

    # 3. Backup failure before apply skips automatic rollback
    backup_calls = {"n": 0}

    def fail_backup(cmd, check, capture_output, text, timeout):
        backup_calls["n"] += 1
        return api_app.subprocess.CompletedProcess(cmd, 2, "SAMN_BACKUP_FAILED", "")

    monkeypatch.setattr(api_app.subprocess, "run", fail_backup)
    b_res = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert b_res.status_code == 200
    assert backup_calls["n"] == 1
    assert b_res.json()["auto_rollback_triggered"] is False

    # 4. Playbook rescue restore reports ROLLBACK and does not set cooldown
    api_app._LAST_REMEDIATED_AT.clear()

    def rescued_run(cmd, check, capture_output, text, timeout):
        return api_app.subprocess.CompletedProcess(cmd, 0, "SAMN_RESCUE_RESTORED", "")

    monkeypatch.setattr(api_app.subprocess, "run", rescued_run)
    r_res = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True},
    )
    assert r_res.status_code == 200
    assert r_res.json()["auto_rollback_triggered"] is True
    assert api_app.AUDIT_LOG[0]["status"] == "ROLLBACK"
    assert api_app.AUDIT_LOG[0]["ok"] is False
    assert "high_latency" not in api_app._LAST_REMEDIATED_AT



def test_alerts_no_false_positive_without_source_reference_and_manual_rollback_serializes(monkeypatch) -> None:
    class SteadyHighDevice:
        def series(self, metric: str, device: str, lookback_minutes: int) -> list[float]:
            if metric == "network_latency_ms":
                return [120.0] * 30
            return [0.0] * 30

    app.dependency_overrides[get_metrics_provider] = lambda: SteadyHighDevice()
    try:
        client = TestClient(app)
        resp = client.get("/alerts?device=custom-edge-9")
        assert resp.status_code == 200
        assert resp.json() == []
    finally:
        app.dependency_overrides.clear()

    # Manual rollback collides 409 with in-flight live apply on same resource
    monkeypatch.setenv("REMEDIATE_API_TOKEN", "prod-secret")
    api_app._LAST_REMEDIATED_AT.clear()
    api_app._IN_FLIGHT_INTENTS.clear()
    api_app._IN_FLIGHT_RESOURCES.clear()
    entered = threading.Event()
    release = threading.Event()

    def slow_apply(cmd, check, capture_output, text, timeout):
        entered.set()
        release.wait(timeout=2)
        return api_app.subprocess.CompletedProcess(cmd, 0, "ok", "")

    monkeypatch.setattr(api_app.subprocess, "run", slow_apply)
    client = TestClient(app)
    done: list[int] = []
    th = threading.Thread(
        target=lambda: done.append(
            client.post(
                "/remediate",
                headers={"X-API-Token": "prod-secret"},
                json={"symptom": "high_latency", "dry_run": False, "canary": True},
            ).status_code
        )
    )
    th.start()
    assert entered.wait(timeout=2)
    rb_conflict = client.post(
        "/remediate",
        headers={"X-API-Token": "prod-secret"},
        json={"symptom": "high_latency", "dry_run": False, "canary": True, "rollback": True},
    )
    assert rb_conflict.status_code == 409
    release.set()
    th.join(timeout=2)
    assert done == [200]



def test_correlator_ignores_non_positive_severity_entries() -> None:
    diag = localize_root_cause({"r1": 0.0, "r2": 82.0, "r3": -1.0})
    assert diag is not None
    assert diag.root_cause_node == "r2"
    assert diag.affected_devices == ["r2"]
