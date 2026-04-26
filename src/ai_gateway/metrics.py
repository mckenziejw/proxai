from prometheus_client import Counter, Gauge, Histogram

REQUEST_COUNT = Counter(
    "gateway_requests_total", "Total gateway requests",
    ["route", "provider", "status"],
)
UPSTREAM_LATENCY = Histogram(
    "gateway_upstream_latency_seconds",
    "Full upstream round-trip latency (request sent → full response body received). "
    "Non-streaming requests only — for streaming requests see "
    "gateway_upstream_ttfb_seconds.",
    ["route", "provider"],
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
UPSTREAM_TTFB = Histogram(
    "gateway_upstream_ttfb_seconds",
    "Upstream time-to-first-byte (request sent → response headers received). "
    "Streaming requests only — for non-streaming see gateway_upstream_latency_seconds.",
    ["route", "provider"],
    # Streaming TTFB is typically a fraction of full latency; tighter
    # buckets capture meaningful percentiles without losing resolution
    # at the low end.
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
INFLIGHT = Gauge(
    "gateway_inflight", "In-flight requests per route",
    ["route"],
    # Sum across live workers in multiprocess mode (production runs
    # uvicorn with `--workers 4`; without this each scrape would only
    # see one worker's count).  Ignored when PROMETHEUS_MULTIPROC_DIR
    # is unset.
    multiprocess_mode="livesum",
)
RATE_LIMIT_HITS = Counter(
    "gateway_rate_limit_hits_total", "Total rate-limit rejections",
    ["kind"],  # 'rpm' or 'concurrency'
)
METERING_WRITE_FAILURES = Counter(
    "gateway_metering_write_failures_total", "Usage write failures",
)
