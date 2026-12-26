"""The assistant tests' request-candidate builder."""

from shortlist.server.db.models import RequestCandidate


def candidate(candidate_id: int = 1) -> RequestCandidate:
    return RequestCandidate(
        id=candidate_id,
        tmdb_id=100 + candidate_id,
        media_type="movie",
        title=f"Title {candidate_id}",
        rating=8.0,
        vote_count=1000,
        demand=2,
        status="pending",
        tags=["shortlist"],
        wanters=["sarah"],
        why=[],
    )
