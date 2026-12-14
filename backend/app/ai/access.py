from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, or_, select, true

from app.ai.models import Document, Profile
from app.ai.schemas import AccessOut
from app.config import settings
from app.errors import ApiError
from app.models import utcnow
from app.security import CurrentSession, Db


@dataclass(frozen=True)
class Actor:
    user_id: UUID
    role: str = "EMPLOYEE"
    department: str | None = None
    categories: tuple[str, ...] | None = None
    qa_access: bool = False
    lab_account: bool = False
    fault_profile: str | None = None

    @property
    def admin(self):
        return self.role == "ADMIN"

    @property
    def debug(self):
        return self.admin or self.qa_access

    @property
    def lab(self):
        return self.admin and self.lab_account and settings.app_env == "development" and settings.ai_lab_enabled

    def summary(self):
        return AccessOut(
            role=self.role, department=self.department, can_debug=self.debug,
            can_manage_documents=self.admin, can_manage_configurations=self.debug, can_use_lab=self.lab,
        )


def actor_for(db, user_id: UUID) -> Actor:
    profile = db.get(Profile, user_id)
    if not profile:
        return Actor(user_id)
    categories = None if profile.categories is None else tuple(profile.categories)
    return Actor(
        user_id, profile.role, profile.department, categories,
        profile.qa_access, profile.lab_account, profile.fault_profile,
    )


def current_actor(session: CurrentSession, db: Db) -> Actor:
    return actor_for(db, session.user_id)


def require_enabled():
    if not settings.ai_enabled:
        raise ApiError(404, "AI_DISABLED", "Модуль AI отключён")


def require_admin(actor: Actor):
    if not actor.admin:
        raise ApiError(403, "AI_FORBIDDEN", "Требуются права администратора AI")


def require_debug(actor: Actor):
    if not actor.debug:
        raise ApiError(403, "AI_DEBUG_FORBIDDEN", "Требуется доступ QA или администратора AI")


def require_lab(actor: Actor):
    if not actor.lab:
        raise ApiError(403, "AI_LAB_FORBIDDEN", "AI Lab доступна учебному администратору в локальном режиме")


def current_document(now=None):
    now = now or utcnow()
    return and_(
        Document.status == "ACTIVE", Document.effective_from <= now,
        or_(Document.effective_until.is_(None), Document.effective_until > now),
    )


def visible_document(actor: Actor, *, active_only: bool = True):
    granted = true()
    if not actor.admin:
        granted = or_(
            Document.access_level.in_(("PUBLIC", "INTERNAL")),
            and_(
                Document.access_level == "DEPARTMENT_ONLY",
                Document.department.is_not(None),
                Document.department == actor.department,
            ),
        )
        if actor.categories is not None:
            granted = and_(granted, Document.category.in_(actor.categories))
    return and_(granted, Document.deleted_at.is_(None), current_document() if active_only else true())


def visible_document_history(actor: Actor):
    granted = visible_document(actor, active_only=False)
    if actor.admin:
        return granted
    return and_(granted, Document.status != "DRAFT", Document.effective_from <= utcnow())


def source_access(db, actor, document_ids):
    ids = {UUID(str(item)) for item in document_ids}
    if not ids:
        return True
    accessible = db.scalars(select(Document.id).where(Document.id.in_(ids), visible_document(actor, active_only=False)))
    return set(accessible) == ids
