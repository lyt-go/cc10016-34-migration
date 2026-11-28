"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

资源路由含 ``/api/{module}/{entry_id}`` 这样的动态段落，会抢先匹配
``/api/capture-time/preview`` 这类固定路径，所以固定前缀路由必须排在它前面。
"""
from __future__ import annotations

from app.routers import capture_time, cross_module, resource

ROUTERS = [cross_module, capture_time, resource]
