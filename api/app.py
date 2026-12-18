from __future__ import annotations

import logging
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Protocol

import httpx
import yaml
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from prometheus_client import Counter, make_asgi_app
from pydantic import BaseModel, Field

from anomaly.correlator import localize_root_cause
from anomaly.detector import AnomalyDetector, MultivariateAnomalyDetector
from api.workbench import render_aiops_workbench_html
from simulator.telemetry_generator import MultiNodeTelemetrySimulator

REPO_ROOT = Path(__file__).resolve().parents[1]

PROM_BASE_URL = os.getenv("PROMETHEUS_BASE_URL", "http://localhost:9090")
LATENCY_METRIC = os.getenv("PROMETHEUS_LATENCY_METRIC", "network_latency_ms")
LOSS_METRIC = os.getenv("PROMETHEUS_LOSS_METRIC", "network_packet_loss_pct")
DEFAULT_DEVICE = os.getenv("SIMULATOR_DEVICE_ID", "r2")
LOOKBACK_MINUTES = int(os.getenv("ALERT_LOOKBACK_MINUTES", "5"))
REMEDIATE_API_TOKEN = os.getenv("REMEDIATE_API_TOKEN", "")
ENVIRONMENT = os.getenv("ENVIRONMENT", os.getenv("ENV", "dev")).lower()
COOLDOWN_SECONDS = int(os.getenv("REMEDIATE_COOLDOWN_SECONDS", "30"))

ANSIBLE_INVENTORY = str((REPO_ROOT / "ansible/inventory/hosts.yml").resolve())
DEFAULT_PLAYBOOK = str((REPO_ROOT / "ansible/playbooks/remediate_latency.yml").resolve())
DEFAULT_CANARY_LIMIT = "r2"

INTENTS_PATH = REPO_ROOT / "intent/intents.yml"

ALERTS_TOTAL = Counter("samn_alerts_total", "Alerts emitted", ["metric", "device"])
REMEDIATIONS_TOTAL = Counter("samn_remediations_total", "Remediations invoked", ["status"])

LOG = logging.getLogger("samn_api")
PROM_CLIENT = httpx.Client(timeout=10.0)
DEVICE_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
IFACE_PATTERN = re.compile(r"^[A-Za-z0-9_./-]+$")
BW_PATTERN = re.compile(r"^\d+(kbit|mbit|gbit)$", re.IGNORECASE)


class MetricsProvider(Protocol):
    def series(self, metric: str, device: str, lookback_minutes: int) -> list[float]:
        ...


@dataclass
class PrometheusMetricsProvider:
    base_url: str

    def series(self, metric: str, device: str, lookback_minutes: int) -> list[float]:
        if not DEVICE_PATTERN.fullmatch(device):
            raise HTTPException(status_code=400, detail="Invalid device identifier")
        end = time.time()
        start = end - (lookback_minutes * 60)
        step = max(5, int((lookback_minutes * 60) / 30))
        query = f'avg by (device) ({metric}{{device="{device}"}})'

        url = f"{self.base_url}/api/v1/query_range"
        params = {"query": query, "start": start, "end": end, "step": step}
        resp = PROM_CLIENT.get(url, params=params)
        resp.raise_for_status()

        payload = resp.json()
        if payload.get("status") != "success":
            raise HTTPException(status_code=502, detail="Prometheus query failed")
        results = payload.get("data", {}).get("result", [])
        if len(results) > 1:
            raise HTTPException(status_code=502, detail="Prometheus query returned multiple series")
        if not results:
            return []
        values = results[0].get("values", [])
        return [float(v[1]) for v in values]


@dataclass(frozen=True)
class IntentMatch:
    key: str
    definition: dict

    @property
    def severity(self) -> str:
        return str(self.definition.get("severity", "warning"))


class IntentStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._intents = self._load()

    def _load(self) -> dict:
        data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        return data or {}

    def get(self, symptom: str) -> dict | None:
        return self._intents.get(symptom)

    def match(self, symptom: str) -> IntentMatch | None:
        exact = self.get(symptom)
        if exact is not None:
            return IntentMatch(key=symptom, definition=exact)

        for key, definition in self._intents.items():
            for pattern in definition.get("match", []):
                try:
                    if re.fullmatch(str(pattern), symptom, flags=re.IGNORECASE):
                        return IntentMatch(key=str(key), definition=definition)
                except re.error as exc:
                    raise HTTPException(
                        status_code=500,
                        detail=f"Invalid intent match pattern for {key}",
                    ) from exc
        return None


def _resolve_playbook(playbook_path: str | None = None) -> str:
    configured = playbook_path or DEFAULT_PLAYBOOK
    playbook = Path(configured)
    if not playbook.is_absolute():
        playbook = REPO_ROOT / playbook
    playbook = playbook.resolve()

    try:
        playbook.relative_to(REPO_ROOT)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Playbook path must stay within repository") from exc

    if not playbook.is_file():
        raise HTTPException(status_code=404, detail="Playbook not found")
    return str(playbook)


def _validate_qos_vars(extra_vars: dict) -> None:
    iface = str(extra_vars.get("interface", "eth2"))
    bw = str(extra_vars.get("bandwidth_limit", "100mbit"))
    prio = int(extra_vars.get("priority", 1))
    if not IFACE_PATTERN.fullmatch(iface):
        raise HTTPException(status_code=400, detail="Invalid interface name in intent")
    if not BW_PATTERN.fullmatch(bw):
        raise HTTPException(status_code=400, detail="Invalid bandwidth_limit format")
    if not 1 <= prio <= 8:
        raise HTTPException(status_code=400, detail="Priority must be between 1 and 8")


def _serialize_extra_vars(extra_vars: dict) -> str:
    safe_vars: dict[str, object] = {}
    for key, value in extra_vars.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)):
            raise HTTPException(status_code=400, detail="Invalid variable name")
        if not isinstance(value, (str, int, float, bool)):
            raise HTTPException(status_code=400, detail="Invalid variable type")
        safe_vars[str(key)] = value

    with tempfile.NamedTemporaryFile(
        mode="w",
        prefix="samn_vars_",
        suffix=".yml",
        delete=False,
    ) as handle:
        yaml.safe_dump(safe_vars, handle)
        return handle.name


def get_metrics_provider() -> MetricsProvider:
    return PrometheusMetricsProvider(base_url=PROM_BASE_URL)


def get_intent_store() -> IntentStore:
    return IntentStore(INTENTS_PATH)


def _check_remediate_auth(
    x_api_token: str | None,
    *,
    dry_run: bool,
) -> None:
    token = os.getenv("REMEDIATE_API_TOKEN", REMEDIATE_API_TOKEN)
    env = os.getenv("ENVIRONMENT", ENVIRONMENT).lower()
    allow_dev = os.getenv("ALLOW_UNAUTHENTICATED_DEV", "false").lower() == "true"

    if not token:
        if env != "dev" or (not dry_run and not allow_dev):
            raise HTTPException(
                status_code=401,
                detail="REMEDIATE_API_TOKEN required for live remediation or non-dev environments",
            )
        return

    if not x_api_token or not secrets.compare_digest(x_api_token, token):
        raise HTTPException(status_code=401, detail="Unauthorized")


SIMULATOR = MultiNodeTelemetrySimulator(seed=7)
SIM_LOCK = threading.Lock()
for _ in range(26):
    SIMULATOR.step_all()

detector = AnomalyDetector()
MV_DETECTORS: dict[str, MultivariateAnomalyDetector] = {}
for _dev, _gen in SIMULATOR.devices.items():
    _mv = MultivariateAnomalyDetector()
    _samples = list(_gen.samples)
    _mv.fit_reference(
        [s.latency_ms for s in _samples],
        [s.loss_pct for s in _samples],
        [s.jitter_ms for s in _samples],
        [s.utilization_pct for s in _samples],
        [s.queue_drops for s in _samples],
    )
    MV_DETECTORS[_dev] = _mv

# Pinned per-(source_id, device) healthy baselines for EWMA-MAD drift checks.
# Never falls back to the demo simulator baseline for arbitrary Prometheus providers.
PINNED_ALERT_REFERENCES: dict[tuple[int, str], list[float]] = {}

REMEDIATE_LOCK = threading.Lock()
_IN_FLIGHT_INTENTS: set[str] = set()
_IN_FLIGHT_RESOURCES: set[str] = set()
_LAST_REMEDIATED_AT: dict[str, float] = {}
AUDIT_LOG: deque[dict] = deque(maxlen=100)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not REMEDIATE_API_TOKEN:
        LOG.warning(
            "REMEDIATE_API_TOKEN is not set; live /remediate mutations fail closed in %s mode",
            ENVIRONMENT,
        )
    yield
    PROM_CLIENT.close()


app = FastAPI(title="Smart AI Network Monitor API", version="0.2.0", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


class Alert(BaseModel):
    device: str
    metric: str
    current: float
    method: str
    score: float | None
    intent: str
    severity: str
    message: str


class RemediateRequest(BaseModel):
    symptom: str = Field(..., description="Intent key, e.g. high_latency or packet_loss")
    dry_run: bool = True
    canary: bool = True
    rollback: bool = False
    force: bool = False


class RemediateResult(BaseModel):
    command: list[str]
    return_code: int
    stdout: str
    stderr: str
    auto_rollback_triggered: bool = False


class ScenarioRequest(BaseModel):
    scenario: str


@app.get("/", response_class=HTMLResponse)
def workbench_ui() -> HTMLResponse:
    return HTMLResponse(render_aiops_workbench_html())


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/audit")
def audit_log() -> list[dict]:
    return list(AUDIT_LOG)


@app.post("/api/scenario")
def set_scenario(req: ScenarioRequest) -> dict:
    allowed = {"normal", "sudden_spike", "slow_burn_drift", "diurnal_burst", "upstream_cascade"}
    if req.scenario not in allowed:
        raise HTTPException(status_code=400, detail=f"Unknown scenario: {req.scenario}")
    with SIM_LOCK:
        SIMULATOR.set_scenario(req.scenario)
        steps = 18 if req.scenario == "slow_burn_drift" else 4
        for _ in range(steps):
            SIMULATOR.step_all()
        return {"scenario": SIMULATOR.scenario, "tick": SIMULATOR.tick}


@app.get("/api/workbench")
def workbench_snapshot() -> dict:
    with SIM_LOCK:
        SIMULATOR.step_all()
        scenario = SIMULATOR.scenario
        snapshot = {dev: list(gen.samples) for dev, gen in SIMULATOR.devices.items()}

    severities: dict[str, float] = {}
    r2_det = None
    for dev, samples in snapshot.items():
        det = MV_DETECTORS[dev].detect_multivariate(
            [s.latency_ms for s in samples],
            [s.loss_pct for s in samples],
            [s.jitter_ms for s in samples],
            [s.utilization_pct for s in samples],
            [s.queue_drops for s in samples],
        )
        if dev == "r2":
            r2_det = det
        if det.is_anomaly:
            severities[dev] = det.severity_score

    rca = localize_root_cause(severities)
    r2_samples = snapshot["r2"]
    return {
        "scenario": scenario,
        "r2_detection": asdict(r2_det) if r2_det else {},
        "root_cause": asdict(rca) if rca else None,
        "series": {
            "latency_ms": [round(s.latency_ms, 2) for s in r2_samples[-40:]],
            "loss_pct": [round(s.loss_pct, 2) for s in r2_samples[-40:]],
        },
        "audit_log": list(AUDIT_LOG),
    }


@app.get("/alerts", response_model=list[Alert])
def alerts(
    metrics: Annotated[MetricsProvider, Depends(get_metrics_provider)],
    intents: Annotated[IntentStore, Depends(get_intent_store)],
    device: str | None = None,
) -> list[Alert]:
    device_id = device or DEFAULT_DEVICE
    latency_series = metrics.series(LATENCY_METRIC, device_id, LOOKBACK_MINUTES)
    loss_series = metrics.series(LOSS_METRIC, device_id, LOOKBACK_MINUTES)

    alerts_out: list[Alert] = []

    latency_result = detector.detect(latency_series)
    if not latency_result.is_anomaly and latency_result.method != "invalid_data" and len(latency_series) >= 12:
        source_ref = getattr(metrics, "healthy_reference", None)
        ref_vals = (
            source_ref(LATENCY_METRIC, device_id)
            if callable(source_ref)
            else PINNED_ALERT_REFERENCES.get((id(metrics), device_id))
        )
        drift_result = detector.detect_ewma_mad_drift(latency_series, reference_values=ref_vals)
        if drift_result.is_anomaly:
            latency_result = drift_result

    if latency_result.is_anomaly and latency_series:
        intent_key = "high_latency"
        intent_match = intents.match(intent_key) or IntentMatch(intent_key, {})
        ALERTS_TOTAL.labels(metric="latency", device=device_id).inc()
        alerts_out.append(
            Alert(
                device=device_id,
                metric=LATENCY_METRIC,
                current=float(latency_series[-1]),
                method=latency_result.method,
                score=latency_result.score,
                intent=intent_key,
                severity=intent_match.severity,
                message=latency_result.message,
            )
        )

    loss_result = detector.detect(loss_series)
    if loss_result.is_anomaly and loss_series:
        intent_key = "packet_loss"
        intent_match = intents.match(intent_key) or IntentMatch(intent_key, {})
        ALERTS_TOTAL.labels(metric="loss", device=device_id).inc()
        alerts_out.append(
            Alert(
                device=device_id,
                metric=LOSS_METRIC,
                current=float(loss_series[-1]),
                method=loss_result.method,
                score=loss_result.score,
                intent=intent_key,
                severity=intent_match.severity,
                message=loss_result.message,
            )
        )

    return alerts_out


def _build_ansible_command(
    playbook: str,
    extra_vars_path: str,
    dry_run: bool,
    canary: bool,
) -> list[str]:
    cmd = ["ansible-playbook", "-i", ANSIBLE_INVENTORY, playbook]
    if dry_run:
        cmd.append("--check")
    if canary:
        cmd += ["--limit", DEFAULT_CANARY_LIMIT]
    cmd += ["-e", f"@{extra_vars_path}"]
    return cmd


@app.post("/remediate", response_model=RemediateResult)
def remediate(
    request: RemediateRequest,
    intents: Annotated[IntentStore, Depends(get_intent_store)],
    x_api_token: Annotated[str | None, Header(alias="X-API-Token")] = None,
) -> RemediateResult:
    _check_remediate_auth(x_api_token, dry_run=request.dry_run)
    LOG.info("Remediation requested", extra={"intent": request.symptom, "dry_run": request.dry_run})
    intent_match = intents.match(request.symptom)
    if not intent_match:
        raise HTTPException(status_code=404, detail="Unknown intent")

    intent = intent_match.definition
    playbook = _resolve_playbook(intent.get("playbook"))
    extra_vars = intent.get("vars", {}).copy()
    _validate_qos_vars(extra_vars)
    target_scope = DEFAULT_CANARY_LIMIT if request.canary else str(intent.get("targets", "routers"))
    resource_key = f"{target_scope}/{extra_vars.get('interface', 'eth2')}"

    admit_live = not request.dry_run and not request.rollback
    serialize_resource = not request.dry_run
    if serialize_resource:
        with REMEDIATE_LOCK:
            if resource_key in _IN_FLIGHT_RESOURCES or (admit_live and intent_match.key in _IN_FLIGHT_INTENTS):
                raise HTTPException(
                    status_code=409,
                    detail=f"Remediation already in flight for {intent_match.key} ({resource_key})",
                )
            if admit_live and not request.force:
                last_ts = _LAST_REMEDIATED_AT.get(intent_match.key, 0.0)
                if time.time() - last_ts < COOLDOWN_SECONDS:
                    raise HTTPException(
                        status_code=429,
                        detail=f"Cooldown circuit breaker active for {intent_match.key}",
                    )
            if admit_live:
                _IN_FLIGHT_INTENTS.add(intent_match.key)
            _IN_FLIGHT_RESOURCES.add(resource_key)

    try:
        extra_vars.update(
            {
                "intent": intent_match.key,
                "severity": intent_match.severity,
                "dry_run": request.dry_run,
                "canary": request.canary,
                "rollback": request.rollback,
            }
        )

        extra_vars_path = _serialize_extra_vars(extra_vars)
        cmd = _build_ansible_command(
            playbook=playbook,
            extra_vars_path=extra_vars_path,
            dry_run=request.dry_run,
            canary=request.canary,
        )

        timeout_exc: subprocess.TimeoutExpired | None = None
        result_rc = 124
        stdout = ""
        stderr = ""
        try:
            result = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
            result_rc = result.returncode
            stdout = result.stdout or ""
            stderr = result.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timeout_exc = exc
            REMEDIATIONS_TOTAL.labels(status="timeout").inc()
            stdout = exc.stdout.decode("utf-8", errors="ignore") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", errors="ignore") if isinstance(exc.stderr, bytes) else (exc.stderr or "Remediation timed out")
        finally:
            try:
                Path(extra_vars_path).unlink(missing_ok=True)
            except OSError:
                pass

        combined_out = f"{stdout}\n{stderr}"
        apply_phase_reached = (
            "PLAY [Apply and verify QoS remediation]" in combined_out
            or "TASK [Render QoS configuration" in combined_out
            or "TASK [Copy config to remote device]" in combined_out
        )
        backup_failed_before_apply = not apply_phase_reached and (
            ("SAMN_BACKUP_FAILED" in combined_out)
            or (
                "Perform backup of running config" in combined_out
                and "SAMN_BACKUP_OK" not in combined_out
            )
        )
        rescued = admit_live and timeout_exc is None and result_rc == 0 and ("SAMN_RESCUE_RESTORED" in stdout)

        auto_rollback = False
        rollback_note = ""
        if admit_live and (timeout_exc is not None or result_rc != 0) and not backup_failed_before_apply:
            auto_rollback = True
            rb_vars_path = _serialize_extra_vars({**extra_vars, "rollback": True})
            try:
                rb_cmd = _build_ansible_command(playbook, rb_vars_path, dry_run=False, canary=request.canary)
                rb_res = subprocess.run(rb_cmd, check=False, capture_output=True, text=True, timeout=120)
                rollback_note = (
                    "Auto-rollback succeeded" if rb_res.returncode == 0 else f"Auto-rollback failed (rc={rb_res.returncode})"
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                rollback_note = f"Auto-rollback errored ({type(exc).__name__})"
            finally:
                Path(rb_vars_path).unlink(missing_ok=True)

        applied_ok = timeout_exc is None and result_rc == 0 and not rescued
        if timeout_exc is None:
            status = "ok" if applied_ok else ("rollback" if rescued else "error")
            REMEDIATIONS_TOTAL.labels(status=status).inc()
        if admit_live and applied_ok:
            with REMEDIATE_LOCK:
                _LAST_REMEDIATED_AT[intent_match.key] = time.time()

        if timeout_exc is not None:
            if auto_rollback:
                slo_note = f"Timed out; {rollback_note}"
            elif backup_failed_before_apply:
                slo_note = "Timed out; pre-apply backup failed (rollback skipped)"
            else:
                slo_note = "Remediation timed out"
        elif backup_failed_before_apply:
            slo_note = "Pre-apply backup failed; automatic rollback skipped"
        elif rescued:
            slo_note = "Apply failed; playbook rescue restored previous configuration"
        elif auto_rollback:
            slo_note = rollback_note
        elif request.dry_run:
            slo_note = "Dry-run check-mode only (SLO not measured)"
        elif request.rollback:
            slo_note = "Manual rollback executed (SLO not measured)"
        else:
            slo_note = "Config applied (SLO check not run)"

        audit_status = (
            "TIMEOUT"
            if timeout_exc is not None
            else ("ROLLBACK" if (auto_rollback or rescued) else ("SUCCESS" if applied_ok else "FAILED"))
        )
        AUDIT_LOG.appendleft({
            "ts": time.strftime("%H:%M:%S"),
            "intent": intent_match.key,
            "dry_run": request.dry_run,
            "slo_note": slo_note,
            "status": audit_status,
            "ok": applied_ok,
        })

        if timeout_exc is not None:
            raise HTTPException(status_code=504, detail="Remediation timed out") from timeout_exc

        return RemediateResult(
            command=cmd,
            return_code=result_rc,
            stdout=stdout[-4000:],
            stderr=stderr[-4000:],
            auto_rollback_triggered=auto_rollback or rescued,
        )
    finally:
        if serialize_resource:
            with REMEDIATE_LOCK:
                if admit_live:
                    _IN_FLIGHT_INTENTS.discard(intent_match.key)
                _IN_FLIGHT_RESOURCES.discard(resource_key)
