"""The global `recency` is a signed dial, -1 (lean older) .. 1 (lean newer) (#174)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.server.services.settings.validation import validate_values


class TestGlobalRecency:
    @pytest.mark.parametrize("value", [-1, -0.5, 0, 0.5, 1])
    def test_the_whole_range_is_accepted(self, value: float) -> None:
        validate_values({"recommendations.recency": value})

    @pytest.mark.parametrize("value", [-1.01, -2, 1.01])
    def test_outside_the_range_is_rejected(self, value: float) -> None:
        with pytest.raises(HTTPException) as err:
            validate_values({"recommendations.recency": value})
        assert err.value.status_code == 422
