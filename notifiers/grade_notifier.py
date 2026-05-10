"""
GradeNotifier - 成绩推送策略。

需求:发布就推一次,只推一次。
  - 每条 item.id 在 notified_at 中存在即视为已推
  - 挂科(is_failed=True)用红色卡片 + 🚨
  - 否则用绿色 + 🎓
"""
from __future__ import annotations

import logging
from typing import Any

from ..core.notifier import Notifier, PushPlan

log = logging.getLogger(__name__)


class GradeNotifier(Notifier):
    name = "grade"

    def decide(
        self,
        items: list[dict[str, Any]],
        state_slice: dict[str, Any],
        today_iso: str,
    ) -> tuple[list[PushPlan], dict[str, Any]]:
        notified_at: dict[str, list[str]] = {
            k: list(v) for k, v in state_slice.get("notified_at", {}).items()
        }
        plans: list[PushPlan] = []

        for it in items:
            iid = it["id"]
            if iid in notified_at and notified_at[iid]:
                continue  # 已推过

            raw = it["raw"]
            is_failed = raw.get("is_failed", False)
            score = raw.get("score", "?")

            if is_failed:
                title = f"🚨 成绩警告 - {it['title']}"
                color = "red"
                priority = "high"
                badge = "⚠️ 不及格"
            else:
                # 高分加点彩头
                try:
                    if float(score) >= 90:
                        title = f"🎉 优异成绩 - {it['title']}"
                        color = "green"
                        priority = "normal"
                        badge = "🌟"
                    else:
                        title = f"🎓 新成绩 - {it['title']}"
                        color = "green"
                        priority = "normal"
                        badge = ""
                except (ValueError, TypeError):
                    title = f"🎓 新成绩 - {it['title']}"
                    color = "green"
                    priority = "normal"
                    badge = ""

            body = (
                f"{badge}\n"
                f"**课程**:{raw.get('course_name', '?')}\n"
                f"**成绩**:{score}\n"
                f"**绩点**:{raw.get('gpa', '?')}\n"
                f"**学期**:{raw.get('year', '?')}\n"
                f"**教师**:{raw.get('teacher', '?')}"
            )

            plans.append(PushPlan(
                item_id=iid,
                title=title,
                body=body,
                target=self.target,
                priority=priority,
                color=color,
            ))
            notified_at[iid] = [today_iso]

        return plans, {"notified_at": notified_at}
