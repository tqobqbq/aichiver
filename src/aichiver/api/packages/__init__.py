from fastapi import APIRouter, Depends

from aichiver.api.authoring.candidates import router as candidates_router
from aichiver.api.authoring.previews import router as previews_router
from aichiver.api.authoring.conversations import router as conversations_router
from aichiver.api.packages.dependencies import disable_http_caching
from aichiver.api.authoring.jobs import router as jobs_router
from aichiver.api.authoring.notes import router as notes_router
from aichiver.api.packages.routes import router as packages_router
from aichiver.api.authoring.policy import router as policy_router
from aichiver.api.authoring.llm_config import router as llm_config_router

router = APIRouter(
    prefix="/api/site-ai",
    tags=["site-ai"],
    dependencies=[Depends(disable_http_caching)],
)
router.include_router(packages_router)
router.include_router(jobs_router)
router.include_router(conversations_router)
router.include_router(candidates_router)
router.include_router(previews_router)
router.include_router(policy_router)
router.include_router(notes_router)
router.include_router(llm_config_router)


__all__ = ["router"]
