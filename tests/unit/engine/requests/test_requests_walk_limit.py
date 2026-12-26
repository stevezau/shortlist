"""The walk limit has to be longer than the head of cached titles the gate's own caching creates.

Two things pile up in front of the frontier at the spend rate: deferred rejects (60 days) and near misses on
the normal weekly re-check (7 days). A walk that only clears the first starves a row behind its own cache.
"""

from __future__ import annotations

from shortlist.engine.clients.mdblist import RATING_CACHE_TTL_S
from shortlist.engine.requests.missing import _REJECT_RECHECK_TTL_S, _lookup_budget, _walk_limit


def test_it_leaves_room_for_a_whole_run_of_new_ground():
    """Clearing the head by one title would let a run reach exactly one new title a night."""
    day = 24 * 3600
    budget = 100
    head = budget * ((_REJECT_RECHECK_TTL_S + RATING_CACHE_TTL_S) // day)
    assert _walk_limit(budget) - head >= budget


def test_it_grows_with_the_owners_request_cap():
    """A flat walk limit would bind as soon as the cap went up."""
    assert _walk_limit(_lookup_budget(100)) > _walk_limit(_lookup_budget(3))
