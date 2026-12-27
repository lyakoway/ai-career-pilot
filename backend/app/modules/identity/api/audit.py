"""Публичный API аудита для других модулей (ARCHITECTURE §4.2: без импорта internals).

Кросс-модульная запись audit_events — только через этот фасад
(проверяет tests/unit/test_architecture.py, карточка X1).
"""

from app.modules.identity.repository import append_audit

__all__ = ["append_audit"]
