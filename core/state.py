"""
state.json 加载/保存 + 工具函数。

格式(每个 source 一个 slice):
{
    "version": 3,
    "sources": {
        "homework": {
            "seen_ids": ["...", "..."],          # FIFO,上限 max_seen
            "first_seen": {"id1": "2025-05-01"}, # 首次见到的日期
            "notified_at": {"id1": ["2025-05-01", "2025-05-08"]},
            "initial_done": true
        },
        "exam":  {...},
        "grade": {...}
    }
}
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STATE_VERSION = 3
DEFAULT_MAX_SEEN = 2000


def empty_slice() -> dict[str, Any]:
    return {
        "seen_ids": [],
        "first_seen": {},
        "notified_at": {},
        "initial_done": False,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": STATE_VERSION, "sources": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.error("state.json 损坏,使用空状态: %s", e)
        return {"version": STATE_VERSION, "sources": {}}

    # 版本迁移
    v = data.get("version", 1)
    if v < STATE_VERSION:
        data = _migrate(data, v)
    data.setdefault("sources", {})
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def slice_state_for(state: dict[str, Any], source_name: str) -> dict[str, Any]:
    """获取某 source 的 slice,不存在则返回空模板。"""
    return state["sources"].setdefault(source_name, empty_slice())


def merge_slice(
    state: dict[str, Any],
    source_name: str,
    updates: dict[str, Any],
    max_seen: int = DEFAULT_MAX_SEEN,
) -> None:
    """
    把 source 返回的 state_updates 合并回 slice。
    特别处理:
    - seen_ids: 追加新 id,FIFO 截断
    - first_seen / notified_at: dict 合并(新值覆盖)
    - 其他字段: 覆盖
    """
    sl = slice_state_for(state, source_name)
    for k, v in updates.items():
        if k == "seen_ids":
            existing = set(sl.get("seen_ids", []))
            new_seen = list(sl.get("seen_ids", []))
            for nid in v:
                if nid not in existing:
                    new_seen.append(nid)
                    existing.add(nid)
            # FIFO 截断
            if len(new_seen) > max_seen:
                new_seen = new_seen[-max_seen:]
            sl["seen_ids"] = new_seen
        elif k in ("first_seen", "notified_at"):
            existing_dict = sl.get(k, {})
            existing_dict.update(v)
            sl[k] = existing_dict
        else:
            sl[k] = v


def _migrate(data: dict[str, Any], from_version: int) -> dict[str, Any]:
    """简单的前向迁移占位。当前没有需要复杂迁移的版本。"""
    log.info("迁移 state from v%d -> v%d", from_version, STATE_VERSION)
    data["version"] = STATE_VERSION
    data.setdefault("sources", {})
    return data
