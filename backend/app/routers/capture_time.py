"""采集时刻迁移接口：上报登记、读法切换、兼容凭据与迁徙验证。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.capture_time import CaptureTimeError, parse_capture_time
from app.services.location_ledger import IngestError, ledger, normalize_read_mode
from app.services.migration_verify import preview_ingest_capture_time, verify_migration

router = APIRouter(prefix="/api/capture-time", tags=["采集时刻迁移"])


class CaptureReport(BaseModel):
    device_code: str | None = None
    capture_time: str | None = None
    coordinates: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    record_id: int | None = None
    event_key: str | None = None
    late_upload: bool = False


class CaptureIngestPayload(BaseModel):
    batch_id: str | None = None
    device_code: str | None = None
    allow_date_only: bool = False
    late_upload: bool = False
    reports: list[CaptureReport] = Field(default_factory=list)


class ReadModePayload(BaseModel):
    read_mode: str


@router.get("/preview")
def preview_capture_time(raw: str, allow_date_only: bool = False) -> dict[str, Any]:
    """预览任意时刻文本的兼容凭据；日期型会明确给出"时分未知"。"""
    return preview_ingest_capture_time(raw, allow_date_only=allow_date_only)


@router.post("/reports")
def ingest_capture_reports(payload: CaptureIngestPayload) -> dict[str, Any]:
    """登记一批设备上报。并发重复批次只落一个实际采集事件。"""
    reports = [report.model_dump() for report in payload.reports]
    try:
        return ledger.ingest_reports(
            reports,
            batch_id=payload.batch_id,
            device_code=payload.device_code,
            allow_date_only=payload.allow_date_only,
            late_upload=payload.late_upload,
        )
    except IngestError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc


@router.get("/ledger")
def read_ledger(read_mode: str | None = None) -> dict[str, Any]:
    """按读法查看台账；legacy 读法不丢已收的新定位，标记 retained_under_legacy。"""
    try:
        return ledger.snapshot(read_mode=read_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/read-mode")
def switch_read_mode(payload: ReadModePayload) -> dict[str, Any]:
    """切换读法。只切视图，不清空任何已登记事件。"""
    try:
        mode = ledger.set_read_mode(payload.read_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "read_mode": mode, "snapshot": ledger.snapshot(read_mode=mode)}


@router.get("/verify")
def verify_capture_migration(
    track_individual: str,
    read_mode: str | None = None,
    device_code: str | None = None,
) -> dict[str, Any]:
    """迁徙验证：同时校验时区与旧点精度，关联新旧采集依据。"""
    try:
        mode = normalize_read_mode(read_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result = verify_migration(
        track_individual, read_mode=mode, device_code=device_code
    )
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/verify/{track_individual}")
def verify_capture_migration_path(
    track_individual: str,
    read_mode: str | None = None,
    device_code: str | None = None,
) -> dict[str, Any]:
    """路径参数的迁徙验证，便于直接按个体名回查。"""
    return verify_capture_migration(track_individual, read_mode, device_code)


@router.get("/legacy-record/{record_id}")
def read_legacy_record_text(record_id: int) -> dict[str, Any]:
    """按旧读法回查单条原始记录：日期文本保持原样。"""
    from app.store import store

    row = store.find("location_record", record_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"位置数据 {record_id} 不存在")
    raw = str(row.get("记录时间", ""))
    try:
        capture = parse_capture_time(raw, allow_date_only=True, require_timezone=False)
    except CaptureTimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "id": record_id,
        "raw_record": dict(row),
        "记录时间": raw,
        "raw_text_preserved": True,
        "capture": capture.as_dict(),
    }
