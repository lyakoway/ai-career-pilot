"""Зависимости роутера career_profile: ре-экспорт публичных зависимостей.

Границы (X1 R3/R6): CurrentUser/DbSession — публичный API identity; StorageDep —
публичный API resume_intelligence. Никаких импортов из models/repository чужих модулей.
"""

from app.modules.identity.api.deps import AppSettings, CurrentUser, DbSession
from app.modules.resume_intelligence.api.deps import StorageDep

__all__ = ["AppSettings", "CurrentUser", "DbSession", "StorageDep"]
