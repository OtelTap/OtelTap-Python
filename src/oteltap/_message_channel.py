from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Generic, TypeVar
from weakref import WeakSet

from google.protobuf.message import Message
from opentelemetry.proto.common.v1.common_pb2 import InstrumentationScope
from opentelemetry.proto.resource.v1.resource_pb2 import Resource

G = TypeVar("G", bound=Message)
T = TypeVar("T", bound=Message)
Predicate = Callable[[T, Resource | None, InstrumentationScope | None], bool]


class _MessageChannel(Generic[G, T]):
    def __init__(self) -> None:
        self.closed = False
        self._awaiters: dict[asyncio.Future[T | None], Predicate[T]] = {}
        self._subscribers: WeakSet[asyncio.Queue[G | None]] = WeakSet()

    def wait_for(self, predicate: Predicate[T], timeout: float | None) -> asyncio.Future[T | None]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T | None] = loop.create_future()
        if self.closed:
            future.set_result(None)
            return future

        self._awaiters[future] = predicate

        def expire() -> None:
            if not future.done():
                future.set_exception(asyncio.TimeoutError())

        timer = loop.call_later(timeout, expire) if timeout is not None else None

        def remove_awaiter(_: asyncio.Future[T | None]) -> None:
            self._awaiters.pop(future, None)
            if timer is not None:
                timer.cancel()

        future.add_done_callback(remove_awaiter)
        return future

    def write(self, group: G, items: Iterable[tuple[T, Resource | None, InstrumentationScope | None]]) -> None:
        for subscriber in self._subscribers:
            copy = type(group)()
            copy.CopyFrom(group)
            subscriber.put_nowait(copy)

        for item, resource, scope in items:
            if not self._awaiters:
                break
            for future, predicate in tuple(self._awaiters.items()):
                if future.done():
                    continue
                try:
                    matches = predicate(item, resource, scope)
                except Exception as error:
                    if not future.done():
                        future.set_exception(error)
                    self._awaiters.pop(future, None)
                    continue
                if matches and not future.done():
                    copy_item = type(item)()
                    copy_item.CopyFrom(item)
                    future.set_result(copy_item)
                    self._awaiters.pop(future, None)
                    break

    def stream(self) -> AsyncIterator[G]:
        queue: asyncio.Queue[G | None] = asyncio.Queue()
        if self.closed:
            queue.put_nowait(None)
        else:
            self._subscribers.add(queue)
        return self._read(queue)

    async def _read(self, queue: asyncio.Queue[G | None]) -> AsyncIterator[G]:
        try:
            while (group := await queue.get()) is not None:
                yield group
        finally:
            self._subscribers.discard(queue)

    def close(self) -> None:
        self.closed = True
        for subscriber in self._subscribers:
            subscriber.put_nowait(None)
        self._subscribers.clear()
        for future in self._awaiters:
            if not future.done():
                future.set_result(None)
        self._awaiters.clear()
