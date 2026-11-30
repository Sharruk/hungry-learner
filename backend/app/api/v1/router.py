"""
API v1 router — aggregates all v1 endpoint routers.

To add a new resource:
    1. Create app/api/v1/endpoints/<resource>.py
    2. Import its router here and add an include_router() call.
"""

from fastapi import APIRouter

from app.api.v1.endpoints.analytics import router as analytics_router
from app.api.v1.endpoints.classes import router as classes_router
from app.api.v1.endpoints.community import router as community_router
from app.api.v1.endpoints.conversations import router as conversations_router
from app.api.v1.endpoints.admin_activity import router as admin_activity_router
from app.api.v1.endpoints.admin_conversations import router as admin_conversations_router
from app.api.v1.endpoints.admin_outbox import router as admin_outbox_router
from app.api.v1.endpoints.admin_roles import router as admin_roles_router
from app.api.v1.endpoints.admin_team_chat import router as admin_team_chat_router
from app.api.v1.endpoints.admin_users import router as admin_users_router
from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.leaderboard import router as leaderboard_router
from app.api.v1.endpoints.material_categories import router as material_categories_router
from app.api.v1.endpoints.news import router as news_router
from app.api.v1.endpoints.notices import router as notices_router
from app.api.v1.endpoints.papers import router as papers_router
from app.api.v1.endpoints.study_materials import router as study_materials_router
from app.api.v1.endpoints.subjects import router as subjects_router
from app.api.v1.endpoints.submissions import router as submissions_router
from app.api.v1.endpoints.user_profile import router as user_profile_router
from app.modules.whatsapp.api.webhook import router as whatsapp_router

router = APIRouter()

# ------------------------------------------------------------------ #
# Register endpoint routers
# ------------------------------------------------------------------ #
router.include_router(health_router)
router.include_router(classes_router)
router.include_router(subjects_router)
router.include_router(papers_router)
router.include_router(study_materials_router)
router.include_router(material_categories_router)
router.include_router(notices_router)
router.include_router(news_router)
router.include_router(submissions_router)
router.include_router(leaderboard_router)
router.include_router(community_router)
router.include_router(analytics_router)
router.include_router(user_profile_router)
router.include_router(conversations_router)
router.include_router(admin_activity_router)
router.include_router(admin_conversations_router)
router.include_router(admin_team_chat_router)
router.include_router(admin_roles_router)
router.include_router(admin_users_router)
router.include_router(admin_outbox_router)
router.include_router(whatsapp_router)
