"""采集时刻口径：把旧日期字符串与新带时区时刻解析成同一套可核验语义。

迁移期同时存在两种来源：

* 旧记录只有日期（如 ``2026-09-01``）。这种记录没有时分，也没有时区，
  只能作为 **日级佐证**。解析结果里的 ``instant`` 必须保持为 ``None``，
  绝不能用当天 00:00 冒充一次精确采集。
* 新记录携带带时区的时刻（如 ``2026-09-01T09:30:00+08:00``）。解析后保留
  原始偏移，同时归一出一个 UTC 瞬间，供排序、去重和精确片段计长使用。

``issue_compatibility_credential`` 为每个实际采集事件签发一份**采集时刻兼容
凭据**。凭据把"这条点能用来做什么、不能用来做什么"写死，迁徙验证只消费
凭据，不再自己猜日期字符串的含义。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable

DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PART_RE = re.compile(r"[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?")
OFFSET_TOKEN_RE = re.compile(r"(Z|[+-]\d{2}:?\d{2})$")

CREDENTIAL_SCHEMA = "capture-time-compat/v1"
MAX_OFFSET_MINUTES = 14 * 60


class CaptureTimeError(ValueError):
    """采集时刻无法按当前口径解释。``code`` 供接口层转成稳定的错误码。"""

    def __init__(self, message: str, code: str = "invalid_capture_time") -> None:
        super().__init__(message)
        self.code = code


def _offset_text(offset_minutes: int) -> str:
    sign = "+" if offset_minutes >= 0 else "-"
    absolute = abs(offset_minutes)
    return f"{sign}{absolute // 60:02d}:{absolute % 60:02d}"


def _raw_offset_token(raw: str) -> str | None:
    match = OFFSET_TOKEN_RE.search(raw)
    return match.group(1) if match else None


def utc_iso(value: datetime | None) -> str | None:
    """UTC 瞬间的稳定文本表示；毫秒仅在存在时输出。"""
    if value is None:
        return None
    value = value.astimezone(timezone.utc)
    timespec = "microseconds" if value.microsecond else "seconds"
    return value.isoformat(timespec=timespec).replace("+00:00", "Z")


@dataclass(frozen=True)
class CaptureTime:
    """一次采集时刻的可核验表示。"""

    raw: str
    kind: str                     # "date" | "instant"
    precision: str                # "day" | "minute" | "second"
    instant: datetime | None      # UTC aware；日期型记录必须为 None
    local_datetime: datetime | None
    capture_date: date | None
    offset_minutes: int | None
    offset_text: str | None
    raw_offset_text: str | None
    time_of_day_known: bool
    issues: tuple[str, ...] = ()

    @property
    def timezone_present(self) -> bool:
        return self.offset_minutes is not None

    @property
    def date_text(self) -> str | None:
        return self.capture_date.isoformat() if self.capture_date else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw,
            "kind": self.kind,
            "precision": self.precision,
            "date": self.date_text,
            "instant_utc": utc_iso(self.instant),
            "local_time": (
                self.local_datetime.isoformat(timespec="seconds")
                if self.local_datetime else None
            ),
            "time_of_day_known": self.time_of_day_known,
            "assumed_midnight": False,
            "timezone": {
                "present": self.timezone_present,
                "offset": self.offset_text,
                "raw_offset": self.raw_offset_text,
                "offset_minutes": self.offset_minutes,
            },
            "issues": list(self.issues),
        }


def parse_capture_time(
    raw: str | None,
    *,
    allow_date_only: bool = True,
    require_timezone: bool = True,
) -> CaptureTime:
    """解析旧日期或新带时区时刻。

    日期型记录返回 ``instant=None`` / ``time_of_day_known=False``；带时区
    时刻返回 UTC 瞬间与原始偏移。只有日期、没有时区的时刻不会被补成零点。
    """
    text = str(raw or "").strip()
    if not text:
        raise CaptureTimeError("采集时刻为空", "empty_capture_time")

    if DATE_ONLY_RE.match(text):
        if not allow_date_only:
            raise CaptureTimeError(
                "新采集上报必须携带带时区的时刻，不能只提交日期",
                "timezone_required",
            )
        try:
            parsed_date = date.fromisoformat(text)
        except ValueError as exc:  # pragma: no cover - 正则已挡住绝大多数输入
            raise CaptureTimeError(f"日期无法解析：{text}", "invalid_date") from exc
        return CaptureTime(
            raw=text,
            kind="date",
            precision="day",
            instant=None,
            local_datetime=None,
            capture_date=parsed_date,
            offset_minutes=None,
            offset_text=None,
            raw_offset_text=None,
            time_of_day_known=False,
            issues=("date_only_time_of_day_unknown",),
        )

    normalized = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    try:
        local = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise CaptureTimeError(
            f"采集时刻无法解析：{text}（需要 ISO 8601 日期或带时区时刻）",
            "invalid_capture_time",
        ) from exc

    if local.tzinfo is None or local.utcoffset() is None:
        if require_timezone:
            raise CaptureTimeError(
                f"采集时刻缺少时区：{text}；请提交如 2026-09-01T09:30:00+08:00",
                "timezone_required",
            )
        raise CaptureTimeError(
            f"无时区时刻不能作为精确采集依据：{text}",
            "timezone_required",
        )

    offset = local.utcoffset()
    assert offset is not None
    offset_minutes = int(offset.total_seconds() // 60)
    if abs(offset_minutes) > MAX_OFFSET_MINUTES:
        raise CaptureTimeError(
            f"时区偏移超出合理范围：{_offset_text(offset_minutes)}",
            "invalid_timezone_offset",
        )

    time_match = TIME_PART_RE.search(text)
    has_seconds = bool(time_match and time_match.group(3) is not None)
    precision = "second" if has_seconds else "minute"
    capture_date = local.date()
    instant = local.astimezone(timezone.utc)

    issues: list[str] = []
    if precision == "minute":
        issues.append("minute_precision_has_no_seconds")

    return CaptureTime(
        raw=text,
        kind="instant",
        precision=precision,
        instant=instant,
        local_datetime=local,
        capture_date=capture_date,
        offset_minutes=offset_minutes,
        offset_text=_offset_text(offset_minutes),
        raw_offset_text=_raw_offset_token(text),
        time_of_day_known=True,
        issues=tuple(issues),
    )


def _canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def issue_compatibility_credential(
    capture: CaptureTime,
    *,
    event_key: str,
    device_code: str,
    source: str,
    record_id: int | None = None,
    report_count: int = 1,
    reported_offsets: Iterable[str] = (),
    reported_texts: Iterable[str] = (),
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict[str, Any]:
    """签发采集时刻兼容凭据：明确可用范围和精度，不伪造未知时分。"""
    evidence = {
        "schema": CREDENTIAL_SCHEMA,
        "event_key": event_key,
        "device_code": device_code,
        "source": source,
        "record_id": record_id,
        "raw_text": capture.raw,
        "kind": capture.kind,
        "precision": capture.precision,
        "instant_utc": utc_iso(capture.instant),
        "offset_minutes": capture.offset_minutes,
        "time_of_day_known": capture.time_of_day_known,
        "latitude": latitude,
        "longitude": longitude,
    }
    digest = _canonical_digest(evidence)

    if capture.kind == "instant":
        usable_for = ["ordered_segment", "precise_distance", "date_corroboration"]
        not_usable_for: list[str] = []
        notes = [
            "带时区采集时刻，已按 UTC 归一；原始时区偏移保留在凭据中。",
            "同一设备、同一瞬间的并发重试归并为一个实际采集事件。",
        ]
    else:
        usable_for = ["date_corroboration", "evidence_link"]
        not_usable_for = ["ordered_segment", "precise_distance", "time_order"]
        notes = [
            "旧记录仅有日期，时分未知；保留原日期文本，不做零点补齐。",
            "只能作为日级佐证，不能伪装成当天 00:00 的一次精确采集。",
        ]

    return {
        "schema": CREDENTIAL_SCHEMA,
        "credential_id": f"CTC-{digest[:20]}",
        "digest": digest,
        "event_key": event_key,
        "device_code": device_code,
        "source": source,
        "record_id": record_id,
        "raw_text": capture.raw,
        "date": capture.date_text,
        "kind": capture.kind,
        "precision": capture.precision,
        "time_of_day_known": capture.time_of_day_known,
        "time_of_day": (
            capture.local_datetime.strftime("%H:%M:%S")
            if capture.local_datetime and capture.time_of_day_known else None
        ),
        "assumed_midnight": False,
        "instant_utc": utc_iso(capture.instant),
        "local_time": (
            capture.local_datetime.isoformat(timespec="seconds")
            if capture.local_datetime is not None else None
        ),
        "timezone": {
            "present": capture.timezone_present,
            "offset": capture.offset_text,
            "raw_offset": capture.raw_offset_text,
            "offset_minutes": capture.offset_minutes,
        },
        "coordinates": {"latitude": latitude, "longitude": longitude},
        "report_count": report_count,
        "reported_offsets": sorted(set(reported_offsets)),
        "reported_texts": sorted(set(reported_texts)),
        "usable_for": usable_for,
        "not_usable_for": not_usable_for,
        "notes": notes,
    }


def bundle_digest(credentials: Iterable[dict[str, Any]]) -> str:
    """把一次验证消费的凭据集合压成一个可回查摘要。"""
    payload = sorted(
        (str(item.get("credential_id")), str(item.get("digest")))
        for item in credentials
    )
    return _canonical_digest({"schema": "capture-credential-bundle/v1", "items": payload})
