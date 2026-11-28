"""位置采集台账：把旧日期记录和新带时区上报登记为"实际采集事件"。

关键约束：

* 旧记录原样保留（``记录时间`` 文本不改写），在没有时分时只登记为日级事件。
* 新上报必须带时区；同一设备、同一 UTC 瞬间、同一坐标的并发重试只登记一次。
  去重发生在登记层，因此"兼容读法"看到的也只有一个点，而不是把每次重试
  各当成一个点。
* 读法（``legacy`` / ``compat``）只是视图开关。回滚读法不会删除任何已登记
  事件，新定位始终以 ``retained`` 形式保留在台账里。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from app.services.capture_time import (
    CaptureTime,
    CaptureTimeError,
    bundle_digest,
    issue_compatibility_credential,
    parse_capture_time,
    utc_iso,
)

READ_MODES = ("legacy", "compat")
READ_MODE_ALIASES = {
    "legacy": "legacy",
    "old": "legacy",
    "original": "legacy",
    "dates": "legacy",
    "compat": "compat",
    "compatibility": "compat",
    "capture": "compat",
    "capture_time": "compat",
    "v2": "compat",
}

_COORD_PAIR_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,，°]\s*(-?\d+(?:\.\d+)?)\s*$")

# 同一实际采集事件的内容指纹精度：坐标精确到约 0.11 米。
_COORD_DECIMALS = 6


class IngestError(ValueError):
    def __init__(self, message: str, code: str = "invalid_ingest") -> None:
        super().__init__(message)
        self.code = code


def normalize_read_mode(value: str | None) -> str:
    key = str(value or "").strip().casefold()
    if not key:
        return "compat"
    mode = READ_MODE_ALIASES.get(key)
    if mode is None:
        raise ValueError(
            f"未知读法：{value}；可用读法为 legacy（旧读法）或 compat（采集时刻兼容读法）"
        )
    return mode


def parse_coordinates(
    raw: Any, latitude: Any = None, longitude: Any = None
) -> tuple[float, float]:
    """接受 ``经纬度`` 文本或纬度/经度分字段；返回 (lat, lng)。"""
    if latitude is not None and longitude is not None:
        try:
            lat, lng = float(latitude), float(longitude)
        except (TypeError, ValueError) as exc:
            raise IngestError("纬度/经度必须是数字", "invalid_coordinates") from exc
    else:
        text = str(raw or "").strip()
        match = _COORD_PAIR_RE.match(text)
        if not match:
            raise IngestError(
                f"经纬度无法解析：{text or '空'}；请提供 30.123,104.456 或 latitude/longitude",
                "invalid_coordinates",
            )
        lat, lng = float(match.group(1)), float(match.group(2))
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise IngestError(f"经纬度超出范围：{lat},{lng}", "invalid_coordinates")
    return lat, lng


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _coord_key(lat: float, lng: float) -> str:
    return f"{round(lat, _COORD_DECIMALS):.{_COORD_DECIMALS}f},{round(lng, _COORD_DECIMALS):.{_COORD_DECIMALS}f}"


def _row_get(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _infer_producer_version(raw_time: str, reported: str | None) -> str:
    """旧日期文本来自旧版本；带时区时刻来自新版本。"""
    if reported:
        return reported
    return "legacy-date" if re.match(r"^\d{4}-\d{2}-\d{2}$", str(raw_time).strip()) else "capture-tz"


@dataclass
class CaptureEvent:
    """一个实际采集事件，可能由多次上报/重试汇总而来。"""

    event_key: str
    device_code: str
    capture: CaptureTime
    latitude: float
    longitude: float
    source: str
    record_id: int | None = None
    sequence: int = 0
    producer_version: str | None = None
    report_count: int = 1
    reported_offsets: set[str] = field(default_factory=set)
    reported_texts: set[str] = field(default_factory=set)
    local_dates: set[str] = field(default_factory=set)
    first_received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    late_upload: bool = False
    retained_from_read_mode: str | None = None

    def credential(self) -> dict[str, Any]:
        return issue_compatibility_credential(
            self.capture,
            event_key=self.event_key,
            device_code=self.device_code,
            source=self.source,
            record_id=self.record_id,
            report_count=self.report_count,
            reported_offsets=self.reported_offsets,
            reported_texts=self.reported_texts,
            latitude=self.latitude,
            longitude=self.longitude,
        )

    def point(self) -> dict[str, Any]:
        credential = self.credential()
        return {
            "event_key": self.event_key,
            "record_id": self.record_id,
            "device_code": self.device_code,
            "source": self.source,
            "kind": self.capture.kind,
            "precision": self.capture.precision,
            "raw_text": self.capture.raw,
            "date": self.capture.date_text,
            "instant_utc": utc_iso(self.capture.instant),
            "local_time": credential["local_time"],
            "time_of_day_known": self.capture.time_of_day_known,
            "assumed_midnight": False,
            "timezone": credential["timezone"],
            "coordinates": credential["coordinates"],
            "usable_for": credential["usable_for"],
            "not_usable_for": credential["not_usable_for"],
            "credential_id": credential["credential_id"],
            "digest": credential["digest"],
            "sequence": self.sequence,
            "report_count": self.report_count,
            "reported_offsets": sorted(self.reported_offsets),
            "reported_texts": sorted(self.reported_texts),
            "late_upload": self.late_upload,
            "producer_version": self.producer_version,
            "retained_under_legacy": self.retained_from_read_mode == "legacy",
            "local_dates": sorted(self.local_dates),
        }

    def merge_report(self, capture: CaptureTime, raw_text: str) -> None:
        self.report_count += 1
        self.reported_texts.add(raw_text)
        if capture.offset_text:
            self.reported_offsets.add(capture.offset_text)
        for value in (
            capture.date_text,
            capture.instant.date().isoformat() if capture.instant else None,
        ):
            if value:
                self.local_dates.add(value)
        self.last_received_at = datetime.now(timezone.utc)


def _fingerprint(device_code: str, instant_text: str, latitude: float, longitude: float) -> str:
    payload = json.dumps(
        [device_code, instant_text, _coord_key(latitude, longitude)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _same_capture_event(
    event: CaptureEvent,
    device_code: str,
    capture: CaptureTime,
    latitude: float,
    longitude: float,
) -> bool:
    """判断是否同一实际采集事件：设备、原始文本、归一后瞬间/日期、坐标都一致。"""
    if event.device_code != device_code:
        return False
    if event.capture.raw != capture.raw:
        return False
    if utc_iso(event.capture.instant) != utc_iso(capture.instant):
        return False
    if event.capture.date_text != capture.date_text:
        return False
    return (
        abs(event.latitude - latitude) < 1e-9
        and abs(event.longitude - longitude) < 1e-9
    )


def _event_order_key(event: CaptureEvent) -> tuple[str, int, str]:
    # 仅用于稳定展示；日期型事件不会因此获得"零点"精确语义。
    return (
        utc_iso(event.capture.instant) or event.capture.date_text or "",
        event.sequence,
        event.event_key,
    )


def _unique_events(events: Iterable[CaptureEvent]) -> list[CaptureEvent]:
    seen: dict[str, CaptureEvent] = {}
    for event in events:
        seen.setdefault(event.event_key, event)
    return list(seen.values())


def _device_matches(device_code: str, track_individual: str) -> bool:
    """设备与追踪个体是否指向同一对象。

    只做"整体相等 / 一方是另一方子串"的匹配；不做 4 字符前缀猜测，
    否则 ``LOCA-0001`` 会把 ``LOCA-7777`` 也拉进来。分组/个体到设备的
    关联由 ``migration_track`` 档案解析补全。
    """
    device = str(device_code or "").strip()
    track = str(track_individual or "").strip()
    if not device or not track:
        return False
    return device == track or track in device or device in track


class LocationLedger:
    """线程安全的内存采集台账。去重必须原子，所以整批登记持锁完成。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._events: dict[str, CaptureEvent] = {}
        self._by_record_id: dict[int, str] = {}
        self._seen_batches: dict[str, int] = {}
        self._reports_received = 0
        self._suppressed_duplicates = 0
        self._read_mode = "compat"
        self._legacy_synced_ids: set[int] = set()
        self._sequence = 0

    # ---------- 读法 ----------

    @property
    def read_mode(self) -> str:
        return self._read_mode

    def set_read_mode(self, value: str) -> str:
        mode = normalize_read_mode(value)
        with self._lock:
            # 只切视图，不清理事件：回滚读法后新定位仍然在台账里。
            self._read_mode = mode
        return mode

    # ---------- 登记 ----------

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def _register(
        self,
        *,
        device_code: str,
        capture: CaptureTime,
        latitude: float,
        longitude: float,
        source: str,
        record_id: int | None = None,
        event_key: str | None = None,
        report_text: str | None = None,
        explicit_event: bool = False,
        late_upload: bool = False,
        producer_version: str | None = None,
    ) -> tuple[CaptureEvent, bool]:
        """登记一个实际采集事件；返回 (事件, 是否新建)。调用方需持锁。"""
        if event_key is None:
            if capture.instant is not None:
                event_key = "inst:" + _fingerprint(
                    device_code, utc_iso(capture.instant), latitude, longitude
                )
            else:
                base = (
                    f"rec{record_id}" if record_id is not None
                    else _fingerprint(device_code, capture.date_text or "", latitude, longitude)
                )
                event_key = f"date:{base}"

        existing = self._events.get(event_key)
        if existing is None and not explicit_event and record_id is not None:
            # 同一旧记录重复同步：只有当设备、原始文本、坐标都一致时才按
            # record_id 归并，避免把不同采集事件错误合并成一个点。
            candidate = self._events.get(self._by_record_id.get(int(record_id), ""))
            if candidate is not None and _same_capture_event(
                candidate, device_code, capture, latitude, longitude
            ):
                existing = candidate

        if existing is not None:
            existing.merge_report(capture, report_text or capture.raw)
            existing.late_upload = existing.late_upload or late_upload
            self._suppressed_duplicates += 1
            if record_id is not None:
                self._by_record_id.setdefault(int(record_id), existing.event_key)
            return existing, False

        event = CaptureEvent(
            event_key=event_key,
            device_code=device_code,
            capture=capture,
            latitude=latitude,
            longitude=longitude,
            source=source,
            record_id=record_id,
            sequence=self._next_sequence(),
            producer_version=producer_version,
            reported_offsets={capture.offset_text} if capture.offset_text else set(),
            reported_texts={report_text or capture.raw},
            local_dates={
                value for value in (
                    capture.date_text,
                    capture.instant.date().isoformat() if capture.instant else None,
                ) if value
            },
            late_upload=late_upload,
        )
        self._events[event_key] = event
        if record_id is not None:
            self._by_record_id[int(record_id)] = event_key
        return event, True

    def register_legacy_record(
        self,
        *,
        record_id: int | None,
        device_code: str,
        raw_time: str,
        latitude: float,
        longitude: float,
        source: str = "legacy_record",
        producer_version: str | None = None,
    ) -> CaptureEvent:
        """登记一条旧日期记录；日期文本原样保留，不补零点。"""
        capture = parse_capture_time(raw_time, allow_date_only=True, require_timezone=False)
        with self._lock:
            event, _ = self._register(
                device_code=device_code,
                capture=capture,
                latitude=latitude,
                longitude=longitude,
                source=source,
                record_id=record_id,
                report_text=raw_time,
                producer_version=(
                    producer_version or _infer_producer_version(raw_time, None)
                ),
            )
            return event

    def ingest_reports(
        self,
        reports: Sequence[dict[str, Any]],
        *,
        batch_id: str | None = None,
        device_code: str | None = None,
        allow_date_only: bool = False,
        late_upload: bool = False,
        source: str = "device_upload",
    ) -> dict[str, Any]:
        """批量登记上报。整批持锁，保证并发重试只登记一个实际采集事件。"""
        if not reports:
            raise IngestError("上报批次为空", "empty_batch")

        with self._lock:
            batch_key = str(batch_id).strip() if batch_id else None
            batch_retry = bool(batch_key and batch_key in self._seen_batches)

            accepted: list[CaptureEvent] = []
            duplicates: list[CaptureEvent] = []
            errors: list[dict[str, Any]] = []
            self._reports_received += len(reports)

            for index, report in enumerate(reports):
                if not isinstance(report, dict):
                    errors.append({"index": index, "code": "invalid_report",
                                   "message": "上报项必须是对象"})
                    continue
                raw_device = str(
                    _row_get(report, "device_code", "设备编号", "device") or device_code or ""
                ).strip()
                if not raw_device:
                    errors.append({"index": index, "code": "missing_device",
                                   "message": "缺少设备编号"})
                    continue
                raw_time = _row_get(
                    report, "capture_time", "采集时刻", "记录时间", "captured_at", "time"
                )
                if raw_time is None or not str(raw_time).strip():
                    errors.append({"index": index, "code": "missing_capture_time",
                                   "message": "缺少采集时刻"})
                    continue
                try:
                    capture = parse_capture_time(
                        str(raw_time),
                        allow_date_only=allow_date_only,
                        require_timezone=True,
                    )
                except CaptureTimeError as exc:
                    errors.append({"index": index, "code": exc.code,
                                   "message": str(exc), "capture_time": str(raw_time)})
                    continue
                try:
                    latitude, longitude = parse_coordinates(
                        _row_get(report, "coordinates", "经纬度", "coord"),
                        _row_get(report, "latitude", "纬度"),
                        _row_get(report, "longitude", "经度"),
                    )
                except IngestError as exc:
                    errors.append({"index": index, "code": exc.code, "message": str(exc)})
                    continue

                explicit_key = _row_get(
                    report, "event_key", "client_event_id", "report_id", "上报编号"
                )
                explicit_event = explicit_key is not None and str(explicit_key).strip() != ""
                event, created = self._register(
                    device_code=raw_device,
                    capture=capture,
                    latitude=latitude,
                    longitude=longitude,
                    source=source,
                    record_id=_optional_int(_row_get(report, "record_id")),
                    event_key=(
                        f"report:{str(explicit_key).strip()}" if explicit_event else None
                    ),
                    report_text=str(raw_time),
                    explicit_event=explicit_event,
                    late_upload=late_upload or bool(_row_get(report, "late_upload", "is_backfill")),
                    producer_version=_optional_str(
                        _row_get(report, "producer_version", "firmware_version", "版本")
                    ) or _infer_producer_version(str(raw_time), None),
                )
                (accepted if created else duplicates).append(event)

            if batch_key:
                self._seen_batches[batch_key] = self._seen_batches.get(batch_key, 0) + 1

            events = _unique_events([*accepted, *duplicates])
            return {
                "ok": not errors,
                "batch_id": batch_key,
                "batch_retry": batch_retry,
                "reports_received": len(reports),
                "events_registered": len(accepted),
                "duplicate_reports": len(duplicates),
                "suppressed_duplicates": len(duplicates),
                "unique_events": len(events),
                "events": [event.credential() for event in events],
                "errors": errors,
                "read_mode": self._read_mode,
            }

    # ---------- 从旧表同步 ----------

    def sync_from_store(self) -> None:
        """把 store 里的位置记录同步进台账；旧文本原样保留。"""
        from app.store import store

        with self._lock:
            for row in list(store.rows("location_record")):
                record_id = _optional_int(row.get("id"))
                if record_id is not None and record_id in self._legacy_synced_ids:
                    continue
                raw_time = row.get("记录时间")
                if raw_time is None or not str(raw_time).strip():
                    continue
                try:
                    latitude, longitude = parse_coordinates(
                        row.get("经纬度"), row.get("latitude"), row.get("longitude")
                    )
                except IngestError:
                    continue
                device_code = str(
                    row.get("设备编号") or row.get("device_code") or ""
                ).strip() or "UNKNOWN"
                try:
                    capture = parse_capture_time(
                        str(raw_time), allow_date_only=True, require_timezone=False
                    )
                except CaptureTimeError:
                    continue
                self._register(
                    device_code=device_code,
                    capture=capture,
                    latitude=latitude,
                    longitude=longitude,
                    source="legacy_record" if capture.kind == "date" else "store_record",
                    record_id=record_id,
                    report_text=str(raw_time),
                    producer_version=_infer_producer_version(str(raw_time), None),
                )
                if record_id is not None:
                    self._legacy_synced_ids.add(record_id)

    # ---------- 查询 ----------

    def all_events(self) -> list[CaptureEvent]:
        self.sync_from_store()
        with self._lock:
            return sorted(self._events.values(), key=_event_order_key)

    def events(
        self,
        *,
        device_code: str | None = None,
        track_individual: str | None = None,
    ) -> list[CaptureEvent]:
        events = self.all_events()
        if device_code:
            events = [event for event in events if event.device_code == device_code]
        if track_individual:
            events = [
                event for event in events
                if _device_matches(event.device_code, track_individual)
            ]
        return events

    def snapshot(self, *, read_mode: str | None = None) -> dict[str, Any]:
        mode = normalize_read_mode(read_mode or self._read_mode)
        events = self.all_events()
        points = [event.point() for event in events]
        for point in points:
            point["retained_under_legacy"] = (
                mode == "legacy" and point["kind"] == "instant"
            )
        credentials = [event.credential() for event in events]
        return {
            "read_mode": mode,
            "events": points,
            "credentials": credentials,
            "credential_bundle": {
                "digest": bundle_digest(credentials),
                "count": len(credentials),
            },
            "reports_received": self._reports_received,
            "suppressed_duplicates": self._suppressed_duplicates,
            "retained_new_event_keys": [
                point["event_key"] for point in points
                if mode == "legacy" and point["kind"] == "instant"
            ],
        }

    def max_sequence(self) -> int:
        return self._sequence

    # ---------- 测试/演示用 ----------

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._by_record_id.clear()
            self._seen_batches.clear()
            self._reports_received = 0
            self._suppressed_duplicates = 0
            self._read_mode = "compat"
            self._legacy_synced_ids.clear()
            self._sequence = 0

    def register_store_rows(self, rows: Iterable[dict[str, Any]]) -> list[CaptureEvent]:
        """测试辅助：把外部旧点装进台账（不改 store）。"""
        registered: list[CaptureEvent] = []
        for row in rows:
            latitude, longitude = parse_coordinates(
                row.get("经纬度"), row.get("latitude"), row.get("longitude")
            )
            registered.append(self.register_legacy_record(
                record_id=_optional_int(row.get("id")),
                device_code=str(row.get("设备编号") or row.get("device_code") or "UNKNOWN"),
                raw_time=str(row.get("记录时间") or row.get("capture_time") or ""),
                latitude=latitude,
                longitude=longitude,
                source="legacy_record",
                producer_version=_optional_str(
                    row.get("producer_version") or row.get("firmware_version")
                ),
            ))
        return registered


ledger = LocationLedger()
