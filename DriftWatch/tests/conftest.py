"""Safe test defaults that never contact external services."""

import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql://unused:unused@127.0.0.1:9/unused",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:9/0")
os.environ.setdefault("SERPAPI_KEY", "test-only")

