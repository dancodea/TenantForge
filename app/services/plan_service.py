from app.repositories.plan_repository import PlanRepository
from app.schemas.plan import PlanListResponse, PlanResponse


class PlanService:
    """Business logic for reading subscription plans."""

    def __init__(self, repo: PlanRepository) -> None:
        self._repo = repo

    async def list_plans(self) -> PlanListResponse:
        """Return all available plans."""
        plans = await self._repo.list_all()
        return PlanListResponse(data=[PlanResponse.model_validate(plan) for plan in plans])
