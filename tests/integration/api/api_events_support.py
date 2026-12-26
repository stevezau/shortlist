"""Checking a published SSE frame against its model."""

from __future__ import annotations

from typing import Any

from shortlist.server.schema_base import PassthroughModel


def assert_declared(model: type[PassthroughModel], data: dict[str, Any]) -> None:
    """The frame validates and carries no field its model does not declare.

    Nothing validates a frame at runtime and the models allow extra keys, so a re-dump of the validated model would
    hand an undeclared key straight back.
    """
    model.model_validate(data)
    assert set(data) <= set(model.model_fields), (
        f"{model.__name__} does not declare {set(data) - set(model.model_fields)}"
    )
