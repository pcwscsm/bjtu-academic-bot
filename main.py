"""
教务助手 - 主入口。

运行模式:跑一次完整流程然后退出。可以放到 cron / GitHub Actions 里定时执行。
建议频率:每天 1-2 次(早上 8 点 + 晚上 8 点),足够覆盖所有时效需求。

流程:
  1. 加载配置和状态
  2. 登录(失败直接退出)
  3. 启动 NetworkRequestQueue
  4. 对每个 (Source, Notifier) 对:
     a. source.fetch -> items, state_updates
     b. 立刻把 state_updates 合进 state(seen_ids/first_seen 优先持久化,
        避免后续推送失败导致 item 被认作"新"再推一次)
     c. notifier.decide -> plans, notify_updates
     d. 推送 plans
     e. 把成功推送的 notify_updates 合进 state
  5. 保存 state
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import logging
import sys
from pathlib import Path

# 包导入
sys.path.insert(0, str(Path(__file__).parent.parent))

from academic_bot.core.auth import BjtuSession, BjtuLoginError
from academic_bot.core.feishu import FeishuPusher
from academic_bot.core.request_queue import NetworkRequestQueue
from academic_bot.core.state import (
    DEFAULT_MAX_SEEN, load_state, merge_slice, save_state, slice_state_for,
)
from academic_bot.notifiers.exam_notifier import ExamNotifier
from academic_bot.notifiers.grade_notifier import GradeNotifier
from academic_bot.notifiers.homework_notifier import HomeworkNotifier
from academic_bot.sources.exam_source import ExamSource
from academic_bot.sources.grade_source import GradeSource
from academic_bot.sources.homework_source import HomeworkSource


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def today_iso() -> str:
    return _dt.date.today().isoformat()


async def run_one(
    source,
    notifier,
    state,
    pusher: FeishuPusher,
    max_seen: int,
    dry_run: bool,
) -> None:
    name = source.name
    log = logging.getLogger(f"run.{name}")
    log.info("===== 开始处理 source=%s =====", name)

    state_slice = slice_state_for(state, name)
    try:
        items, src_updates = await source.fetch(state_slice)
    except Exception as e:
        log.exception("source.fetch 失败,跳过: %s", e)
        return

    # 第一步:state_updates 立即落地
    # (不能等 notifier 决策完才存,否则推送崩溃就会丢失"我已经见过这个 item"的事实)
    merge_slice(state, name, src_updates, max_seen=max_seen)

    if not items:
        log.info("source 无候选 item,跳过 notifier")
        return

    log.info("source 返回 %d 个候选 items", len(items))

    # 第二步:notifier 决策
    state_slice = slice_state_for(state, name)  # 用 merge 后的最新 slice
    try:
        plans, notify_updates = notifier.decide(items, state_slice, today_iso())
    except Exception as e:
        log.exception("notifier.decide 失败: %s", e)
        return

    log.info("notifier 决定推送 %d 条", len(plans))
    if dry_run:
        for p in plans:
            log.info(
                "[DRY] target=%s priority=%s title=%s",
                p.target, p.priority, p.title,
            )
        # dry-run 也要更新 notified_at,否则下次还会推
        merge_slice(state, name, notify_updates, max_seen=max_seen)
        return

    # 第三步:实际推送
    successful_ids: set[str] = set()
    for plan in plans:
        ok = await asyncio.to_thread(pusher.push, plan)
        if ok:
            successful_ids.add(plan.item_id)
        # 推送之间留 100ms 间隔,防止飞书限流
        await asyncio.sleep(0.1)

    # 第四步:只把"成功推送过的" notified_at 写回
    if "notified_at" in notify_updates:
        full_notified = notify_updates["notified_at"]
        filtered = {
            k: v for k, v in full_notified.items()
            if k in successful_ids or k in state_slice.get("notified_at", {})
        }
        notify_updates["notified_at"] = filtered

    merge_slice(state, name, notify_updates, max_seen=max_seen)


async def amain(args: argparse.Namespace) -> int:
    setup_logging(args.log_level)
    log = logging.getLogger("main")

    config_path = Path(args.config)
    state_path = Path(args.state)

    if not config_path.exists():
        log.error("找不到配置文件: %s", config_path)
        return 2

    config = json.loads(config_path.read_text(encoding="utf-8"))
    state = load_state(state_path)
    max_seen = config.get("max_seen", DEFAULT_MAX_SEEN)

    # 登录
    creds = config["credentials"]
    sess = BjtuSession(creds["stu_id"], creds["password"])
    try:
        await asyncio.to_thread(sess.login)
    except BjtuLoginError as e:
        log.error("登录失败: %s", e)
        return 3

    # 飞书
    pusher = FeishuPusher(config["feishu"])

    # 队列
    q = NetworkRequestQueue(
        max_concurrent_low=config.get("max_concurrent_low", 2)
    )

    # 装配 source/notifier 对
    sources_cfg = config.get("sources", {})
    pairs = []
    if sources_cfg.get("homework", {}).get("enabled", True):
        pairs.append((
            HomeworkSource(sess, q, sources_cfg.get("homework", {})),
            HomeworkNotifier(config.get("notifiers", {}).get("homework", {})),
        ))
    if sources_cfg.get("exam", {}).get("enabled", True):
        pairs.append((
            ExamSource(sess, q, sources_cfg.get("exam", {})),
            ExamNotifier(config.get("notifiers", {}).get("exam", {})),
        ))
    if sources_cfg.get("grade", {}).get("enabled", True):
        pairs.append((
            GradeSource(sess, q, sources_cfg.get("grade", {})),
            GradeNotifier(config.get("notifiers", {}).get("grade", {})),
        ))

    try:
        for source, notifier in pairs:
            await run_one(
                source, notifier, state, pusher,
                max_seen=max_seen, dry_run=args.dry_run,
            )
    finally:
        await q.shutdown()
        save_state(state_path, state)
        log.info("state 已保存到 %s", state_path)

    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="BJTU 教务助手")
    p.add_argument("--config", default="config.json")
    p.add_argument("--state", default="state.json")
    p.add_argument("--dry-run", action="store_true",
                   help="不真发飞书,只打印计划")
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args()

    sys.exit(asyncio.run(amain(args)))


if __name__ == "__main__":
    main()
