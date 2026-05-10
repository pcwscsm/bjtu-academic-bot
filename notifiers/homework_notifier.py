"""
HomeworkNotifier - 作业推送策略。

策略:
  1. 新发布(item.id 不在 notified_at):立即推一次,普通优先级
  2. ddl ≤ ddl_warn_days(默认 3) 且未提交:每天推一次
  3. ddl ≤ ddl_urgent_days(默认 1) 且未提交:升级为 urgent,标题加 🔥
  4. 已提交(submit_count > 0 且 sub_status 表明已提交):停止追踪
  5. 已过期(end_time 在过去):停止追踪

"已提交" 的判定:
  HomeworkEntity 字段:submit_count, sub_status
  实际 BJTU 接口里 sub_status 是字符串如 "已提交"/"未提交"/"已批阅"
  保险起见同时看 score 字段(已批阅会有分数)。
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Any

from ..core.notifier import Notifier, PushPlan

log = logging.getLogger(__name__)


def _parse_dt(s: str) -> _dt.datetime | None:
    """BJTU end_time 格式如 '2025-06-15 23:59:59' 或 '2025-06-15 23:59'。"""
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    return None


def _is_submitted(raw: dict[str, Any]) -> bool:
    """
    判断"我"是否已经提交了这个作业。

    实测 BJTU `homeWork.shtml?method=getHomeWorkList` 接口返回的字段:
      - submitCount / allCount  -> 全班提交进度,不反映个人状态
      - score                   -> 作业满分(如 '15'),不是个人得分
      - subStatus               -> 个人提交状态,但**该接口可能不返回**
      - stu_score               -> 个人得分,该接口也不返回

    所以这个判断只在 subStatus 真的存在时生效。否则保守地返回 False
    (= 继续追踪推送),代价是已交的作业偶尔还会提醒,但不会漏推。
    要拿到个人提交状态,得另外调 homework 详情接口,以后扩展。
    """
    sub_status = (raw.get("sub_status") or "").strip()
    if not sub_status:
        return False  # 没数据 -> 保守认为未提交
    if "未" in sub_status:
        return False
    if any(kw in sub_status for kw in ("已提交", "已批阅", "通过")):
        return True
    return False


class HomeworkNotifier(Notifier):
    name = "homework"

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.warn_days: int = config.get("ddl_warn_days", 3)
        self.urgent_days: int = config.get("ddl_urgent_days", 1)
        # 默认所有 homework 都用同一个 target,但允许按类型分流
        self.target_by_type: dict[str, str] = config.get(
            "target_by_type", {}
        )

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

            # 跳过:已提交
            if _is_submitted(raw):
                continue

            # 跳过:已过期
            ddl = _parse_dt(raw.get("end_time", ""))
            if ddl and ddl.date() < today:
                continue

            never_pushed = len(history) == 0
            already_today = today_iso in history

            # 同一天最多推一次(任何级别)
            if already_today:
                continue

            # 计算还剩几天
            days_left = None
            if ddl:
                days_left = (ddl.date() - today).days

            # 决策:紧急程度由 days_left 决定,never_pushed 只控制最低门槛
            #  - 紧急窗 (≤urgent_days):无论是否推过,每天推一次,红色
            #  - 警告窗 (≤warn_days):无论是否推过,每天推一次,橙色
            #  - 警告窗外 + never_pushed:推一次"新发布",蓝色
            #  - 警告窗外 + 已推过:不推
            tag = "🆕"
            color = "blue"
            priority = "normal"
            title_suffix = "新发布"

            if days_left is not None and days_left <= self.urgent_days:
                tag = "🔥"
                color = "red"
                priority = "urgent"
                title_suffix = (
                    "今天截止" if days_left == 0
                    else f"还剩 {days_left} 天"
                )
            elif days_left is not None and days_left <= self.warn_days:
                tag = "⚠️"
                color = "orange"
                priority = "high"
                title_suffix = f"还剩 {days_left} 天"
            elif not never_pushed:
                # 警告窗外且已推过 -> 不推
                continue

            # target 选择
            target = self.target_by_type.get(it["type"], self.target)

            title = f"{tag} {it['type']}{title_suffix} - {it['title']}"
            ddl_str = raw.get("end_time", "(未知)")
            body = (
                f"**截止时间**:{ddl_str}\n"
                f"**课程**:{raw.get('course_name', '?')}\n"
                f"**类型**:{it['type']}\n\n"
                f"---\n\n"
                f"{(it.get('content') or '(无内容)')[:500]}"
            )

            plans.append(PushPlan(
                item_id=iid,
                title=title,
                body=body,
                target=target,
                priority=priority,
                color=color,
            ))
            history.append(today_iso)
            notified_at[iid] = history

        updates: dict[str, Any] = {"notified_at": notified_at}
        return plans, updates