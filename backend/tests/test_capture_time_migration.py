"""采集时刻迁移与迁徙验证测试。

覆盖题意中的完整场景：
  * 旧记录 ``2026-09-01`` 只有日期 → 保留未知时分，不能伪装零点
  * 两条时区不同但同一瞬间的新消息 → 只登记一个实际采集事件
  * 迁移期间网络中断重试 → 重复批次/重复上报被抑制
  * 两种读法（legacy / compat）下可用点、精确片段、旧验证记录都可回查
  * 只有证据能确定先后的时刻进入精确片段计长
  * 回滚读法不丢已收的新定位

直接运行：python3 -m unittest backend.tests.test_capture_time_migration -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.capture_time import (
    CaptureTimeError,
    issue_compatibility_credential,
    parse_capture_time,
    utc_iso,
)
from app.services.location_ledger import LocationLedger, normalize_read_mode
from app.services.migration_verify import preview_ingest_capture_time, verify_migration
from app.store import store

TRACK = "秋迁群A"
DEVICE = "TRAC-A01"


def _iso(month_day: str, clock: str, offset: str = "+08:00") -> str:
    return f"2026-{month_day}T{clock}{offset}"


class CaptureTimeParsingTests(unittest.TestCase):
    def test_date_only_keeps_unknown_time_of_day(self):
        capture = parse_capture_time("2026-09-01")
        self.assertEqual(capture.kind, "date")
        self.assertEqual(capture.precision, "day")
        self.assertIsNone(capture.instant)
        self.assertFalse(capture.time_of_day_known)
        self.assertEqual(capture.date_text, "2026-09-01")
        payload = capture.as_dict()
        self.assertFalse(payload["assumed_midnight"])
        self.assertIn("date_only_time_of_day_unknown", payload["issues"])

    def test_date_only_never_becomes_midnight(self):
        credential = issue_compatibility_credential(
            parse_capture_time("2026-09-01"),
            event_key="legacy:101",
            device_code=DEVICE,
            source="legacy_record",
        )
        self.assertIsNone(credential["instant_utc"])
        self.assertFalse(credential["assumed_midnight"])
        self.assertFalse(credential["timezone"]["present"])
        self.assertNotIn("precise_distance", credential["usable_for"])
        self.assertNotIn("ordered_segment", credential["usable_for"])
        self.assertIn("date_corroboration", credential["usable_for"])

    def test_offset_time_keeps_timezone_and_utc_instant(self):
        capture = parse_capture_time("2026-09-01T09:30:00+08:00")
        self.assertEqual(capture.kind, "instant")
        self.assertEqual(capture.offset_text, "+08:00")
        self.assertEqual(utc_iso(capture.instant), "2026-09-01T01:30:00Z")
        self.assertTrue(capture.time_of_day_known)

    def test_same_instant_different_offsets_agree(self):
        eastern = parse_capture_time("2026-09-01T09:30:00+08:00")
        utc = parse_capture_time("2026-09-01T01:30:00Z")
        self.assertEqual(eastern.instant, utc.instant)

    def test_naive_time_is_rejected(self):
        with self.assertRaises(CaptureTimeError) as caught:
            parse_capture_time("2026-09-01T09:30:00")
        self.assertEqual(caught.exception.code, "timezone_required")

    def test_new_upload_rejects_date_only(self):
        with self.assertRaises(CaptureTimeError) as caught:
            parse_capture_time("2026-09-01", allow_date_only=False)
        self.assertEqual(caught.exception.code, "timezone_required")

    def test_preview_reports_codes(self):
        bad = preview_ingest_capture_time("2026-09-01T09:30:00")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "timezone_required")
        good = preview_ingest_capture_time("2026-09-01T09:30:00+08:00")
        self.assertTrue(good["ok"])
        self.assertTrue(good["credential"]["timezone"]["present"])


class LedgerIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self._original_location_rows = list(store.rows("location_record"))
        store.rows("location_record").clear()
        self.ledger = LocationLedger()
        self.ledger.register_legacy_record(
            record_id=101,
            device_code=DEVICE,
            raw_time="2026-09-01",
            latitude=30.1,
            longitude=104.1,
        )

    def tearDown(self):
        store.rows("location_record")[:] = self._original_location_rows

    def test_same_batch_retry_registers_one_event(self):
        batch = [{
            "device_code": DEVICE,
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.2,
            "longitude": 104.2,
        }]
        first = self.ledger.ingest_reports(batch, batch_id="BATCH-1")
        retry = self.ledger.ingest_reports(batch, batch_id="BATCH-1", late_upload=True)
        self.assertEqual(first["events_registered"], 1)
        self.assertEqual(retry["events_registered"], 0)
        self.assertEqual(retry["duplicate_reports"], 1)
        self.assertTrue(retry["batch_retry"])
        self.assertEqual(len(self.ledger.events(device_code=DEVICE)), 2)  # 旧点 + 1 新点

    def test_concurrent_duplicate_reports_collapse(self):
        report = {
            "device_code": DEVICE,
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.2,
            "longitude": 104.2,
        }
        results = [
            self.ledger.ingest_reports([dict(report)], batch_id=f"BATCH-{index}")
            for index in range(5)
        ]
        self.assertEqual(sum(item["events_registered"] for item in results), 1)
        self.assertEqual(len(self.ledger.events(device_code=DEVICE)), 2)

    def test_equivalent_offset_texts_are_one_event(self):
        self.ledger.ingest_reports([{
            "device_code": DEVICE,
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.2,
            "longitude": 104.2,
        }])
        same_instant = self.ledger.ingest_reports([{
            "device_code": DEVICE,
            "capture_time": "2026-09-01T01:30:00Z",
            "latitude": 30.2,
            "longitude": 104.2,
        }])
        self.assertEqual(same_instant["events_registered"], 0)
        event = next(
            item for item in self.ledger.events(device_code=DEVICE)
            if item.capture.instant is not None
        )
        self.assertEqual(event.report_count, 2)
        self.assertEqual(
            event.credential()["reported_offsets"], ["+00:00", "+08:00"]
        )

    def test_distinct_instants_stay_distinct(self):
        self.ledger.ingest_reports([
            {"device_code": DEVICE, "capture_time": "2026-09-01T09:30:00+08:00",
             "latitude": 30.2, "longitude": 104.2},
            {"device_code": DEVICE, "capture_time": "2026-09-01T11:00:00+08:00",
             "latitude": 30.3, "longitude": 104.3},
        ])
        precise = [
            item for item in self.ledger.events(device_code=DEVICE)
            if item.capture.instant is not None
        ]
        self.assertEqual(len(precise), 2)

    def test_read_mode_switch_keeps_new_events(self):
        self.ledger.ingest_reports([{
            "device_code": DEVICE,
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.2,
            "longitude": 104.2,
        }])
        self.ledger.set_read_mode("legacy")
        legacy = self.ledger.snapshot()
        self.assertEqual(legacy["read_mode"], "legacy")
        self.assertEqual(len(legacy["events"]), 2)
        self.assertEqual(len(legacy["retained_new_event_keys"]), 1)
        retained = [item for item in legacy["events"] if item["retained_under_legacy"]]
        self.assertEqual(len(retained), 1)
        self.assertIsNotNone(retained[0]["instant_utc"])

        self.ledger.set_read_mode("compat")
        compat = self.ledger.snapshot()
        self.assertEqual(len(compat["events"]), 2)
        self.assertTrue(all(not item["retained_under_legacy"] for item in compat["events"]))

    def test_unknown_read_mode_rejected(self):
        with self.assertRaises(ValueError):
            normalize_read_mode("oracle")
        with self.assertRaises(ValueError):
            self.ledger.set_read_mode("oracle")

    def test_legacy_row_text_is_not_rewritten(self):
        store.rows("location_record").append({
            "id": 501, "设备编号": DEVICE, "经纬度": "30.100,104.100",
            "记录时间": "2026-09-01", "status": "已接收", "pending": True,
            "abnormal": False,
        })
        ledger = LocationLedger()
        ledger.sync_from_store()
        self.assertEqual(store.find("location_record", 501)["记录时间"], "2026-09-01")
        event = next(
            item for item in ledger.events(device_code=DEVICE)
            if item.record_id == 501
        )
        self.assertEqual(event.capture.raw, "2026-09-01")
        self.assertIsNone(event.capture.instant)


class MigrationVerifyScenarioTests(unittest.TestCase):
    """装一个 2026-09-01 旧点 + 两条同瞬间新消息，断网重试，验两种读法。"""

    def setUp(self):
        self._original_location_rows = list(store.rows("location_record"))
        self._original_track_rows = list(store.rows("migration_track"))
        store.rows("location_record").clear()
        store.rows("migration_track").clear()
        store.rows("migration_track").append({
            "id": 7,
            "status": "已验证",
            "pending": False,
            "abnormal": False,
            "追踪个体": TRACK,
            "设备编号": DEVICE,
            "起点区域": "旧起点",
            "途经区域": "旧途经",
            "终点区域": "旧终点",
            "迁徙距离": "88",
            "记录人": "老记录员",
            "记录时段": "2026-09-01",
            "备注说明": "已签认旧路线",
        })
        self.ledger = LocationLedger()
        self.ledger.register_store_rows([{
            "id": 101,
            "设备编号": DEVICE,
            "经纬度": "30.100,104.100",
            "记录时间": "2026-09-01",
        }])
        self.first_batch = self.ledger.ingest_reports([{
            "device_code": DEVICE,
            "capture_time": "2026-09-01T09:30:00+08:00",
            "latitude": 30.200,
            "longitude": 104.200,
        }], batch_id="UPLOAD-1")
        # 断网重试：同一批再发一次，并带上同一瞬间的 Z 表达与稍后的第二点。
        self.retry_batch = self.ledger.ingest_reports([
            {"device_code": DEVICE, "capture_time": "2026-09-01T09:30:00+08:00",
             "latitude": 30.200, "longitude": 104.200},
            {"device_code": DEVICE, "capture_time": "2026-09-01T01:30:00Z",
             "latitude": 30.200, "longitude": 104.200},
            {"device_code": DEVICE, "capture_time": "2026-09-01T11:00:00+08:00",
             "latitude": 30.350, "longitude": 104.310},
        ], batch_id="UPLOAD-1", late_upload=True)

    def tearDown(self):
        store.rows("location_record")[:] = self._original_location_rows
        store.rows("migration_track")[:] = self._original_track_rows

    def test_retry_is_single_capture_event(self):
        self.assertEqual(self.first_batch["events_registered"], 1)
        self.assertEqual(self.retry_batch["events_registered"], 1)  # 仅 11:00 的新点
        self.assertEqual(self.retry_batch["duplicate_reports"], 2)
        precise = [
            item for item in self.ledger.events(device_code=DEVICE)
            if item.capture.instant is not None
        ]
        self.assertEqual(len(precise), 2)

    def test_compat_view_distinguishes_segments_and_corroboration(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        self.assertEqual(result["usable_events"], 3)
        self.assertEqual(result["precise_event_count"], 2)
        self.assertEqual(result["date_only_event_count"], 1)
        self.assertEqual(len(result["precise_segments"]), 1)
        segment = result["precise_segments"][0]
        self.assertEqual(segment["point_count"], 2)
        self.assertEqual(segment["start_instant_utc"], "2026-09-01T01:30:00Z")
        self.assertEqual(segment["end_instant_utc"], "2026-09-01T03:00:00Z")
        self.assertGreater(segment["distance_km"], 0)
        self.assertEqual(result["precise_distance_km"], segment["distance_km"])

        corroboration = result["date_only_corroboration"]
        self.assertEqual(len(corroboration), 1)
        self.assertEqual(corroboration[0]["date"], "2026-09-01")
        self.assertFalse(corroboration[0]["time_of_day_known"])
        self.assertFalse(corroboration[0]["assumed_midnight"])
        self.assertIn("ordered_segment", corroboration[0]["not_usable_for"])

        self.assertFalse(result["timezone_checks"]["all_precise_have_timezone"] is False)
        self.assertTrue(result["timezone_checks"]["all_precise_have_timezone"])
        self.assertFalse(result["timezone_checks"]["date_only_assumed_midnight"])

    def test_legacy_view_keeps_new_locations(self):
        result = verify_migration(TRACK, read_mode="legacy", ledger_override=self.ledger)
        self.assertEqual(result["usable_events"], 3)
        self.assertEqual(len(result["retained_new_events"]), 2)
        view = result["read_mode_views"]["legacy"]
        self.assertEqual(view["usable_event_count"], 3)
        self.assertEqual(len(view["retained_new_event_keys"]), 2)
        self.assertEqual(view["precise_distance_km"], result["precise_distance_km"])

    def test_both_read_views_expose_same_precision(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        views = result["read_mode_views"]
        self.assertEqual(
            views["legacy"]["precise_distance_km"],
            views["compat"]["precise_distance_km"],
        )
        self.assertEqual(
            views["legacy"]["date_only_dates"], views["compat"]["date_only_dates"]
        )

    def test_legacy_verification_record_readable_by_old_date_text(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        records = result["legacy_verification_records"]
        matched = [item for item in records if item["id"] == 7][0]
        self.assertEqual(matched["记录时段"], "2026-09-01")
        self.assertEqual(matched["date_text_preserved"], "2026-09-01")
        self.assertTrue(matched["verified"])
        self.assertTrue(matched["read_mode_independent"])

    def test_date_point_linked_to_same_day_precise_evidence(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        links = result["linked_evidence"]
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["status"], "corroborated_by_precise_same_day")
        self.assertTrue(links[0]["precise_credential_ids"])
        self.assertIn("无时分", links[0]["note"])

    def test_late_upload_reported_as_single_event(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        late = result["late_uploads"]
        self.assertEqual(len(late), 2)
        merged = [
            item for item in late if item["instant_utc"] == "2026-09-01T01:30:00Z"
        ][0]
        self.assertEqual(merged["report_count"], 3)
        self.assertEqual(merged["reported_offsets"], ["+00:00", "+08:00"])
        self.assertTrue(merged["handled_as_single_event"])

    def test_usable_batches_tell_verifier_what_can_be_used(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        batches = {item["batch"]: item for item in result["usable_batches"]}
        self.assertIn("ordered_segment", batches["precise_instant_batch"]["usable_for"])
        self.assertIn("date_corroboration", batches["legacy_date_batch"]["usable_for"])

    def test_date_only_point_cannot_enter_precise_segment(self):
        """只剩日期点时，没有精确片段，精确距离为 0。"""
        ledger = LocationLedger()
        ledger.register_store_rows([
            {"id": 201, "设备编号": "TRAC-B02", "经纬度": "31.0,105.0", "记录时间": "2026-09-02"},
            {"id": 202, "设备编号": "TRAC-B02", "经纬度": "31.5,105.5", "记录时间": "2026-09-02"},
        ])
        result = verify_migration("TRAC-B02", read_mode="compat", ledger_override=ledger)
        self.assertEqual(result["precise_segments"], [])
        self.assertEqual(result["precise_distance_km"], 0)
        self.assertEqual(result["date_only_event_count"], 2)
        self.assertEqual(len(result["unusable_for_precise"]), 2)

    def test_duplicate_retry_does_not_fake_two_points(self):
        """兼容读法里同一批重试不能被当成两个点。"""
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        first_instant_points = [
            point for point in result["points"]
            if point["instant_utc"] == "2026-09-01T01:30:00Z"
        ]
        self.assertEqual(len(first_instant_points), 1)
        self.assertEqual(first_instant_points[0]["report_count"], 3)

    def test_device_runs_two_versions_in_parallel(self):
        result = verify_migration(TRACK, read_mode="compat", ledger_override=self.ledger)
        devices = {item["device_code"]: item for item in result["devices"]}
        self.assertIn(DEVICE, devices)
        self.assertTrue(devices[DEVICE]["parallel_versions"])
        self.assertIn("legacy-date", devices[DEVICE]["producer_versions"])
        self.assertIn("capture-tz", devices[DEVICE]["producer_versions"])

    def test_unknown_track_returns_error(self):
        result = verify_migration("不存在#NONE#", read_mode="compat",
                                  ledger_override=self.ledger)
        self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
