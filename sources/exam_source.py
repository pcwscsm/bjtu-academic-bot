"""
ExamSource - 考试日程。

数据源:https://aa.bjtu.edu.cn/examine/examplanstudent/stulist/
解析参考 MisDataManager.java::getExamSchedule

字段(td 列):
  1: type    考试类型(期末/期中/补考)
  2: course  课程名
  3: time    考试时间(原始字符串,如 "2025-06-23 09:00-11:00")
  4: status  状态
  5: detail  详情(地点+座位号)

ID 策略:
  考试时间+课程名几乎不重复;用 hash(course + time) 作 id 即可。
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from ..core.auth import BjtuSession
from ..core.request_queue import NetworkRequestQueue
from ..core.source import Source

log = logging.getLogger(__name__)

EXAM_URL = "https://aa.bjtu.edu.cn/examine/examplanstudent/stulist/"


def _today_iso() -> str:
    return _dt.date.today().isoformat()


def _hash_id(*parts: str) -> str:
    h = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"exam-{h}"


def _try_parse_exam_date(text: str) -> _dt.date | None:
    """从 '2025-06-23 09:00-11:00' 之类提取日期。"""
    if not text:
        return None
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if not m:
        return None
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


class ExamSource(Source):
    name = "exam"

    def __init__(
        self,
        session: BjtuSession,
        queue: NetworkRequestQueue,
        config: dict[str, Any],
    ) -> None:
        self.session = session
        self.queue = queue
        self.config = config

    async def fetch(
        self, state_slice: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            self.session.ensure_aa_login()
        except Exception as e:
            log.exception("aa 登录失败,跳过考试抓取: %s", e)
            return [], {}

        try:
            html = await self.queue.enqueue_high(
                "exam_fetch",
                lambda: asyncio.to_thread(_fetch_html, self.session, EXAM_URL),
            )
        except Exception as e:
            log.exception("拉考试页面失败: %s", e)
            return [], {}

        items = self._parse(html)
        return self._diff_with_state(items, state_slice)

    @staticmethod
    def _parse(html: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        tbody = soup.select_one("tbody")
        if tbody is None:
            log.warning("考试页面找不到 tbody,可能未登录或页面改版")
            return []

        items: list[dict[str, Any]] = []
        for tr in tbody.select("tr"):
            tds = tr.select("td")
            if len(tds) < 6:
                continue
            try:
                exam_type = tds[1].get_text(strip=True)
                course = tds[2].get_text(strip=True)
                exam_time = tds[3].get_text(strip=True)
                status = tds[4].get_text(strip=True)
                detail = tds[5].get_text(strip=True)
            except IndexError:
                continue

            iid = _hash_id(course, exam_time)
            d = _try_parse_exam_date(exam_time)
            items.append({
                "id": iid,
                "source": ExamSource.name,
                "type": exam_type or "考试",
                "title": f"[{exam_type}] {course}",
                "content": (
                    f"时间:{exam_time}\n"
                    f"地点:{detail}\n"
                    f"状态:{status}"
                ),
                "raw": {
                    "course": course,
                    "exam_time": exam_time,
                    "exam_date": d.isoformat() if d else "",
                    "detail": detail,
                    "status": status,
                    "exam_type": exam_type,
                },
            })
        return items

    def _diff_with_state(
        self,
        items: list[dict[str, Any]],
        state_slice: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        seen_set = set(state_slice.get("seen_ids", []))
        first_seen_map: dict[str, str] = dict(state_slice.get("first_seen", {}))
        today = _today_iso()
        initial_done = state_slice.get("initial_done", False)

        for it in items:
            iid = it["id"]
            if iid not in seen_set:
                first_seen_map[iid] = today
                seen_set.add(iid)
            it["first_seen"] = first_seen_map.get(iid, today)

        updates: dict[str, Any] = {
            "seen_ids": [it["id"] for it in items],
            "first_seen": first_seen_map,
        }
        if not initial_done:
            log.info("exam 首次基线模式,吞掉 %d 条", len(items))
            updates["initial_done"] = True
            return [], updates

        return items, updates


def _fetch_html(session: BjtuSession, url: str) -> str:
    r = session.session.get(url)
    r.raise_for_status()
    return r.text