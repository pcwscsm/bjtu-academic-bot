"""
GradeSource - 成绩。

数据源:https://aa.bjtu.edu.cn/score/scores/stu/view/?page=1&perpage=500&ctype=
解析参考 MisDataManager.java::getGrade

ID 策略:
  hash(year + course_name + teacher) — 即便补考重新出分,course 名一样
  但学年学期会变,所以足够稳定。

  *为什么不用单纯的 course_name?*
  因为有些课跨学期重修,会出现重复的 course_name 但 year 不同。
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

GRADE_URL_TPL = (
    "https://aa.bjtu.edu.cn/score/scores/stu/view/"
    "?page=1&perpage=500&ctype={ctype}"
)


def _today_iso() -> str:
    return _dt.date.today().isoformat()


def _hash_id(*parts: str) -> str:
    h = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"grade-{h}"


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


class GradeSource(Source):
    name = "grade"

    def __init__(
        self,
        session: BjtuSession,
        queue: NetworkRequestQueue,
        config: dict[str, Any],
    ) -> None:
        self.session = session
        self.queue = queue
        self.config = config
        # ctype: "" = 全部学期; "1" = 当前学期。默认全部
        self.ctype: str = str(config.get("ctype", ""))

    async def fetch(
        self, state_slice: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            self.session.ensure_aa_login()
        except Exception as e:
            log.exception("aa 登录失败,跳过成绩抓取: %s", e)
            return [], {}

        url = GRADE_URL_TPL.format(ctype=self.ctype)
        try:
            html = await self.queue.enqueue_high(
                f"grade_fetch_{self.ctype}",
                lambda: asyncio.to_thread(_fetch_html, self.session, url),
            )
        except Exception as e:
            log.exception("拉成绩页面失败: %s", e)
            return [], {}

        items = self._parse(html)
        return self._diff_with_state(items, state_slice)

    @staticmethod
    def _parse(html: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        table = soup.select_one("table")
        if table is None:
            log.warning("成绩页面找不到 table")
            return []

        rows = table.select("tr")
        if len(rows) < 2:
            return []
        rows = rows[1:]  # 去表头

        items: list[dict[str, Any]] = []
        for row in rows:
            tds = row.select("td")
            if len(tds) < 7:
                continue
            try:
                year = _clean(tds[1].get_text())
                course_name = _clean(tds[2].get_text())
                gpa = _clean(tds[3].get_text()) or "0.0"
                score = _clean(tds[4].get_text())
                teacher = _clean(tds[6].get_text())
            except IndexError:
                continue

            # 当成绩还没出时,score 可能是空 / "-" / "未发布"
            if not score or score in ("-", "未发布", "暂无"):
                continue

            iid = _hash_id(year, course_name, teacher)

            # 试图判断是否数字成绩 + 是否挂科
            is_failed = False
            try:
                num = float(score)
                if num < 60:
                    is_failed = True
            except ValueError:
                # 五级制:不及格
                if score.strip() in ("不及格", "F", "fail"):
                    is_failed = True

            items.append({
                "id": iid,
                "source": GradeSource.name,
                "type": "成绩",
                "title": f"[{year}] {course_name}",
                "content": (
                    f"成绩:{score}\n"
                    f"绩点:{gpa}\n"
                    f"教师:{teacher}"
                ),
                "raw": {
                    "year": year,
                    "course_name": course_name,
                    "score": score,
                    "gpa": gpa,
                    "teacher": teacher,
                    "is_failed": is_failed,
                },
            })
        return items

    def _diff_with_state(
        self,
        items: list[dict[str, Any]],
        state_slice: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        seen_set = set(state_slice.get("seen_ids", []))
        first_seen_map = dict(state_slice.get("first_seen", {}))
        today = _today_iso()
        initial_done = state_slice.get("initial_done", False)

        for it in items:
            iid = it["id"]
            if iid not in seen_set:
                first_seen_map[iid] = today
                seen_set.add(iid)
            it["first_seen"] = first_seen_map.get(iid, today)

        updates = {
            "seen_ids": [it["id"] for it in items],
            "first_seen": first_seen_map,
        }
        if not initial_done:
            log.info("grade 首次基线模式,吞掉 %d 条", len(items))
            updates["initial_done"] = True
            return [], updates

        return items, updates


def _fetch_html(session: BjtuSession, url: str) -> str:
    r = session.session.get(url)
    r.raise_for_status()
    return r.text