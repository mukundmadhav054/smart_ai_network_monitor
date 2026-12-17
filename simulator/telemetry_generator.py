#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import random
import time
from collections import deque
from dataclasses import dataclass

from prometheus_client import Gauge, start_http_server

LATENCY_GAUGE = Gauge(
    "network_latency_ms",
    "Synthetic latency in milliseconds",
    ["device", "interface"],
)
LOSS_GAUGE = Gauge(
    "network_packet_loss_pct",
    "Synthetic packet loss percent",
    ["device", "interface"],
)
JITTER_GAUGE = Gauge(
    "network_jitter_ms",
    "Synthetic jitter in milliseconds",
    ["device", "interface"],
)
UTILIZATION_GAUGE = Gauge(
    "network_utilization_pct",
    "Synthetic interface utilization percent",
    ["device", "interface"],
)
QUEUE_DROPS_GAUGE = Gauge(
    "network_queue_drops",
    "Synthetic egress queue drops per interval",
    ["device", "interface"],
)


@dataclass
class TelemetrySample:
    timestamp: float
    device: str
    interface: str
    latency_ms: float
    loss_pct: float
    jitter_ms: float = 2.0
    utilization_pct: float = 35.0
    queue_drops: float = 0.0


class TelemetryGenerator:
    def __init__(
        self,
        device: str,
        interface: str = "eth2",
        history_size: int = 600,
        seed: int | None = None,
        baseline_latency_ms: float = 40.0,
        latency_jitter_ms: float = 4.0,
        baseline_loss_pct: float = 0.2,
        loss_jitter_pct: float = 0.1,
        incident_latency_ms: float = 120.0,
        incident_loss_pct: float = 3.0,
        emit_prometheus: bool = True,
    ) -> None:
        self.device = device
        self.interface = interface
        self.baseline_latency_ms = baseline_latency_ms
        self.latency_jitter_ms = latency_jitter_ms
        self.baseline_loss_pct = baseline_loss_pct
        self.loss_jitter_pct = loss_jitter_pct
        self.incident_latency_ms = incident_latency_ms
        self.incident_loss_pct = incident_loss_pct
        self.emit_prometheus = emit_prometheus
        self.rng = random.Random(seed)
        self.samples: deque[TelemetrySample] = deque(maxlen=history_size)
        self._tick = 0

    def _base_latency(self) -> float:
        return max(0.1, self.rng.normalvariate(self.baseline_latency_ms, self.latency_jitter_ms))

    def _base_loss(self) -> float:
        return max(0.0, self.rng.normalvariate(self.baseline_loss_pct, self.loss_jitter_pct))

    def step(
        self,
        incident: bool = False,
        *,
        drift_offset_ms: float = 0.0,
        diurnal_wave: bool = False,
    ) -> TelemetrySample:
        self._tick += 1
        diurnal_lat = 12.0 * math.sin(self._tick / 8.0) if diurnal_wave else 0.0
        diurnal_util = 25.0 * (0.5 + 0.5 * math.sin(self._tick / 8.0)) if diurnal_wave else 0.0

        latency = max(1.0, self._base_latency() + diurnal_lat + drift_offset_ms)
        loss = max(0.0, self._base_loss() + (0.015 * drift_offset_ms if drift_offset_ms > 10 else 0.0))
        jitter = max(0.2, abs(self.rng.normalvariate(2.2, 0.8)))
        utilization = min(99.0, max(5.0, self.rng.normalvariate(36.0 + diurnal_util, 4.0)))
        queue_drops = max(0.0, self.rng.normalvariate(0.3, 0.3))

        if incident:
            latency += self.incident_latency_ms
            loss += self.incident_loss_pct
            jitter += 14.0
            utilization = min(99.5, utilization + 48.0)
            queue_drops += self.rng.uniform(18.0, 42.0)

        if self.emit_prometheus:
            LATENCY_GAUGE.labels(device=self.device, interface=self.interface).set(latency)
            LOSS_GAUGE.labels(device=self.device, interface=self.interface).set(loss)
            JITTER_GAUGE.labels(device=self.device, interface=self.interface).set(jitter)
            UTILIZATION_GAUGE.labels(device=self.device, interface=self.interface).set(utilization)
            QUEUE_DROPS_GAUGE.labels(device=self.device, interface=self.interface).set(queue_drops)

        sample = TelemetrySample(
            timestamp=time.time(),
            device=self.device,
            interface=self.interface,
            latency_ms=latency,
            loss_pct=loss,
            jitter_ms=jitter,
            utilization_pct=utilization,
            queue_drops=queue_drops,
        )
        self.samples.append(sample)
        return sample

    def get_series(self, metric: str, device: str, lookback_seconds: int) -> list[float]:
        cutoff = time.time() - lookback_seconds
        values: list[float] = []
        for sample in self.samples:
            if sample.timestamp < cutoff:
                continue
            if sample.device != device:
                continue
            if metric == "network_latency_ms":
                values.append(sample.latency_ms)
            elif metric == "network_packet_loss_pct":
                values.append(sample.loss_pct)
            elif metric == "network_jitter_ms":
                values.append(sample.jitter_ms)
            elif metric == "network_utilization_pct":
                values.append(sample.utilization_pct)
            elif metric == "network_queue_drops":
                values.append(sample.queue_drops)
            else:
                raise ValueError(f"Unknown metric: {metric}")
        return values


class MultiNodeTelemetrySimulator:
    """Correlated 5-node Diamond FRR lab simulator (r1, r2, r3)."""

    def __init__(self, seed: int = 7) -> None:
        self.devices: dict[str, TelemetryGenerator] = {
            "r1": TelemetryGenerator(
                device="r1", interface="eth2", seed=seed, baseline_latency_ms=22.0, emit_prometheus=False
            ),
            "r2": TelemetryGenerator(
                device="r2", interface="eth2", seed=seed + 1, baseline_latency_ms=38.0, emit_prometheus=False
            ),
            "r3": TelemetryGenerator(
                device="r3", interface="eth2", seed=seed + 2, baseline_latency_ms=36.0, emit_prometheus=False
            ),
        }
        self.scenario = "normal"
        self.tick = 0

    def set_scenario(self, scenario: str) -> None:
        self.scenario = scenario
        self.tick = 0

    def step_all(self) -> dict[str, TelemetrySample]:
        self.tick += 1
        out: dict[str, TelemetrySample] = {}
        drift_r2 = min(140.0, self.tick * 7.5) if self.scenario == "slow_burn_drift" else 0.0
        diurnal = self.scenario == "diurnal_burst"

        out["r1"] = self.devices["r1"].step(
            incident=(self.scenario == "upstream_cascade"),
            diurnal_wave=diurnal,
        )
        out["r2"] = self.devices["r2"].step(
            incident=(self.scenario in ("sudden_spike", "upstream_cascade")),
            drift_offset_ms=drift_r2,
            diurnal_wave=diurnal,
        )
        out["r3"] = self.devices["r3"].step(
            incident=False,
            diurnal_wave=diurnal,
        )
        return out


def _incident_active(now: float, incident: bool, incident_every: int, incident_duration: int) -> bool:
    if incident:
        return True
    if incident_every <= 0 or incident_duration <= 0:
        return False
    return int(now) % incident_every < incident_duration


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthetic telemetry generator for Prometheus.")
    parser.add_argument("--device", default="r2", help="Device label value")
    parser.add_argument("--interface", default="eth2", help="Interface label value")
    parser.add_argument("--interval", type=float, default=1.0, help="Seconds between samples")
    parser.add_argument("--serve-port", type=int, default=9108, help="Prometheus metrics port")
    parser.add_argument("--incident", action="store_true", help="Force incident mode")
    parser.add_argument("--incident-every", type=int, default=0, help="Incident every N seconds")
    parser.add_argument("--incident-duration", type=int, default=15, help="Incident duration in seconds")
    parser.add_argument("--seed", type=int, default=7, help="Random seed for repeatability")
    args = parser.parse_args()

    generator = TelemetryGenerator(device=args.device, interface=args.interface, seed=args.seed)

    start_http_server(args.serve_port)
    print(f"Serving Prometheus metrics on :{args.serve_port}")

    while True:
        now = time.time()
        incident_on = _incident_active(now, args.incident, args.incident_every, args.incident_duration)
        generator.step(incident=incident_on)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
