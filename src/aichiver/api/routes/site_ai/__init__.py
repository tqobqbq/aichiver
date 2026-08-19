from fastapi import APIRouter, Depends

from aichiver.api.routes.site_ai.candidates import router as candidates_router
from aichiver.api.routes.site_ai.deletion import router as deletion_router
from aichiver.api.routes.site_ai.dependencies import disable_http_caching
from aichiver.api.routes.site_ai.jobs import router as jobs_router
from aichiver.api.routes.site_ai.packages import router as packages_router


router = APIRouter(
    prefix="/api/site-ai",
    tags=["site-ai"],
    dependencies=[Depends(disable_http_caching)],
)
router.include_router(packages_router)
router.include_router(jobs_router)
router.include_router(candidates_router)
router.include_router(deletion_router)


__all__ = ["router"]
