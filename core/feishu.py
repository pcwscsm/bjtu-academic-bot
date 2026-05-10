"""
飞书推送 + 分群路由。

config.json 里的 feishu 段:
{
    "feishu": {
        "webhooks": {
            "default":      "https://open.feishu.cn/open-apis/bot/v2/hook/xxx-default",
            "homework":     "https://open.feishu.cn/open-apis/bot/v2/hook/xxx-hw",
            "exam":         "https://open.feishu.cn/open-apis/bot/v2/hook/xxx-exam",
            "grade":        "https://open.feishu.cn/open-apis/bot/v2/hook/xxx-grade"
        },
        "use_card": true
    }
}

每个 PushPlan.target 是上面 webhooks 的 key。
找不到 target 就回退到 "default"。
"""
from __future__ import annotations

import logging
from typing import Any

import requests

from .notifier import PushPlan

log = logging.getLogger(__name__)

# 飞书卡片 header 颜色合法值
_VALID_COLORS = {"blue", "wathet", "turquoise", "green", "yellow",
                 "orange", "red", "carmine", "violet", "purple",
                 "indigo", "grey", "default"}


class FeishuPusher:
    def __init__(self, config: dict[str, Any]) -> None:
        self.webhooks: dict[str, str] = config.get("webhooks", {})
        if "default" not in self.webhooks:
            raise ValueError(
                "config.feishu.webhooks 必须至少有一个 'default' 项"
            )
        self.use_card = config.get("use_card", True)

    def _resolve_url(self, target: str) -> tuple[str, str]:
        """返回 (url, 实际使用的 key)。"""
        url = self.webhooks.get(target)
        if url:
            return url, target
        log.warning("找不到 webhook target=%s, 回退到 default", target)
        return self.webhooks["default"], "default"

    def push(self, plan: PushPlan) -> bool:
        url, used_target = self._resolve_url(plan.target)
        if self.use_card:
            payload = self._build_card(plan)
        else:
            payload = self._build_text(plan)

        try:
            r = requests.post(url, json=payload, timeout=10)
            data = r.json()
            # 飞书机器人成功返回 code=0 (旧) 或 StatusCode=0
            ok = data.get("code") == 0 or data.get("StatusCode") == 0
            if not ok:
                log.error("飞书推送失败 target=%s: %s", used_target, data)
                return False
            log.info(
                "推送成功 target=%s priority=%s title=%s",
                used_target, plan.priority, plan.title,
            )
            return True
        except Exception as e:
            log.exception("飞书推送异常 target=%s: %s", used_target, e)
            return False

    @staticmethod
    def _build_text(plan: PushPlan) -> dict[str, Any]:
        return {
            "msg_type": "text",
            "content": {"text": f"{plan.title}\n\n{plan.body}"},
        }

    @staticmethod
    def _build_card(plan: PushPlan) -> dict[str, Any]:
        color = plan.color if plan.color in _VALID_COLORS else "blue"
        return {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": color,
                    "title": {
                        "tag": "plain_text",
                        "content": plan.title,
                    },
                },
                "elements": [
                    {
                        "tag": "markdown",
                        "content": plan.body,
                    }
                ],
            },
        }
