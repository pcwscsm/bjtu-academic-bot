"""
ExamNotifier - 考试推送策略。

需求:
  - 发布那一天推一次(即 item.first_seen == today)
  - 考前一天推一次

实现:
  notified_at 里只可能有最多两条:
    1. 发布日的推送(first_seen 那天)
    2. 考前一天的推送(exam_date - 1 那天)
  靠 first_seen 和 raw.exam_date 双锚点判断。
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Any

from ..core.notifier import Notifier, PushPlan

log = logging.getLogger(__name__)


class ExamNotifier(Notifier):
    name = "exam"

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
        today = _dt.date.fromisoformat(today_iso)

        for it in items:
            iid = it["id"]
            raw = it["raw"]
            history = notified_at.get(iid, [])
            already_today = today_iso in history
            if already_today:
                continue

            first_seen = it.get("first_seen", today_iso)
            should_push = False
            kind = ""

            # 1. 发布日(首次见到该 item 的那天)
            if first_seen == today_iso and "publish" not in (
                "|".join(history)
            ):
                # 用 history 字符串前缀做幂等标记
                should_push = True
                kind = "publish"

            # 2. 考前一天
            exam_date_str = raw.get("exam_date", "")
            if exam_date_str:
                try:
                    exam_date = _dt.date.fromisoformat(exam_date_str)
                    if (
                        exam_date - today == _dt.timedelta(days=1)
                        and "preday" not in "|".join(history)
                    ):
                        should_push = True
                        kind = "preday"
                except ValueError:
                    pass

            if not should_push:
                continue

            if kind == "publish":
                title = f"📝 新考试发布 - {it['title']}"
                color = "blue"
                priority = "normal"
            else:  # preday
                title = f"⏰ 考试明天 - {it['title']}"
                color = "orange"
                priority = "high"

            body = (
                f"**课程**:{raw.get('course', '?')}\n"
                f"**时间**:{raw.get('exam_time', '?')}\n"
                f"**地点**:{raw.get('detail', '?')}\n"
                f"**状态**:{raw.get('status', '')}"
            )

            plans.append(PushPlan(
                item_id=iid,
                title=title,
                body=body,
                target=self.target,
                priority=priority,
                color=color,
            ))
            # 记录:用 "today_iso:kind" 作为 history 项,便于幂等
            history.append(f"{today_iso}:{kind}")
            notified_at[iid] = history

        return plans, {"notified_at": notified_at}
