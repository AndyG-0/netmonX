"""Every asus_*/netmonx_* metric referenced in dashboards, rules, digest and seed must exist."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from prometheus_client.registry import CollectorRegistry

from netmon_collector.metrics import METRICS, BuildInfoCollector, IspPlanCollector
from netmon_collector.selfmetrics import SelfMetrics

ROOT = Path(__file__).resolve().parents[2]
TOKEN_RE = re.compile(r"\b(?:asus|netmonx)_[a-z0-9_]+")

PROM_RULE_FILES = sorted((ROOT / "config/prometheus/rules").glob("*.yml"))
DASHBOARD_FILES = sorted((ROOT / "dashboards").glob("*.json"))
ALERT_RULE_FILE = ROOT / "config/grafana/provisioning/alerting/rules.yml"
DIGEST_FILE = ROOT / "collector/netmon_collector/digest.py"
SEED_FILE = ROOT / "collector/netmon_collector/preview/seed.py"

SCANNED_FILES = [
    *DASHBOARD_FILES,
    ALERT_RULE_FILE,
    *PROM_RULE_FILES,
    DIGEST_FILE,
    SEED_FILE,
]

# Metrics pushed to the Pushgateway by scripts/lan-speed.sh (not defined in Python).
PUSHGATEWAY_METRICS = frozenset(
    {
        "netmonx_lan_speed_bits",
        "netmonx_lan_speed_timestamp_seconds",
    }
)

# Non-metric tokens matched by TOKEN_RE.
IGNORED_TOKENS = frozenset(
    {
        "netmonx_collector_",  # SKIP regex prefix in preview/seed.py
    }
)


def _known_metrics() -> tuple[set[str], set[str]]:
    """Return (valid exported names, counter base names that must use _total)."""
    valid: set[str] = set()
    bare_counters: set[str] = set()

    for name, (kind, _) in METRICS.items():
        if kind == "counter":
            bare_counters.add(name)
            valid.add(f"{name}_total")
        else:
            valid.add(name)

    registry = CollectorRegistry()
    SelfMetrics().register(registry)
    registry.register(BuildInfoCollector("0"))
    registry.register(IspPlanCollector(1, 1))
    for family in registry.collect():
        if family.type == "counter":
            bare_counters.add(family.name)
            valid.add(f"{family.name}_total")
        elif family.type == "histogram":
            valid.update({f"{family.name}_bucket", f"{family.name}_sum", f"{family.name}_count"})
        else:
            valid.add(family.name)

    for path in PROM_RULE_FILES:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for group in doc.get("groups", []):
            for rule in group.get("rules", []):
                if record := rule.get("record"):
                    valid.add(record)

    valid.update(PUSHGATEWAY_METRICS)
    return valid, bare_counters


def _find_tokens(paths: list[Path]) -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for path in paths:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in TOKEN_RE.finditer(line):
                found.append((path, lineno, match.group(0)))
    return found


def unused_metrics() -> list[str]:
    """Metrics in METRICS not referenced by any dashboard, alert/recording rule or digest."""
    used: set[str] = set()
    for _, _, token in _find_tokens([*DASHBOARD_FILES, ALERT_RULE_FILE, *PROM_RULE_FILES, DIGEST_FILE]):
        if token in METRICS:
            used.add(token)
        elif token.endswith("_total"):
            base = token.removesuffix("_total")
            if base in METRICS:
                used.add(base)
    return sorted(set(METRICS) - used)


def test_metric_names_exist() -> None:
    valid, bare_counters = _known_metrics()
    problems: list[str] = []

    for path, lineno, token in _find_tokens(SCANNED_FILES):
        if token in IGNORED_TOKENS or token in valid:
            continue
        rel = path.relative_to(ROOT)
        if token in bare_counters:
            problems.append(f"{rel}:{lineno}: counter '{token}' must use '{token}_total'")
        else:
            problems.append(f"{rel}:{lineno}: unknown metric '{token}'")

    assert not problems, "Invalid metric references found:\n  " + "\n  ".join(problems)


if __name__ == "__main__":
    print("\n".join(unused_metrics()))
