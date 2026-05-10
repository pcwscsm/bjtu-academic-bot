"""
LLM 摘要包装。

用法:
    summarizer = LLMSummarizer(config["llm"])
    summary = await summarizer.summarize(text, prompt_template="...")

为兼容 Email Bot 的 DashScope (Qwen) 用法,这里直接调 dashscope SDK。
若 config.llm.enabled 为 false,则 summarize 返回原文(透传)。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)


class LLMSummarizer:
    def __init__(self, config: dict[str, Any]) -> None:
        self.enabled = config.get("enabled", False)
        self.api_key = config.get("api_key", "")
        self.model = config.get("model", "qwen-turbo")
        self.max_tokens = config.get("max_tokens", 300)
        self._dashscope = None

    def _ensure_dashscope(self):
        if self._dashscope is None:
            try:
                import dashscope
            except ImportError as e:
                raise RuntimeError(
                    "需要安装 dashscope: pip install dashscope"
                ) from e
            dashscope.api_key = self.api_key
            self._dashscope = dashscope
        return self._dashscope

    async def summarize(self, text: str, prompt_template: str) -> str:
        if not self.enabled or not text.strip():
            return text

        prompt = prompt_template.format(content=text)

        def _call() -> str:
            ds = self._ensure_dashscope()
            from dashscope import Generation
            resp = Generation.call(
                model=self.model,
                prompt=prompt,
                max_tokens=self.max_tokens,
                result_format="text",
            )
            if resp.status_code != 200:
                log.warning("LLM 调用失败 %s: %s", resp.status_code, resp.message)
                return text
            return resp.output.text.strip()

        try:
            return await asyncio.to_thread(_call)
        except Exception as e:
            log.exception("LLM 摘要异常,降级返回原文: %s", e)
            return text
