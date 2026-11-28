"""迁徙路线验证：消费采集时刻兼容凭据，区分有序定位片段与日级佐证。

验证结果同时给出：

* ``read_mode_views``     —— 两种读法各自的可用点、精确片段与旧验证记录
* ``usable_events``       —— 本次读法下可参与验证的定位事件（新时区点 + 旧日期点）
* ``precise_segments``    —— 只有证据能确定先后的时刻才进入的精确片段，按片段计长
* ``date_only_corroboration`` —— 只有日期的旧点，注明"时分未知、不能算精确片段"
* ``legacy_verification_records`` —— 已签认的旧验证记录，仍按旧日期文本原样回查
* ``new_evidence``        —— 新旧采集凭据关联，明确哪批可用、哪些点需人工接办

没有任何"零点补齐"。日期型点即使排序时落在某处，也不会获得精确时刻。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.capture_time import (
    CaptureTimeError,
    bundle_digest,
    parse_capture_time,
    utc_iso,
)
from app.services.location_ledger import (
    CaptureEvent,
    haversine_km,
    ledger,
    normalize_read_mode,
)

def _seconds_between(earlier: datetime, later: datetime) -> float:
    return (later - earlier).total_seconds()


def _ordered_by_device(instant_events: list[CaptureEvent]) -> dict[str, list[CaptureEvent]]:
    """按设备分组，并按 UTC 瞬间排序——只有这时先后才是证据可证的。"""
    grouped: dict[str, list[CaptureEvent]] = {}
    for event in instant_events:
        grouped.setdefault(event.device_code, []).append(event)
    return {
        device: sorted(events, key=lambda item: (item.capture.instant, item.sequence))  # type: ignore[arg-type]
        for device, events in grouped.items()
    }


def _precise_segments(instant_events: list[CaptureEvent]) -> list[dict[str, Any]]:
    """每台设备的带时区时刻构成一个先后可证的精确片段。

    只有两个点都带 时区+时刻 才能确定先后；日期型事件不会进入这里。
    不做"间隔多大就切断"的猜测：只要相邻点都有 UTC 瞬间，先后就是确定的。
    """
    return [
        _segment_payload(device_code, ordered)
        for device_code, ordered in _ordered_by_device(instant_events).items()
        if len(ordered) >= 2
    ]


def _segment_payload(device_code: str, events: list[CaptureEvent]) -> dict[str, Any]:
    distance = 0.0
    for earlier, later in zip(events, events[1:]):
        distance += haversine_km(
            earlier.latitude, earlier.longitude, later.latitude, later.longitude
        )
    start = events[0]
    end = events[-1]
    return {
        "device_code": device_code,
        "point_count": len(events),
        "start_event_key": start.event_key,
        "end_event_key": end.event_key,
        "start_instant_utc": utc_iso(start.capture.instant),
        "end_instant_utc": utc_iso(end.capture.instant),
        "elapsed_hours": round(
            _seconds_between(start.capture.instant, end.capture.instant) / 3600.0, 3  # type: ignore[arg-type]
        ),
        "distance_km": round(distance, 3),
        "event_keys": [event.event_key for event in events],
        "evidence": "utc_instants_with_timezone",
        "credential_ids": [event.credential()["credential_id"] for event in events],
    }


def _date_corroboration(date_events: list[CaptureEvent]) -> list[dict[str, Any]]:
    """旧日期点：明确标注时分未知，给出接办提示，不能混入精确片段。"""
    corroboration: list[dict[str, Any]] = []
    for event in sorted(date_events, key=lambda item: (item.capture.date_text or "", item.sequence)):
        credential = event.credential()
        corroboration.append({
            "event_key": event.event_key,
            "record_id": event.record_id,
            "device_code": event.device_code,
            "date": event.capture.date_text,
            "raw_text": event.capture.raw,
            "precision": "day",
            "time_of_day_known": False,
            "assumed_midnight": False,
            "usable_in_read_modes": ["legacy", "compat"],
            "usable_for": credential["usable_for"],
            "not_usable_for": credential["not_usable_for"],
            "credential_id": credential["credential_id"],
            "follow_up": (
                "该点仅有日期，时分未知：可作为当日存在性佐证；"
                "若需进入精确片段，请补传或匹配带时区的采集时刻后再验证。"
            ),
        })
    return corroboration


def _day_coverage(
    instant_events: list[CaptureEvent], date_events: list[CaptureEvent]
) -> list[dict[str, Any]]:
    """把日期型旧点与同日带时区新点关联，说明"哪些天有精确覆盖"。"""
    precise_dates: dict[str, list[str]] = {}
    for event in instant_events:
        # 同时按原始本地日期和 UTC 日期登记，避免跨时区错配。
        for value in (
            event.capture.capture_date.isoformat() if event.capture.capture_date else None,
            event.capture.instant.date().isoformat() if event.capture.instant else None,
        ):
            if value:
                precise_dates.setdefault(value, []).append(event.event_key)

    coverage: list[dict[str, Any]] = []
    for event in sorted(date_events, key=lambda item: (item.capture.date_text or "", item.sequence)):
        day = event.capture.date_text or ""
        matches = sorted(set(precise_dates.get(day, [])))
        coverage.append({
            "date": day,
            "legacy_event_key": event.event_key,
            "time_of_day_known": False,
            "precise_events_same_date": matches,
            "exact_time_recoverable": False,
            "note": (
                "同日已有带时区精确点，可作频率/存在性对照；"
                "但旧点本身仍未获得时分。"
                if matches else
                "仅有日期，没有同日精确采集时刻可供校准。"
            ),
        })
    return coverage


def legacy_verification_records(track_individual: str) -> list[dict[str, Any]]:
    """已签认的旧迁移验证记录：按旧日期文本原样回查，不受新读法影响。"""
    from app.store import store

    records: list[dict[str, Any]] = []
    track = str(track_individual or "")
    for row in store.rows("migration_track"):
        individual = str(row.get("追踪个体", ""))
        device = str(row.get("设备编号") or row.get("device_code") or "")
        name_match = bool(track) and bool(
            track in individual or individual in track
            or (device and (track == device or track in device or device in track))
        )
        if not name_match:
            continue
        records.append({
            "id": row.get("id"),
            "追踪个体": individual,
            "记录时段": row.get("记录时段"),
            "status": row.get("status"),
            "verified": row.get("status") == "已验证",
            "date_text_preserved": row.get("记录时段"),
            "read_mode_independent": True,
            "matched": True,
            "raw_row": dict(row),
        })
    return records


def _device_versions(events: list[CaptureEvent]) -> list[dict[str, Any]]:
    """同一设备两种版本并行：按设备汇总看到的生产版本与点位种类。"""
    summary: dict[str, dict[str, Any]] = {}
    for event in events:
        item = summary.setdefault(event.device_code, {
            "device_code": event.device_code,
            "producer_versions": set(),
            "precise_points": 0,
            "date_only_points": 0,
        })
        if event.producer_version:
            item["producer_versions"].add(event.producer_version)
        if event.capture.instant is not None:
            item["precise_points"] += 1
        else:
            item["date_only_points"] += 1
    return [
        {
            **item,
            "producer_versions": sorted(item["producer_versions"]),
            "parallel_versions": len(item["producer_versions"]) > 1,
        }
        for item in summary.values()
    ]


def _point_view(event: CaptureEvent, mode: str) -> dict[str, Any]:
    point = event.point()
    point["retained_under_legacy"] = mode == "legacy" and point["kind"] == "instant"
    point["usable_in_current_mode"] = True
    point["read_mode_role"] = (
        "retained_new_location" if mode == "legacy" and point["kind"] == "instant"
        else "precise_capture" if point["kind"] == "instant"
        else "date_only_corroboration"
    )
    return point


def _read_mode_view(
    mode: str,
    track_individual: str,
    events: list[CaptureEvent],
    instant_events: list[CaptureEvent],
    date_events: list[CaptureEvent],
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    points = [_point_view(event, mode) for event in events]
    return {
        "read_mode": mode,
        "usable_event_count": len(events),
        "usable_event_keys": [event.event_key for event in events],
        "precise_event_count": len(instant_events),
        "date_only_event_count": len(date_events),
        "precise_segments": segments,
        "precise_distance_km": round(
            sum(segment["distance_km"] for segment in segments), 3
        ),
        "date_only_dates": [
            event.capture.date_text for event in date_events
        ],
        "retained_new_event_keys": [
            event.event_key for event in instant_events
        ] if mode == "legacy" else [],
        "points": points,
        "legacy_verification_records": legacy_verification_records(track_individual),
        "notes": (
            "legacy 读法保留旧日期文本；新定位不删除，标记 retained_under_legacy。"
            if mode == "legacy" else
            "compat 读法消费采集时刻兼容凭据；日期点仍明确标注时分未知。"
        ),
    }


def _devices_for_track(track_individual: str) -> set[str]:
    """已签认的旧路线可能只记追踪个体；从路线档案里解析出对应设备。"""
    from app.store import store

    track = str(track_individual or "")
    devices: set[str] = set()
    if not track:
        return devices
    for row in store.rows("migration_track"):
        individual = str(row.get("追踪个体", ""))
        device = str(row.get("设备编号") or row.get("device_code") or "")
        if not device:
            continue
        if track in individual or individual in track or track == device or track in device:
            devices.add(device)
    return devices


def _events_for_track(
    track_individual: str,
    *,
    active_ledger: Any,
    device_code: str | None = None,
) -> list[CaptureEvent]:
    """先按显式设备/个体直接匹配；再按旧路线档案解析出的设备补全。"""
    events = active_ledger.events(track_individual=track_individual)
    known = {event.event_key for event in events}
    devices = set(_devices_for_track(track_individual))
    if device_code:
        devices.add(str(device_code).strip())
    for device in sorted(devices):
        for event in active_ledger.events(device_code=device):
            if event.event_key not in known:
                events.append(event)
                known.add(event.event_key)
    return sorted(events, key=lambda item: (item.capture.instant is None,
                                            utc_iso(item.capture.instant) or "",
                                            item.capture.date_text or "",
                                            item.sequence))


def verify_migration(
    track_individual: str,
    *,
    read_mode: str | None = None,
    device_code: str | None = None,
    ledger_override: Any = None,
) -> dict[str, Any]:
    """迁徙验证入口：同时校验时区与旧点精度，并关联新旧采集依据。"""
    mode = normalize_read_mode(read_mode)
    active_ledger = ledger_override or ledger
    events = _events_for_track(
        track_individual, active_ledger=active_ledger, device_code=device_code
    )
    if not events:
        return {
            "error": f"未找到追踪个体 {track_individual} 的采集事件",
            "track_individual": track_individual,
            "read_mode": mode,
            "usable_events": 0,
        }

    instant_events = [event for event in events if event.capture.instant is not None]
    date_events = [event for event in events if event.capture.instant is None]

    segments = _precise_segments(instant_events)
    precise_distance = round(sum(segment["distance_km"] for segment in segments), 3)
    # 每台设备内按已证实的先后顺序累计；不跨设备拼距离。
    total_distance = 0.0
    for ordered in _ordered_by_device(instant_events).values():
        for earlier, later in zip(ordered, ordered[1:]):
            total_distance += haversine_km(
                earlier.latitude, earlier.longitude, later.latitude, later.longitude
            )

    credentials = [event.credential() for event in events]
    instant_credentials = [event.credential() for event in instant_events]
    date_credentials = [event.credential() for event in date_events]

    points = [_point_view(event, mode) for event in events]
    date_only_corroboration = _date_corroboration(date_events)
    coverage = _day_coverage(instant_events, date_events)

    # 迁移期间补传：事件在台账里被标记 late_upload，或上报次数 > 1。
    late_uploads = [
        {
            "event_key": event.event_key,
            "device_code": event.device_code,
            "instant_utc": utc_iso(event.capture.instant),
            "report_count": event.report_count,
            "reported_offsets": sorted(event.reported_offsets),
            "handled_as_single_event": True,
            "credential_id": event.credential()["credential_id"],
        }
        for event in events if event.late_upload
    ]

    unusable = [
        {
            "event_key": event.event_key,
            "date": event.capture.date_text,
            "reason": "date_only_time_of_day_unknown",
            "message": "只有日期，时分未知；不能作为有序定位或精确片段计长。",
            "reachable": True,
            "follow_up": "补传带时区采集时刻，或仅按日级佐证使用。",
        }
        for event in date_events
    ]

    usable_batches: list[dict[str, Any]] = []
    if instant_events:
        usable_batches.append({
            "batch": "precise_instant_batch",
            "event_count": len(instant_events),
            "credential_ids": [item["credential_id"] for item in instant_credentials],
            "usable_for": ["ordered_segment", "precise_distance"],
            "usable_in_read_modes": ["legacy", "compat"],
        })
    if date_events:
        usable_batches.append({
            "batch": "legacy_date_batch",
            "event_count": len(date_events),
            "credential_ids": [item["credential_id"] for item in date_credentials],
            "usable_for": ["date_corroboration"],
            "usable_in_read_modes": ["legacy", "compat"],
        })

    # 新旧采集依据关联：同一设备同日期的日期点与精确点配对。
    linked = []
    day_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for event in instant_events:
        credential = event.credential()
        for day in {
            event.capture.capture_date.isoformat() if event.capture.capture_date else None,
            event.capture.instant.date().isoformat() if event.capture.instant else None,
        }:
            if day:
                day_index.setdefault((event.device_code, day), []).append(credential)
    for event in date_events:
        legacy_credential = event.credential()
        matches = day_index.get((event.device_code, event.capture.date_text or ""), [])
        linked.append({
            "legacy_credential_id": legacy_credential["credential_id"],
            "legacy_date": event.capture.date_text,
            "status": "corroborated_by_precise_same_day" if matches else "date_only_no_precise_peer",
            "precise_credential_ids": [item["credential_id"] for item in matches],
            "note": (
                "同日存在精确点，可用于一致性核对；旧点自身仍无时分。"
                if matches else
                "没有同日精确点，按日级佐证接办。"
            ),
        })

    legacy_records = legacy_verification_records(track_individual)
    read_mode_views = {
        current: _read_mode_view(
            current, track_individual, events, instant_events, date_events, segments
        )
        for current in ("legacy", "compat")
    }

    return {
        "track_individual": track_individual,
        "read_mode": mode,
        "available_read_modes": ["legacy", "compat"],
        "read_mode_notes": read_mode_views[mode]["notes"],
        "usable_events": len(events),
        "precise_event_count": len(instant_events),
        "date_only_event_count": len(date_events),
        "points": points,
        "usable_batches": usable_batches,
        "precise_segments": segments,
        "precise_distance_km": precise_distance,
        "total_precise_sequence_distance_km": round(total_distance, 3),
        "date_only_corroboration": date_only_corroboration,
        "day_coverage": coverage,
        "unusable_for_precise": unusable,
        "late_uploads": late_uploads,
        "linked_evidence": linked,
        "devices": _device_versions(events),
        "read_mode_views": read_mode_views,
        "legacy_verification_records": legacy_records,
        "new_evidence": {
            "precise_credentials": instant_credentials,
            "date_credentials": date_credentials,
            "bundle_digest": bundle_digest(credentials),
            "credential_count": len(credentials),
        },
        "timezone_checks": {
            "all_precise_have_timezone": all(
                event.capture.timezone_present for event in instant_events
            ),
            "date_only_assumed_midnight": False,
            "date_only_count": len(date_events),
        },
        "retained_new_events": [
            event.event_key for event in instant_events
        ] if mode == "legacy" else [],
    }


def preview_ingest_capture_time(
    raw: str, *, allow_date_only: bool = False
) -> dict[str, Any]:
    """给上报端预览兼容凭据，用于迁移期客户端自检。"""
    from app.services.capture_time import issue_compatibility_credential

    try:
        capture = parse_capture_time(
            raw, allow_date_only=allow_date_only, require_timezone=True
        )
    except CaptureTimeError as exc:
        return {"ok": False, "code": exc.code, "message": str(exc)}
    return {
        "ok": True,
        "capture": capture.as_dict(),
        "credential": issue_compatibility_credential(
            capture, event_key="preview", device_code="preview", source="preview"
        ),
    }
