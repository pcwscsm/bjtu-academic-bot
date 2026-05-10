"""
HomeworkSource - 通过智慧课程平台 (123.121.147.7:88) 拉取作业。

参考 SmartCurriculumPlatformRepository.kt:
  1. 先拿当前学期 xqCode
  2. 根据 xqCode 拿课程列表
  3. 遍历每门课,subType=0/1/2 分别拉 作业/课程设计/实验报告
  4. 把每条 homework 转成统一的 Item

ID 策略:
  upId 是教务系统给的稳定主键(对应 HomeworkEntity.upId),
  组合 (upId, homeworkType) 作为 Item.id 即可保证全局唯一。

策略:
  首次基线模式 (initial_done=false):只填充 seen_ids/first_seen,不返回 items
  正常模式:返回所有"未提交且未过期"的 homework 让 Notifier 决策
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import logging
from typing import Any

from ..core.auth import BjtuSession
from ..core.request_queue import NetworkRequestQueue
from ..core.source import Source

log = logging.getLogger(__name__)

PLATFORM_BASE = "http://123.121.147.7:88"

HOMEWORK_TYPE_NAME = {0: "作业", 1: "课程设计", 2: "实验报告"}


def _today() -> str:
    return _dt.date.today().isoformat()


class HomeworkSource(Source):
    name = "homework"

    def __init__(
        self,
        session: BjtuSession,
        queue: NetworkRequestQueue,
        config: dict[str, Any],
    ) -> None:
        self.session = session
        self.queue = queue
        self.config = config
        # 哪些 homework_type 抓:默认全抓
        self.types: list[int] = config.get("types", [0, 1, 2])

    async def fetch(
        self, state_slice: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            await asyncio.to_thread(self._init_platform_session)
        except Exception as e:
            log.exception("初始化智慧课程平台会话失败: %s", e)
            return [], {}

        try:
            xq_code = await self.queue.enqueue_high(
                "homework_get_xq",
                lambda: asyncio.to_thread(self._get_current_xq_code),
            )
            courses = await self.queue.enqueue_high(
                f"homework_get_courses_{xq_code}",
                lambda: asyncio.to_thread(self._get_course_list, xq_code),
            )
            log.info(
                "学期 %s, %d 门课程, 抓取 subTypes=%s",
                xq_code, len(courses), self.types,
            )
        except Exception as e:
            log.exception("拉学期/课程列表失败: %s", e)
            return [], {}

        all_items: list[dict[str, Any]] = []
        # 每门课每个 subType 一个低优先级请求
        tasks = []
        for course in courses:
            for sub_type in self.types:
                tasks.append(self._fetch_one(course, sub_type))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for res in results:
            if isinstance(res, Exception):
                log.warning("作业子请求失败: %s", res)
                continue
            all_items.extend(res)
        log.info("汇总 %d 条作业(含课设/实验报告)", len(all_items))

        items, state_updates = self._diff_with_state(all_items, state_slice)
        return items, state_updates

    # ---------- 内部 HTTP ----------

    def _init_platform_session(self) -> None:
        """
        参考 SmartCurriculumPlatformRepository.initClient:
          - GET https://mis.bjtu.edu.cn/module/module/28/  (触发智慧课程平台 SSO)
          - GET 一次 message.shtml?method=getArticleList 拿 sessionId,
            存到后续请求 header
        """
        r0 = self.session.session.get("https://mis.bjtu.edu.cn/module/module/28/", allow_redirects=True)
        if r0.status_code != 200:
            log.warning("智慧课程平台跳转异常: status=%d url=%s", r0.status_code, r0.url)
        # 拉 sessionId
        url = (
            f"{PLATFORM_BASE}/ve/back/coursePlatform/message.shtml"
            "?method=getArticleList"
        )
        r = self.session.session.get(url, headers=self._headers())
        r.raise_for_status()
        data = r.json()
        sid = data.get("sessionId")
        if sid:
            self._session_id = sid
            log.debug("智慧课程平台 sessionId 已就绪: %s...", sid[:8])
        else:
            self._session_id = ""
            log.warning("没拿到 sessionId, JSON keys: %s", list(data.keys()))

    def _headers(self) -> dict[str, str]:
        h = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": f"{PLATFORM_BASE}",
            "X-Requested-With": "XMLHttpRequest",
        }
        sid = getattr(self, "_session_id", "")
        if sid:
            h["sessionid"] = sid
        return h

    def _get_current_xq_code(self) -> str:
        url = (
            f"{PLATFORM_BASE}/ve/back/rp/common/teachCalendar.shtml"
            "?method=queryCurrentXq"
        )
        r = self.session.session.get(url, headers=self._headers())
        r.raise_for_status()
        data = r.json()
        return data["result"][0]["xqCode"]

    def _get_course_list(self, xq_code: str) -> list[dict[str, Any]]:
        url = (
            f"{PLATFORM_BASE}/ve/back/coursePlatform/course.shtml"
            f"?method=getCourseList&pagesize=100&page=1&xqCode={xq_code}"
        )
        r = self.session.session.get(url, headers=self._headers())
        r.raise_for_status()
        data = r.json()
        return data.get("courseList") or []

    async def _fetch_one(
        self, course: dict[str, Any], sub_type: int
    ) -> list[dict[str, Any]]:
        # course 字段(实测): id, name, course_num, teacher_name, fz_id, xq_code 等
        c_id = course.get("id") or course.get("course_num")
        course_name = course.get("name") or "?"

        async def _op() -> list[dict[str, Any]]:
            url = (
                f"{PLATFORM_BASE}/ve/back/coursePlatform/homeWork.shtml"
                f"?method=getHomeWorkList&cId={c_id}&subType={sub_type}"
                "&page=1&pagesize=100"
            )
            r = await asyncio.to_thread(
                self.session.session.get, url, headers=self._headers()
            )
            r.raise_for_status()
            data = r.json() or {}

            # 接口约定(实测):
            # - 有作业:    返回 {"courseNoteList": [...], ...}
            # - 没作业:    返回 {"STATUS": "2", "message": "没有数据", "total": 0}
            # 所以 STATUS=2 + total=0 是正常空响应,不打 warning
            if data.get("STATUS") == "2" or data.get("total") == 0:
                return []

            hw_list = data.get("courseNoteList") or []
            if not hw_list:
                # 既不是空响应也找不到列表 -> 接口可能改了
                log.warning(
                    "课程 %s subType=%d 响应未识别,JSON keys=%s, dump=%s",
                    course_name, sub_type,
                    list(data.keys()), str(data)[:300],
                )
                return []

            items = []
            for hw in hw_list:
                if not isinstance(hw, dict):
                    continue
                up_id = hw.get("id")
                if up_id is None:
                    continue
                item_id = f"hw-{sub_type}-{up_id}"
                title = hw.get("title", "(无标题)")
                end_time = hw.get("end_time") or ""
                items.append({
                    "id": item_id,
                    "source": self.name,
                    "type": HOMEWORK_TYPE_NAME.get(sub_type, "作业"),
                    "title": f"[{course_name}] {title}",
                    "content": hw.get("content") or "",
                    "raw": {
                        "course_id": hw.get("course_id"),
                        "course_name": course_name,
                        "end_time": end_time,
                        "open_date": hw.get("open_date") or "",
                        "create_date": hw.get("create_date") or "",
                        "status": hw.get("status"),
                        "submit_count": hw.get("submitCount"),
                        "all_count": hw.get("allCount"),
                        "sub_status": hw.get("subStatus") or "",
                        "homework_type": sub_type,
                        "score": hw.get("score") or hw.get("stu_score") or "",
                    },
                })
            return items

        # 走低优先级队列控并发
        return await self.queue.enqueue_low(
            f"homework_{sub_type}_{c_id}", _op
        )

    # ---------- 状态比对 ----------

    def _diff_with_state(
        self,
        all_items: list[dict[str, Any]],
        state_slice: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        seen_set = set(state_slice.get("seen_ids", []))
        first_seen_map: dict[str, str] = dict(state_slice.get("first_seen", {}))
        today = _today()
        initial_done = state_slice.get("initial_done", False)

        new_ids: list[str] = []
        for it in all_items:
            iid = it["id"]
            if iid not in seen_set:
                new_ids.append(iid)
                first_seen_map[iid] = today
                seen_set.add(iid)
            it["first_seen"] = first_seen_map.get(iid, today)

        # 状态更新
        updates: dict[str, Any] = {
            "seen_ids": new_ids,           # merge_slice 会做并集 + FIFO
            "first_seen": first_seen_map,
        }

        if not initial_done:
            # 首次基线:吞掉所有 items,只更新状态
            log.info(
                "homework 首次基线模式,吞掉 %d 条 items",
                len(all_items),
            )
            updates["initial_done"] = True
            return [], updates

        # 正常模式:把所有"还要追踪"的 items 给 Notifier
        # 这里宁可多给:Notifier 会用 status/end_time 自己判
        return all_items, updates