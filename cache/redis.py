# Copyright 2025 Aman
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

from redis.asyncio import Redis
from config import REDIS_URL

redis_client = Redis.from_url(
    REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5
)


async def limited(key: str, limit: int, window: int) -> bool:
    if limit <= 0:
        return False
    async with redis_client.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window, nx=True)
        count, _ = await pipe.execute()
    return count > limit
