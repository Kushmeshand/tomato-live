from __future__ import annotations

import threading
from collections import defaultdict


class MetricsRegistry:
    """Thread-safe, dependency-free Prometheus text exposition metrics registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_counts: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._hist_sums: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_buckets: dict[
            tuple[str, tuple[tuple[str, str], ...]], dict[float, int]
        ] = {}
        self._bucket_bounds = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
        self._help: dict[str, tuple[str, str]] = {}

    def _register(self, name: str, metric_type: str, help_text: str) -> None:
        self._help.setdefault(name, (metric_type, help_text))

    @staticmethod
    def _norm_labels(labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
        if not labels:
            return ()
        return tuple(sorted((str(k), str(v)) for k, v in labels.items()))

    def inc(
        self,
        name: str,
        help_text: str,
        amount: float = 1.0,
        labels: dict[str, str] | None = None,
    ) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            self._register(name, "counter", help_text)
            self._counters[key] += amount

    def set_gauge(
        self,
        name: str,
        help_text: str,
        value: float,
        labels: dict[str, str] | None = None,
    ) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            self._register(name, "gauge", help_text)
            self._gauges[key] = value

    def inc_gauge(
        self,
        name: str,
        help_text: str,
        delta: float = 1.0,
        labels: dict[str, str] | None = None,
    ) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            self._register(name, "gauge", help_text)
            self._gauges[key] += delta

    def observe(
        self,
        name: str,
        help_text: str,
        value: float,
        labels: dict[str, str] | None = None,
    ) -> None:
        key = (name, self._norm_labels(labels))
        with self._lock:
            self._register(name, "histogram", help_text)
            buckets = self._hist_buckets.setdefault(
                key, {b: 0 for b in self._bucket_bounds}
            )
            for bound in self._bucket_bounds:
                if value <= bound:
                    buckets[bound] += 1
            self._hist_counts[key] += 1
            self._hist_sums[key] += value

    @staticmethod
    def _fmt_labels(labels: tuple[tuple[str, str], ...], extra: tuple[str, str] | None = None) -> str:
        items = list(labels)
        if extra is not None:
            items.append(extra)
        if not items:
            return ""
        escaped = []
        for k, v in items:
            safe_v = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            escaped.append(f'{k}="{safe_v}"')
        return "{" + ",".join(escaped) + "}"

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            emitted_headers: set[str] = set()

            def _emit_header(name: str) -> None:
                if name in emitted_headers:
                    return
                mtype, htext = self._help.get(name, ("untyped", name))
                lines.append(f"# HELP {name} {htext}")
                lines.append(f"# TYPE {name} {mtype}")
                emitted_headers.add(name)

            for (name, labels), val in sorted(self._counters.items()):
                _emit_header(name)
                lines.append(f"{name}{self._fmt_labels(labels)} {val}")

            for (name, labels), val in sorted(self._gauges.items()):
                _emit_header(name)
                lines.append(f"{name}{self._fmt_labels(labels)} {val}")

            for (name, labels), buckets in sorted(self._hist_buckets.items()):
                _emit_header(name)
                for bound in self._bucket_bounds:
                    lbl = self._fmt_labels(labels, ("le", str(bound)))
                    lines.append(f"{name}_bucket{lbl} {buckets[bound]}")
                lbl_inf = self._fmt_labels(labels, ("le", "+Inf"))
                lines.append(f"{name}_bucket{lbl_inf} {self._hist_counts[(name, labels)]}")
                lines.append(f"{name}_sum{self._fmt_labels(labels)} {self._hist_sums[(name, labels)]:.6f}")
                lines.append(f"{name}_count{self._fmt_labels(labels)} {self._hist_counts[(name, labels)]}")

        return "\n".join(lines) + ("\n" if lines else "")

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._hist_counts.clear()
            self._hist_sums.clear()
            self._hist_buckets.clear()
            self._help.clear()


metrics = MetricsRegistry()
