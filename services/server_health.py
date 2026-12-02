"""Shared application and memory probes for the dashboard and scheduled report."""

from pathlib import Path
import platform
from time import monotonic

import psutil
import requests


INTERNAL_HEALTH_URL = "http://web:5000/health"
GIB = 1024 ** 3
MIB = 1024 ** 2


def start_swap_sample():
    try:
        return monotonic(), psutil.swap_memory().sout
    except (OSError, RuntimeError):
        return None


def memory_stall_percent():
    """Read the Linux 60-second share of time with all tasks stalled on memory."""
    try:
        lines = Path("/proc/pressure/memory").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("full "):
            for field in line.split():
                if field.startswith("avg60="):
                    return float(field.split("=", 1)[1])
    return None


def check_memory(swap_sample):
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    scope = "System"
    if Path("/.dockerenv").is_file():
        scope = "Docker VM" if "orbstack" in platform.release().lower() else "Docker host"
    swap_out_rate = None
    if swap_sample is not None:
        started, previous_bytes = swap_sample
        elapsed = monotonic() - started
        if elapsed >= 1 and swap.sout >= previous_bytes:
            swap_out_rate = (swap.sout - previous_bytes) / elapsed / MIB
    stalls = memory_stall_percent()
    low_headroom = memory.available < GIB
    exhausted = memory.available < 512 * MIB and (not swap.total or swap.free < 512 * MIB)
    sustained_stalls = stalls is not None and stalls >= 1
    fast_swap_out = swap_out_rate is not None and swap_out_rate >= 32
    pressured = low_headroom and (sustained_stalls or fast_swap_out and swap.free < GIB)
    status = "OK"
    alert = None
    detail = f"{scope} memory at {memory.percent}% with {memory.available / GIB:.1f} GiB available"
    if exhausted or pressured:
        status = "CRITICAL"
        reason = "sustained memory stalls" if sustained_stalls else (
            "low swap headroom" if swap.total and swap.free < 512 * MIB else
            "active swapping" if not exhausted else "no swap capacity"
        )
        alert = f"{detail} · {reason}"
    elif memory.percent > 80 or low_headroom or swap.percent >= 85:
        status = "WARNING"
        if swap.percent >= 85:
            detail += f" · swap {swap.percent}% used"
        alert = detail

    return {
        "status": status,
        "scope": scope,
        "total_gb": f"{memory.total / GIB:.1f}",
        "used_gb": f"{(memory.total - memory.available) / GIB:.1f}",
        "available_gb": f"{memory.available / GIB:.1f}",
        "usage_percent": memory.percent,
        "swap_total_gb": f"{swap.total / GIB:.1f}",
        "swap_used_gb": f"{swap.used / GIB:.1f}",
        "swap_free_gb": f"{swap.free / GIB:.1f}",
        "swap_percent": swap.percent,
        "swap_out_mib_s": round(swap_out_rate, 1) if swap_out_rate is not None else None,
    }, alert


def check_application():
    metrics = {"health_endpoint": INTERNAL_HEALTH_URL}
    started = monotonic()
    try:
        with requests.Session() as session:
            session.trust_env = False
            # The internal listener is HTTP. Match Docker's readiness probe and
            # tell the app its public traffic already terminates TLS at the edge.
            response = session.get(INTERNAL_HEALTH_URL, headers={"X-Forwarded-Proto": "https"},
                                   timeout=(2, 5), allow_redirects=False)
    except requests.RequestException as error:
        return {**metrics, "status": "CRITICAL", "error": str(error)}, f"App health check failed: {error}"
    duration = (monotonic() - started) * 1000
    metrics.update(http_status=response.status_code, response_time_ms=f"{duration:.0f}")
    if response.status_code != 200:
        return {**metrics, "status": "CRITICAL"}, f"App /health returned HTTP {response.status_code}"
    if duration > 2000:
        return {**metrics, "status": "WARNING"}, f"App response slow: {duration:.0f}ms"
    return {**metrics, "status": "OK"}, None
