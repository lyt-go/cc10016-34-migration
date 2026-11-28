"""接口层测试：不依赖 Starlette TestClient（环境未装 httpx），直接调用处理器。

重点覆盖：
  * 固定路由 /api/capture-time/* 不被 /api/{module}/{entry_id} 抢先匹配
  * 位置记录登记时记录时间按迁移口径处理
  * 迁徙验证两种读法通过接口返回一致口径
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException

from app.routers import ROUTERS, capture_time as capture_router, resource as resource_router
from app.store import store


class RouteOrderingTests(unittest.TestCase):
    def test_fixed_capture_routes_precede_dynamic_module_route(self):
        names = [module.__name__ for module in ROUTERS]
        self.assertLess(names.index("app.routers.capture_time"), names.index("app.routers.resource"))

    def test_preview_handler_accepts_plain_path(self):
        result = capture_router.preview_capture_time("2026-09-01T09:30:00+08:00")
        self.assertTrue(result["ok"])
        self.assertEqual(result["capture"]["instant_utc"], "2026-09-01T01:30:00Z")

    def test_legacy_record_endpoint_returns_original_text(self):
        store.rows("location_record").append({
            "id": 9001, "设备编号": "LOCA-API", "经纬度": "30.0,104.0",
            "记录时间": "2026-09-01", "status": "已接收", "pending": True,
            "abnormal": False,
        })
        try:
            result = capture_router.read_legacy_record_text(9001)
            self.assertEqual(result["记录时间"], "2026-09-01")
            self.assertTrue(result["raw_text_preserved"])
            self.assertIsNone(result["capture"]["instant_utc"])
        finally:
            store.rows("location_record").remove(store.find("location_record", 9001))

    def test_legacy_record_missing_returns_404(self):
        with self.assertRaises(HTTPException) as caught:
            capture_router.read_legacy_record_text(999999)
        self.assertEqual(caught.exception.status_code, 404)

    def test_unknown_read_mode_returns_400(self):
        with self.assertRaises(HTTPException) as caught:
            capture_router.read_ledger(read_mode="oracle")
        self.assertEqual(caught.exception.status_code, 400)


class ResourceCreateTests(unittest.TestCase):
    def setUp(self):
        self._original = list(store.rows("location_record"))
        store.rows("location_record").clear()

    def tearDown(self):
        store.rows("location_record")[:] = self._original

    def test_create_with_offset_time_attaches_credential(self):
        result = resource_router.create_entry("location_record", _payload({
            "设备编号": "LOCA-8001",
            "经纬度": "30.5,104.5",
            "海拔高度": "2100",
            "记录时间": "2026-09-01T09:30:00+08:00",
        }))
        self.assertTrue(result.ok)
        capture = result.entry["采集时刻"]
        self.assertEqual(capture["kind"], "instant")
        self.assertEqual(capture["instant_utc"], "2026-09-01T01:30:00Z")
        self.assertFalse(capture["assumed_midnight"])
        self.assertIn("ordered_segment", capture["usable_for"])

    def test_create_date_only_marks_unknown_time(self):
        result = resource_router.create_entry("location_record", _payload({
            "设备编号": "LOCA-8002",
            "经纬度": "30.5,104.5",
            "海拔高度": "2100",
            "记录时间": "2026-09-01",
        }))
        self.assertTrue(result.ok)
        capture = result.entry["采集时刻"]
        self.assertEqual(capture["kind"], "date")
        self.assertFalse(capture["time_of_day_known"])
        self.assertFalse(capture["assumed_midnight"])
        self.assertIsNone(capture["instant_utc"])
        self.assertIn("ordered_segment", capture["not_usable_for"])

    def test_create_naive_time_is_rejected_without_persisting(self):
        result = resource_router.create_entry("location_record", _payload({
            "设备编号": "LOCA-8003",
            "经纬度": "30.5,104.5",
            "海拔高度": "2100",
            "记录时间": "2026-09-01T09:30:00",
        }))
        self.assertFalse(result.ok)
        self.assertIn("时区", result.message)
        self.assertEqual(store.rows("location_record"), [])

    def test_distinct_devices_same_record_id_do_not_merge(self):
        """不同设备/文本即使 record_id 相同，也不能被归并成一个点。"""
        from app.services.location_ledger import LocationLedger

        ledger = LocationLedger()
        ledger.register_store_rows([{
            "id": 9001, "设备编号": "LOCA-8004",
            "经纬度": "30.5,104.5", "记录时间": "2026-09-01",
        }])
        result = ledger.ingest_reports([{
            "device_code": "LOCA-8005",
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.5,
            "longitude": 104.5,
            "record_id": 9001,
        }])
        self.assertEqual(result["events_registered"], 1)
        device_events = ledger.events(device_code="LOCA-8005")
        self.assertEqual(len(device_events), 1)
        self.assertEqual(device_events[0].capture.kind, "instant")

    def test_device_match_does_not_use_loose_prefix(self):
        """LOCA-0001 的验证不能把 LOCA-7777 的点也拉进来。"""
        from app.services.location_ledger import LocationLedger
        from app.services.migration_verify import verify_migration

        ledger = LocationLedger()
        ledger.register_store_rows([
            {"id": 9101, "设备编号": "LOCA-0001", "经纬度": "30.1,104.1",
             "记录时间": "2026-09-01"},
            {"id": 9102, "设备编号": "LOCA-7777", "经纬度": "30.2,104.2",
             "记录时间": "2026-09-01"},
        ])
        result = verify_migration("LOCA-0001", read_mode="compat", ledger_override=ledger)
        devices = {point["device_code"] for point in result["points"]}
        self.assertEqual(devices, {"LOCA-0001"})


def _payload(values):
    from app.schemas import EntryPayload

    return EntryPayload(values=values)


if __name__ == "__main__":
    unittest.main(verbosity=2)
