from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.clock import Clock, to_utc_naive
from app.core.models import AuditLog


def record_audit(
    db: Session,
    clock: Clock,
    *,
    actor_user_id: int | None,
    action: str,
    target_type: str,
    target_id: str | int,
    detail: str = "",
    ip_address: str | None = None,
) -> None:
    """Catat aktivitas sensitif tanpa token, sandi, atau vektor embedding."""
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action[:80],
            target_type=target_type[:60],
            target_id=str(target_id)[:64],
            detail=detail[:2000],
            ip_address=ip_address[:64] if ip_address else None,
            created_at_utc=to_utc_naive(clock.now_utc()),
        )
    )
