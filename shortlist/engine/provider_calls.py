"""Optional per-request controls supplied by a caller that owns paid-work authority."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ProviderCall:
    """Describe one outgoing request without its prompt, credentials or response."""

    kind: Literal["completion", "native_search", "external_search", "image"]
    provider: str
    destination: str
    model: str | None = None
    output_tokens: int | None = None
    native_tool_uses: int | None = None


#: Retries the provider SDKs make on their own, so two attempts in all. They re-send a timed-out request, and each
#: extra attempt is another full wait and maybe another bill (#198: one stalled call cost six requests and 360s).
PROVIDER_MAX_RETRIES = 1


ProviderCallGuard = Callable[[ProviderCall], AbstractContextManager[None]]


class ProviderCallRefused(RuntimeError):
    """The caller's guard did not admit the requested provider operation."""


@dataclass(frozen=True)
class ProviderCallControls:
    """Put each request through the caller's guard, which owns durable admission."""

    guard: ProviderCallGuard


def provider_call(controls: ProviderCallControls | None, call: ProviderCall) -> AbstractContextManager[None]:
    """Enter the caller's request guard, leaving ordinary engine callers unchanged.

    Raises:
        ProviderCallRefused: The guard did not admit the call, whatever it raised. A provider adapter that
            catches every error of its SDK must let this one through.
    """
    return nullcontext() if controls is None else _guarded(controls.guard, call)


@contextmanager
def _guarded(guard: ProviderCallGuard, call: ProviderCall) -> Iterator[None]:
    admitted = False
    try:
        # The request runs inside the guard, so a failure of the request reaches the guard's own accounting.
        with guard(call):
            admitted = True
            yield
    except Exception as exc:
        if admitted or isinstance(exc, ProviderCallRefused):
            raise
        raise ProviderCallRefused(str(exc)) from exc
