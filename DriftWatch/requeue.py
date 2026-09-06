"""Requeue every failed job in the default RQ queue."""

from __future__ import annotations

import os

import redis
from dotenv import load_dotenv
from rq import Queue
from rq.registry import FailedJobRegistry

load_dotenv()


def main() -> None:
    redis_url = os.getenv("REDIS_URL", "").strip()
    if not redis_url:
        raise RuntimeError("REDIS_URL is required")
    connection = redis.Redis.from_url(redis_url, socket_connect_timeout=5, socket_timeout=5)
    connection.ping()
    queue = Queue("default", connection=connection)
    registry = FailedJobRegistry(queue=queue)
    job_ids = registry.get_job_ids()
    print(f"Found {len(job_ids)} failed jobs")
    for job_id in job_ids:
        registry.requeue(job_id)
        print(f"Requeued {job_id}")


if __name__ == "__main__":
    main()

