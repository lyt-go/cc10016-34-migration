"""演示用采集台账预热：启动时装入迁移期的典型数据。

场景与验证用例一致：
  * 一台设备（LOCA-0001）有一条只有 ``2026-09-01`` 的旧点；
  * 切换期间收到两条时区不同、但同一瞬间的新消息（+08:00 与 Z）；
  * 网络中断后重试同一批，并补传第二个时刻；
  * migration_track 里已有一条按旧日期文本签认的路线，供旧读法回查。

只跑一次；测试直接构造 ``LocationLedger``，不依赖这里的全局状态。
"""
from __future__ import annotations

from app.services.location_ledger import ledger
from app.store import store

DEMO_DEVICE = "LOCA-0001"


def seed_demo_capture() -> None:
    if ledger.read_mode != "compat" or ledger.all_events():
        return

    # 旧路线：只有日期，已签认。记录时段保持原样。
    track_rows = store.rows("migration_track")
    if not any(str(row.get("追踪个体", "")) == DEMO_DEVICE for row in track_rows):
        track_rows.append({
            "id": max((int(row.get("id", 0)) for row in track_rows), default=0) + 1,
            "status": "已验证",
            "pending": False,
            "abnormal": False,
            "追踪个体": DEMO_DEVICE,
            "起点区域": "轿子雪山南坡",
            "途经区域": "普渡河谷",
            "终点区域": "滇池北岸",
            "迁徙距离": "19.74",
            "记录人": "野外队（旧表）",
            "记录时段": "2026-09-01",
            "备注说明": "迁移前签认，仅有日期",
        })

    # 旧点：日期文本原样保留。
    ledger.register_legacy_record(
        record_id=None,
        device_code=DEMO_DEVICE,
        raw_time="2026-09-01",
        latitude=30.100,
        longitude=104.100,
        source="legacy_record",
    )

    # 切换期间的新消息：同一瞬间、两种时区写法。
    ledger.ingest_reports([{
        "device_code": DEMO_DEVICE,
        "capture_time": "2026-09-01T09:30:00+08:00",
        "coordinates": "30.200,104.200",
    }], batch_id="DEMO-UPLOAD-1")

    # 网络中断后重试：同批重发 + 补传第二个时刻。
    ledger.ingest_reports([
        {
            "device_code": DEMO_DEVICE,
            "capture_time": "2026-09-01T01:30:00Z",
            "coordinates": "30.200,104.200",
        },
        {
            "device_code": DEMO_DEVICE,
            "capture_time": "2026-09-01T11:00:00+08:00",
            "coordinates": "30.350,104.310",
        },
    ], batch_id="DEMO-UPLOAD-1", late_upload=True)
