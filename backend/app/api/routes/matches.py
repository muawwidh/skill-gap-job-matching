"""Candidate job matching, computed on read."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import candidate_only
from app.db.models import User
from app.db.session import get_db
from app.schemas.documents import JobCoverageRead, JobPoolRead, MatchPreferences, RecommendationList, SkillGapsRead
from app.services.matching_service import DEFAULT_PAGE_SIZE, PAGE_SIZES, MatchingService

router = APIRouter(dependencies=[Depends(candidate_only)])


def _page_size(page_size: int = Query(DEFAULT_PAGE_SIZE, description="10, 25 or 50")) -> int:
    if page_size not in PAGE_SIZES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"page_size must be one of {', '.join(map(str, PAGE_SIZES))}.")
    return page_size


@router.get("/recommendations", response_model=RecommendationList)
def list_recommendations(
    page: int = Query(1, ge=1),
    page_size: int = Depends(_page_size),
    current_user: User = Depends(candidate_only),
    db: Session = Depends(get_db),
) -> RecommendationList:
    return MatchingService(db).list_my_recommendations(current_user, page, page_size)


@router.post("/recommendations/refresh", response_model=RecommendationList)
def refresh_recommendations(
    page: int = Query(1, ge=1),
    page_size: int = Depends(_page_size),
    current_user: User = Depends(candidate_only),
    db: Session = Depends(get_db),
) -> RecommendationList:
    return MatchingService(db).refresh_my_recommendations(current_user, page, page_size)


@router.get("/skill-gaps", response_model=SkillGapsRead)
def skill_gaps(current_user: User = Depends(candidate_only), db: Session = Depends(get_db)) -> SkillGapsRead:
    """Most frequent missing required skills in the current top results."""
    return MatchingService(db).my_skill_gaps(current_user)


@router.get("/job-pool", response_model=JobPoolRead)
def job_pool(db: Session = Depends(get_db)) -> JobPoolRead:
    """Number of active live jobs and the date of the last successful import."""
    return MatchingService(db).job_pool()


@router.put("/preferences", response_model=MatchPreferences)
def update_match_preferences(
    payload: MatchPreferences,
    current_user: User = Depends(candidate_only),
    db: Session = Depends(get_db),
) -> MatchPreferences:
    """Remember the related-experience filter switch."""
    return MatchingService(db).set_hide_below_experience(current_user, payload.hide_below_experience)


@router.get("/jobs/{job_id}", response_model=JobCoverageRead)
def job_coverage(
    job_id: UUID,
    current_user: User = Depends(candidate_only),
    db: Session = Depends(get_db),
) -> JobCoverageRead:
    """Skill coverage of one active job for the signed-in candidate."""
    return MatchingService(db).match_my_job(current_user, job_id)
