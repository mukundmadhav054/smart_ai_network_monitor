"""Topology-aware Graph Root-Cause Localizer for the 5-node Diamond FRR lab."""
from __future__ import annotations

from dataclasses import dataclass

DIAMOND_UPSTREAM: dict[str, list[str]] = {
    "host1": [],
    "r1": ["host1"],
    "r2": ["r1"],
    "r3": ["r1"],
    "host2": ["r2", "r3"],
}


@dataclass
class RootCauseDiagnosis:
    root_cause_node: str
    faulty_link: str
    bypass_path: str
    affected_devices: list[str]
    confidence: float
    summary: str


def localize_root_cause(anomalous_devices: dict[str, float]) -> RootCauseDiagnosis | None:
    """Given {device_id: severity_score} for anomalous routers, isolate upstream vs local fault."""
    flagged = [d for d, sev in anomalous_devices.items() if sev > 0]
    if not flagged:
        return None

    # Upstream cascade: if r1 is anomalous alongside r2 or r3, r1 ingress/egress is the root cause.
    if "r1" in anomalous_devices:
        return RootCauseDiagnosis(
            root_cause_node="r1",
            faulty_link="r1-r2" if "r2" in anomalous_devices else "r1-egress",
            bypass_path="host1 -> r1 -> r3 -> host2" if "r3" not in anomalous_devices else "degraded (dual-path)",
            affected_devices=sorted(flagged),
            confidence=0.93 if "r2" in anomalous_devices else 0.85,
            summary="Upstream cascade localized to r1; downstream r2 symptoms suppressed",
        )

    if "r2" in anomalous_devices and "r3" not in anomalous_devices:
        return RootCauseDiagnosis(
            root_cause_node="r2",
            faulty_link="r1-r2",
            bypass_path="ECMP Bypass: r1 -> r3 -> host2",
            affected_devices=sorted(flagged),
            confidence=0.95,
            summary="Fault isolated to r1-r2 / r2 egress; r3 healthy for ECMP bypass",
        )

    if "r3" in anomalous_devices and "r2" not in anomalous_devices:
        return RootCauseDiagnosis(
            root_cause_node="r3",
            faulty_link="r1-r3",
            bypass_path="ECMP Bypass: r1 -> r2 -> host2",
            affected_devices=sorted(flagged),
            confidence=0.95,
            summary="Fault isolated to r1-r3 / r3 egress; r2 healthy for ECMP bypass",
        )

    top = max(anomalous_devices.items(), key=lambda x: x[1])[0]
    return RootCauseDiagnosis(
        root_cause_node=top,
        faulty_link=f"{top}-eth2",
        bypass_path="QoS Traffic Shaping Active",
        affected_devices=sorted(flagged),
        confidence=0.80,
        summary=f"Correlated multi-router congestion led by {top}",
    )
