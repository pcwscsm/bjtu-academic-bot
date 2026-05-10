"""
NetworkRequestQueue - Python asyncio 版本。

移植自 Kotlin `NetworkRequestQueue.kt`。保留两个核心特性:
1. 双优先级队列:低优先级(并发受限)+ 高优先级(无限并发)
2. 同名请求去重:同一个 name 在排队/执行时,后到的请求复用前者的 future

教务接口很多,作业要遍历每门课,如果不限并发,登录会话可能被风控。
所以默认大批量抓取走低优先级队列(MAX_CONCURRENT_LOW=2)。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")


class NetworkRequestQueue:
    """
    用法:
        q = NetworkRequestQueue(max_concurrent_low=2)
        await q.start()
        result = await q.enqueue_low("get_homework_课程A", lambda: fetch(...))
        await q.shutdown()
    """

    def __init__(self, max_concurrent_low: int = 2) -> None:
        self._sem_low = asyncio.Semaphore(max_concurrent_low)
        # 高优先级:不用信号量,fire-and-await
        self._active: dict[str, asyncio.Future[Any]] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def enqueue_low(
        self, name: str, op: Callable[[], Awaitable[T]]
    ) -> T:
        """低优先级:受 max_concurrent_low 限制。"""
        return await self._enqueue(name, op, low_priority=True)

    async def enqueue_high(
        self, name: str, op: Callable[[], Awaitable[T]]
    ) -> T:
        """高优先级:不受并发限制。"""
        return await self._enqueue(name, op, low_priority=False)

    async def _enqueue(
        self,
        name: str,
        op: Callable[[], Awaitable[T]],
        low_priority: bool,
    ) -> T:
        if self._closed:
            raise RuntimeError("NetworkRequestQueue is closed")

        # 同名去重:复用已有 future
        async with self._lock:
            existing = self._active.get(name)
            if existing is not None:
                log.debug("复用已有请求: %s", name)
                fut = existing
                # 释放锁后再 await
            else:
                fut = asyncio.get_running_loop().create_future()
                self._active[name] = fut
                # 启动一个 task 跑实际请求
                asyncio.create_task(
                    self._run(name, op, fut, low_priority),
                    name=f"req-{name}",
                )

        return await fut

    async def _run(
        self,
        name: str,
        op: Callable[[], Awaitable[T]],
        fut: asyncio.Future[Any],
        low_priority: bool,
    ) -> None:
        try:
            if low_priority:
                async with self._sem_low:
                    log.debug("处理任务: %s", name)
                    result = await op()
            else:
                log.debug("处理任务(高优先级): %s", name)
                result = await op()
            if not fut.done():
                fut.set_result(result)
        except Exception as e:
            log.exception("Error processing request: %s", name)
            if not fut.done():
                fut.set_exception(e)
        finally:
            async with self._lock:
                self._active.pop(name, None)
            log.debug("完成任务: %s", name)

    def is_active(self, name: str) -> bool:
        return name in self._active

    async def shutdown(self) -> None:
        self._closed = True
        # 取消所有未完成的
        async with self._lock:
            for name, fut in list(self._active.items()):
                if not fut.done():
                    fut.cancel()
            self._active.clear()
