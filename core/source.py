"""
Source 抽象基类。

复用 Email Bot v1.3 的契约:
    fetch(state_slice) -> (items, state_updates)

每个 Source 负责:
1. 从某个数据源(教务系统某个接口)抓取原始数据
2. 转换为统一的 Item dict 格式
3. 与 state_slice 比对,只返回"新出现的"items
4. 返回 state_updates 让上层合并回 state.json

Item 统一 schema:
{
    "id": str,           # 稳定 ID,用于去重
    "source": str,       # 来源标识,如 "homework"
    "type": str,         # 子类型,如 "homework" / "course_design" / "exam" / "grade"
    "title": str,        # 标题(用于推送)
    "content": str,      # 详情(用于推送/LLM 摘要)
    "raw": dict,         # 原始字段,Notifier 可能需要(如 ddl、分数等)
    "first_seen": str,   # ISO date,首次看到的日期
}
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class Source(ABC):
    """所有数据源的基类。"""

    name: str = "unnamed"  # 子类必须覆盖,作为 state 中的 key

    @abstractmethod
    async def fetch(
        self, state_slice: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """
        参数:
            state_slice: 该 source 在 state.json 中的子状态
                         约定结构: {
                             "seen_ids": [...],           # FIFO 队列,上限 by config
                             "notified_at": {id: [date,...]},
                             "first_seen": {id: date},    # 首次见到的日期
                             "initial_done": bool,        # 是否已完成首次基线
                         }

        返回:
            items: 本次抓取到的"新"或"需重新评估"的 items
                   (Notifier 会再做一次推送决策,所以这里宁可多给)
            state_updates: 要写回 state_slice 的更新(浅合并)
        """
        ...
