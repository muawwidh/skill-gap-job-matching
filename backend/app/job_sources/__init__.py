"""Job sources: evaluation, manual and live adapters."""
EVALUATION_SOURCE = "evaluation"
MANUAL_SOURCE = "manual"
NON_LIVE_SOURCES = frozenset({EVALUATION_SOURCE, MANUAL_SOURCE})


def candidate_excluded_sources(config=None) -> frozenset[str]:
    """Sources hidden from the candidate Jobs page."""
    from app.core.config import settings

    config = config or settings
    return frozenset() if config.CANDIDATE_VIEW_INCLUDES_EVALUATION_JOBS else frozenset({EVALUATION_SOURCE})
