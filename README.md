# 野生动物追踪与研究系统

生态学家、野外考察队员和数据分析师共同追踪野生动物活动轨迹，记录行为观测数据，分析种群迁徙规律后按研究周期汇总报告。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 物种登记 | `species_register` | 物种档案 | 物种名称、保护等级、分布区域 |
| 追踪设备 | `tracking_device` | 设备档案 | 设备编号、设备类型、佩戴对象 |
| 位置记录 | `location_record` | 位置数据 | 设备编号、经纬度、海拔高度 |
| 行为观测 | `behavior_observe` | 观测记录 | 观测对象、行为类型、起止时间 |
| 栖息地调查 | `habitat_survey` | 调查数据 | 调查区域、植被类型、水源距离 |
| 种群普查 | `population_census` | 普查记录 | 普查区域、目标物种、调查方法 |
| 迁徙路线 | `migration_track` | 迁徙路径 | 追踪个体、起点区域、途经区域 |
| 救护记录 | `rescue_record` | 救护档案 | 救护对象、发现地点、伤病情況 |
| 遗传样本 | `genetic_sample` | 样本档案 | 样本编号、来源个体、样本类型 |
| 巡护记录 | `patrol_record` | 巡护日志 | 巡护路线、巡护人员、发现情况 |
| 影像档案 | `photo_archive` | 影像记录 | 拍摄对象、拍摄地点、影像类型 |
| 研究成果 | `research_output` | 研究产出 | 成果标题、研究主题、作者团队 |
| 威胁评估 | `threat_assessment` | 评估报告 | 评估对象、威胁类别、威胁程度 |
| 装备管理 | `equipment_mgmt` | 装备档案 | 装备名称、装备类型、购入日期 |
| 公众宣教 | `public_education` | 宣教资料 | 资料名称、宣教主题、目标受众 |
| 合作项目 | `cooperation_project` | 项目档案 | 项目名称、合作机构、项目周期 |
| 数据分析 | `data_analysis` | 分析记录 | 分析主题、数据来源、分析方法 |
| 年度总结 | `annual_summary` | 总结报告 | 报告年份、覆盖物种、主要发现 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，用于承载真实业务差异并维持36题位容量。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 位置采集时刻迁移

位置记录原先只有日期字符串（如 `2026-09-01`），现在要兼容带时区的采集时刻。
迁移期两种记录并行存在，读法可以在 `legacy`（旧）和 `compat`（新）之间切换。

| 位置 | 职责 |
| --- | --- |
| `backend/app/services/capture_time.py` | 解析日期/带时区时刻，签发**采集时刻兼容凭据** |
| `backend/app/services/location_ledger.py` | 采集台账：幂等登记、读法视图、补传归并 |
| `backend/app/services/migration_verify.py` | 迁徙验证：精确片段 vs 日级佐证 |
| `backend/app/routers/capture_time.py` | `/api/capture-time/*` 接口 |
| `frontend/src/views/CaptureTimeVerify.vue` | 验证工作台（侧栏「采集时刻迁移验证」） |

核心口径：

- 旧记录只有日期时，`instant_utc` 恒为 `null`、`time_of_day_known=false`，
  绝不把当天 00:00 当作一次精确采集（凭据里 `assumed_midnight` 固定为 `false`）。
- 新上报必须带时区（`+08:00` / `Z` 等），否则返回 `timezone_required`。
- 同一设备 + 同一 UTC 瞬间 + 同一坐标的重复上报，在**登记层**就归并为一个
  「实际采集事件」；兼容读法不会把并发重试各当成一个点。
- 精确片段只收带时区时刻的点，按 UTC 先后排序、按片段计长；只有日期的点进入
  `date_only_corroboration`，并给出补传/接办建议。
- `legacy` 读法只是视图：已登记的新定位不会删除，而是标记
  `retained_under_legacy` / `retained_new_event_keys`。
- `migration_track.记录时段` 等旧日期文本原样保留，已签认的路线按旧读法可回查。

常用接口：

```bash
# 预览一个时刻文本的兼容凭据
curl 'http://127.0.0.1:8000/api/capture-time/preview?raw=2026-09-01T09:30:00%2B08:00'
# 设备上报（同一 batch_id 重试只登记一次）
curl -X POST http://127.0.0.1:8000/api/capture-time/reports \
  -H 'content-type: application/json' \
  -d '{"batch_id":"U1","reports":[{"device_code":"LOCA-0001","capture_time":"2026-09-01T09:30:00+08:00","coordinates":"30.2,104.2"}]}'
# 迁徙验证（同时给两种读法视图）
curl 'http://127.0.0.1:8000/api/capture-time/verify?track_individual=LOCA-0001&read_mode=compat'
```

领域：应用开发
子方向：web前端/全栈开发
