"""位置记录领域服务：在通用登记骨架之上接入采集时刻迁移台账。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService, EntryValidationError
from app.services.capture_time import CaptureTimeError, issue_compatibility_credential, parse_capture_time
from app.services.location_ledger import IngestError, ledger, parse_coordinates


class LocationRecordService(BaseModuleService):
    MODULE = "location_record"
    ENTITY = "位置数据"
    OPERATION_TERM = "清洗数据"
    LIST_FIELDS = ["设备编号", "经纬度", "海拔高度", "移动速度", "温度读数", "记录时间", "数据来源", "备注说明"]
    REQUIRED_FIELDS = ["设备编号", "经纬度", "海拔高度"]
    STATUS_ORDER = ["已接收", "已清洗", "已标注", "异常数据"]
    ACTION_RULES = {"清洗数据": "已清洗", "标注异常": "已标注", "重采样数据": "异常数据"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记位置数据；记录时间按迁移口径登记进采集台账。

        - 带时区时刻：登记为新采集事件，返回采集时刻兼容凭据。
        - 只有日期：登记为日级事件，明确时分未知，不做零点补齐。
        - 无时区又带时分 / 无法解析：拒绝登记，避免产生不可核验的精确点。
        """
        entry, missing = super().create_entry(values)
        if entry is None:
            return entry, missing

        raw_time = str(values.get("记录时间") or "").strip()
        if not raw_time:
            entry["采集时刻"] = {"kind": "missing", "time_of_day_known": False}
            return entry, []

        try:
            capture = parse_capture_time(
                raw_time, allow_date_only=True, require_timezone=False
            )
        except CaptureTimeError as exc:
            store_rows = self._rows()
            if entry in store_rows:
                store_rows.remove(entry)
            raise EntryValidationError(f"记录时间：{exc}") from exc

        credential = issue_compatibility_credential(
            capture,
            event_key="pending",
            device_code=str(entry.get("设备编号") or ""),
            source="location_record_create",
            record_id=int(entry["id"]),
        )
        try:
            latitude, longitude = parse_coordinates(entry.get("经纬度"))
        except IngestError:
            latitude = longitude = None

        if latitude is not None and longitude is not None:
            try:
                if capture.kind == "instant":
                    result = ledger.ingest_reports([{
                        "device_code": str(entry.get("设备编号") or "UNKNOWN"),
                        "capture_time": capture.raw,
                        "latitude": latitude,
                        "longitude": longitude,
                        "record_id": int(entry["id"]),
                    }], batch_id=f"record-{entry['id']}")
                    credential = result["events"][0] if result["events"] else credential
                else:
                    event = ledger.register_legacy_record(
                        record_id=int(entry["id"]),
                        device_code=str(entry.get("设备编号") or "UNKNOWN"),
                        raw_time=capture.raw,
                        latitude=latitude,
                        longitude=longitude,
                        source="location_record_create",
                    )
                    credential = event.credential()
            except (CaptureTimeError, IngestError, ValueError):
                # 台账登记失败不阻断原始登记；凭据仍按解析结果签发。
                pass

        entry["采集时刻"] = {
            "kind": capture.kind,
            "precision": capture.precision,
            "time_of_day_known": capture.time_of_day_known,
            "assumed_midnight": False,
            "instant_utc": credential.get("instant_utc"),
            "timezone": credential.get("timezone"),
            "credential_id": credential.get("credential_id"),
            "usable_for": credential.get("usable_for"),
            "not_usable_for": credential.get("not_usable_for"),
        }
        return entry, []

    def _rows(self) -> list[dict[str, Any]]:
        from app.store import store

        return store.rows(self.MODULE)
