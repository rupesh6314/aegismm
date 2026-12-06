from __future__ import annotations

import asyncio
import json
import os
from typing import Awaitable, Callable, Optional

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from .models import PolicyFeedback, TickEnvelope

TICKS_STREAM = "aegis:stream:ticks"
POLICY_STREAM = "aegis:stream:policy"
POLICY_GROUP = "quant-policy-group"
POLICY_CONSUMER = "quant-core-1"


class RedisStreamBridge:
    """
    Decoupled Redis Streams transport for backpressure-resilient communication
    between Python Quant Core and Node.js Invariant Gateway.
    """

    def __init__(self, redis_url: Optional[str] = None, max_stream_len: int = 2000) -> None:
        self.redis_url = redis_url if redis_url is not None else os.getenv("REDIS_URL", "")
        self.max_stream_len = max_stream_len
        self._client: Optional[aioredis.Redis] = None
        self._consumer_task: Optional[asyncio.Task[None]] = None
        self.connected: bool = False
        self._stopped: bool = False
        self.last_stream_len: int = 0
        self.reconnect_attempts: int = 0

    async def _ensure_group(self, client: aioredis.Redis) -> None:
        try:
            await client.xgroup_create(
                POLICY_STREAM, POLICY_GROUP, id="0", mkstream=True
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def connect(
        self, on_policy: Callable[[PolicyFeedback], Awaitable[None] | None]
    ) -> None:
        if not self.redis_url:
            return
        self._stopped = False
        try:
            client: aioredis.Redis = aioredis.Redis.from_url(
                self.redis_url, decode_responses=True
            )
            await client.ping()
            await self._ensure_group(client)
            self._client = client
            self.connected = True
        except Exception:
            self.connected = False
            self._client = None
        if self._consumer_task is None or self._consumer_task.done():
            self._consumer_task = asyncio.create_task(self._consume_policy_loop(on_policy))

    async def publish_tick(self, envelope: TickEnvelope) -> int:
        if not self._client or not self.connected:
            return 0
        try:
            payload = envelope.model_dump_json()
            await self._client.xadd(
                TICKS_STREAM,
                {"seq": str(envelope.seq), "payload": payload},
                maxlen=self.max_stream_len,
                approximate=True,
            )
            self.last_stream_len = int(await self._client.xlen(TICKS_STREAM))
            return self.last_stream_len
        except Exception:
            return self.last_stream_len

    async def _consume_policy_loop(
        self, on_policy: Callable[[PolicyFeedback], Awaitable[None] | None]
    ) -> None:
        # Drain any unacknowledged pending entries ('0') before reading new entries ('>')
        cursor = "0"
        loop_iter = 0
        while not self._stopped:
            try:
                if self._client is None or not self.connected:
                    client: aioredis.Redis = aioredis.Redis.from_url(
                        self.redis_url, decode_responses=True
                    )
                    await client.ping()
                    await self._ensure_group(client)
                    self._client = client
                    self.connected = True
                    cursor = "0"

                loop_iter += 1
                if loop_iter % 5 == 1:
                    claimed = await self._client.xautoclaim(
                        POLICY_STREAM,
                        POLICY_GROUP,
                        POLICY_CONSUMER,
                        min_idle_time=1000,
                        start_id="0-0",
                        count=20,
                    )
                    claimed_msgs = claimed[1] if isinstance(claimed, (list, tuple)) and len(claimed) > 1 else []
                    for msg_id, fields in claimed_msgs:
                        raw = fields.get("payload") if isinstance(fields, dict) else None
                        if raw:
                            parsed = json.loads(raw)
                            fb_payload = parsed.get("payload", parsed)
                            fb = PolicyFeedback(**fb_payload)
                            res = on_policy(fb)
                            if asyncio.iscoroutine(res):
                                await res
                        await self._client.xack(POLICY_STREAM, POLICY_GROUP, msg_id)

                entries = await self._client.xreadgroup(
                    groupname=POLICY_GROUP,
                    consumername=POLICY_CONSUMER,
                    streams={POLICY_STREAM: cursor},
                    count=20,
                    block=500 if cursor == ">" else None,
                )
                if not entries:
                    cursor = ">"
                    continue

                processed_any = False
                for _stream_name, messages in entries:
                    for msg_id, fields in messages:
                        processed_any = True
                        raw = fields.get("payload")
                        if raw:
                            parsed = json.loads(raw)
                            fb_payload = parsed.get("payload", parsed)
                            fb = PolicyFeedback(**fb_payload)
                            res = on_policy(fb)
                            if asyncio.iscoroutine(res):
                                await res
                        await self._client.xack(POLICY_STREAM, POLICY_GROUP, msg_id)

                if cursor == "0" and not processed_any:
                    cursor = ">"
            except asyncio.CancelledError:
                break
            except Exception:
                self.connected = False
                self.reconnect_attempts += 1
                await asyncio.sleep(0.5)

    async def close(self) -> None:
        self._stopped = True
        self.connected = False
        if self._consumer_task:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                pass
        if self._client:
            await self._client.aclose()
            self._client = None
