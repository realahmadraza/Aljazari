"""Timestamp formatting helpers shared by the media pipeline."""


def seconds_to_timestamp(seconds: float) -> str:
    """Seconds → 'MM:SS' or 'HH:MM:SS' (chunk timestamp format)."""
    total = int(seconds)
    h, m, s = total // 3600, (total % 3600) // 60, total % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def timestamp_to_seconds(ts: str) -> int:
    """'MM:SS' or 'HH:MM:SS' → total seconds (0 on parse failure)."""
    try:
        parts = [int(p) for p in ts.strip().split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        pass
    return 0


def ms_to_vtt_time(ms: int) -> str:
    """Milliseconds → WebVTT cue time 'HH:MM:SS.mmm'."""
    ms = max(int(ms), 0)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{milli:03d}"
