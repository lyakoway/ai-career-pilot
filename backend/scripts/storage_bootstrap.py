"""Bootstrap MinIO: bucket + SSE-S3 + приватность (STAGE_2_PLAN §11).

Идемпотентно: повторный запуск не падает (bucket существует → только
подтверждение encryption). Никаких public policy — bucket остаётся приватным.

Использование: uv run python scripts/storage_bootstrap.py
(конфигурация из CP_STORAGE_* окружения).
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings
from app.core.storage import build_storage


async def main() -> int:
    settings = get_settings()
    storage = build_storage(settings)
    await storage.ensure_bucket()
    print(f"OK: bucket {settings.storage_bucket!r} готов (приватный, SSE-S3 default)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
