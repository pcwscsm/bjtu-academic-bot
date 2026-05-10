"""
Notifier 抽象基类。

设计意图:把"抓到了什么"和"该不该推、用什么口吻推"解耦。

Source.fetch 给我所有"候选" items,Notifier 决定:
- 哪些今天该推
- 用什么 emoji / 紧急程度
- 推到哪个飞书群(target)

每个 Notifier 持有自己的策略(如作业的"最后三天每天推")。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PushPlan:
    """一条推送计划。"""

    item_id: str                 # 关联的 item id,用于事后写 notified_at
    title: str                   # 推送标题
    body: str                    # 推送正文(Markdown)
    target: str = "default"      # 飞书 webhook 的 key (config.feishu.webhooks 里的)
    priority: str = "normal"     # "low" / "normal" / "high" / "urgent"
    color: str = "blue"          # 飞书卡片色: blue/green/orange/red/grey
    extras: dict[str, Any] = field(default_factory=dict)


class Notifier(ABC):
    """决策器。"""

    name: str = "unnamed"

    def __init__(self, config: dict[str, Any]) -> None:
        """
        config 是该 notifier 在 config.json 里的子配置,如:
            { "target": "homework", "ddl_warn_days": 3, "ddl_urgent_days": 1 }
        """
        self.config = config
        self.target = config.get("target", "default")

    @abstractmethod
    def decide(
        self,
        items: list[dict[str, Any]],
        state_slice: dict[str, Any],
        today_iso: str,
    ) -> tuple[list[PushPlan], dict[str, Any]]:
        """
        参数:
            items: Source.fetch 返回的候选 items
            state_slice: 当前 source 的状态(只读视图,但允许返回更新)
            today_iso: 今日日期,YYYY-MM-DD

        返回:
            plans: 今天要发的推送
            state_updates: 要合并回 state_slice 的字段(主要是 notified_at)
        """
        ...
