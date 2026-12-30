"""The owner's ChatGPT plan, over the Responses API with a signed-in access token instead of an API key.

Not a ``curator.provider`` value: only `server/services/plans/plan.plan_curator` builds it. The plan's route
takes a streamed, unstored Responses request with tools inside a namespace, and little else
(https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from types import SimpleNamespace

import httpx
from loguru import logger

from shortlist.engine.curator.base import AgentTurn, Conversation, PlanError, PlanStopped, ToolSpec
from shortlist.engine.curator.openai import BASE_URL, OpenAICurator, agent_turn, input_items

_TIMEOUT_S = 180.0
_NAMESPACE = "shortlist"
_NAMESPACE_ABOUT = "Shortlist's own tools."

USAGE_URL = "https://chatgpt.com/settings/usage"
NO_ANSWER = "ChatGPT didn't respond. Try again in a moment."
CUT_OFF = "ChatGPT's reply was cut off before it finished. Try again."
SIGN_IN_AGAIN = "ChatGPT didn't accept the sign-in. Sign in again under Settings, Connections."
REFUSED = "ChatGPT refused the request. Your plan or your server's region may not allow it."
NO_MODELS = "Your ChatGPT plan offers no model Shortlist can use."

_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded": f"You've reached a ChatGPT plan usage limit. See {USAGE_URL}.",
    "subscription_sharing_user_not_eligible": "ChatGPT doesn't let this account use its plan here.",
    "subscription_sharing_usage_unavailable": "ChatGPT couldn't check your plan's usage. Try again later.",
    "subscription_sharing_unsupported_capability": (
        "Your ChatGPT plan doesn't support that request. Pick another model under Settings, Connections."
    ),
}


_LASTING = ("subscription_sharing_usage_limit_exceeded", "subscription_sharing_user_not_eligible")


def plan_error(status: int | None, code: str | None) -> PlanError:
    """The message for one failed call. Never carries anything ChatGPT sent."""
    if code in _MESSAGES:
        return (PlanStopped if code in _LASTING else PlanError)(_MESSAGES[code])
    if status == 401:
        return PlanStopped(SIGN_IN_AGAIN)
    if status == 403:
        return PlanError(REFUSED)
    return PlanError(NO_ANSWER)


def plan_models(token: Callable[[bool], str], http: httpx.Client | None = None) -> list[dict]:
    """The account's models as ``{slug, display_name}``, in ChatGPT's order.

    Read with httpx: the reply holds ``models``, where the SDK expects ``data``.

    Raises:
        PlanError: ChatGPT did not give a list.
    """
    client = http or httpx.Client(timeout=30, follow_redirects=False)
    try:
        response = _get_models(client, token(False))
        if response.status_code == 401:
            response = _get_models(client, token(True))
        if response.status_code != 200:
            logger.warning("chatgpt: the model list was refused ({})", response.status_code)
            raise plan_error(response.status_code, None)
        return [
            {"slug": str(m["slug"]), "display_name": str(m.get("display_name") or m["slug"])}
            for m in response.json()["models"]
            if m.get("visibility") == "list"
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.warning("chatgpt: the model list could not be read ({})", type(e).__name__)
        raise PlanError(NO_ANSWER) from None
    finally:
        if http is None:
            client.close()


def _get_models(client: httpx.Client, access_token: str) -> httpx.Response:
    return client.get(f"{BASE_URL}/models", headers={"Authorization": f"Bearer {access_token}"})


class ChatGPTCurator(OpenAICurator):
    name = "chatgpt"
    supports_native_web_search = False
    #: Why this client asks no more (`PlanStopped`), "" while it does.
    stopped = ""

    def __init__(
        self,
        token: Callable[[bool], str],
        model: str,
        client=None,
        http: httpx.Client | None = None,
    ):
        """``token(force)`` returns an access token, refreshed first when ``force``. A blank ``model`` means
        the first one the account lists. ``client`` and ``http`` replace the network in tests."""
        # The address is pinned so that no environment variable can send the token anywhere else.
        super().__init__(
            api_key="set-per-request",
            model=model,
            timeout=_TIMEOUT_S,
            base_url=BASE_URL,
            max_retries=0,
            follow_redirects=False,
        )
        if client is not None:
            self._client = client
        self._token = token
        self._http = http

    def list_models(self) -> list[str]:
        return [m["slug"] for m in plan_models(self._token, self._http)]

    def ping(self) -> str:
        return self.complete("You are a connection test.", "Reply with the single word: ready")

    def recommend_web(self, *_args, **_kwargs) -> list[dict]:
        raise PlanError("Your ChatGPT plan can't be used for AI web search.")

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """As `OpenAICurator.complete`. ``max_tokens`` is not sent: the plan's route refuses a cap."""
        return agent_turn(self._respond(system, [{"role": "user", "content": user}])).text

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """As `OpenAICurator.converse`, without the reply cap."""
        extra: dict = {"include": ["reasoning.encrypted_content"]}
        if tools:
            extra["tools"] = [
                {
                    "type": "namespace",
                    "name": _NAMESPACE,
                    "description": _NAMESPACE_ABOUT,
                    "tools": [
                        {
                            "type": "function",
                            "name": t.name,
                            "description": t.description,
                            "parameters": t.schema,
                            "strict": False,
                        }
                        for t in tools
                    ],
                }
            ]
        return agent_turn(self._respond(system, input_items(conversation), **extra))

    def _respond(self, instructions: str, items: list, **extra) -> SimpleNamespace:
        """`_request`, unless the plan already stopped this client.

        Raises:
            PlanError: anything that stopped a whole reply arriving.
        """
        if self.stopped:
            raise PlanStopped(self.stopped)
        try:
            return self._request(instructions, items, **extra)
        except PlanStopped as error:
            self.stopped = str(error)
            raise

    def _request(self, instructions: str, items: list, **extra) -> SimpleNamespace:
        """One streamed request, gathered into the shape `agent_turn` reads.

        Raises:
            PlanError: anything that stopped a whole reply arriving.
        """
        self._record_tokens()
        if not self._model:
            models = self.list_models()
            if not models:
                raise PlanError(NO_MODELS)
            self._model = models[0]
        request = {
            "model": self._model,
            "instructions": instructions,
            "input": items,
            "store": False,
            "stream": True,
            **extra,
        }
        output: list = []
        final = None
        stream = self._open(request)
        try:
            for event in stream:
                if event.type == "response.output_item.done":
                    output.append(event.item)
                elif event.type in ("response.completed", "response.incomplete"):
                    final = event.response
                    break
                elif event.type == "response.failed":
                    self._count(event.response)
                    raise self._failed(getattr(event.response.error, "code", None))
                elif event.type == "error":
                    raise self._failed(getattr(event, "code", None))
        except PlanError:
            raise
        except Exception as e:
            # An error the SDK raises from the stream carries ChatGPT's code; its message is not used.
            raise self._failed(_code_of(e), type(e).__name__) from None
        finally:
            if close := getattr(stream, "close", None):
                close()
        if final is None:
            logger.warning("chatgpt: the reply stream ended early")
            raise PlanError(CUT_OFF)
        self._count(final)
        return SimpleNamespace(output=output, status=final.status, incomplete_details=final.incomplete_details)

    def _open(self, request: dict):
        """The event stream. A 401 refreshes the token and sends the request once more."""
        import openai

        for forced in (False, True):
            client = self._client.with_options(api_key=self._token(forced))
            try:
                return client.responses.create(**request)
            except openai.APIStatusError as e:
                if e.status_code != 401 or forced:
                    raise self._failed(_code_of(e), type(e).__name__, e.status_code) from None
            except (openai.OpenAIError, httpx.HTTPError) as e:
                raise self._failed(None, type(e).__name__) from None
        raise PlanError(SIGN_IN_AGAIN)

    @staticmethod
    def _failed(code: str | None, kind: str = "", status: int | None = None) -> PlanError:
        # Only a code we know is logged: any other string is ChatGPT's and could quote the request.
        logger.warning(
            "chatgpt: the request failed ({} {} {})",
            kind or "stream",
            status or "",
            code if code in _MESSAGES else "",
        )
        return plan_error(status, code)

    def _count(self, response) -> None:
        usage = getattr(response, "usage", None)
        self._record_tokens(getattr(usage, "total_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)


def _code_of(error: Exception) -> str | None:
    body = getattr(error, "body", None)
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, str) else None
