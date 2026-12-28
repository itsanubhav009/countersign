"""The model behind the agent, spoken to through the OpenAI chat-completions format.

llama.cpp, Ollama, vLLM, Gemini and most hosted services accept it, so changing model means
changing a URL.
"""

import asyncio
import json
import os
import random
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

Message = dict[str, Any]
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


@dataclass(frozen=True)
class Completion:
    message: Message
    input_tokens: int = 0
    output_tokens: int = 0


class Model(Protocol):
    async def complete(self, messages: list[Message], tools: list[Message]) -> Completion: ...


class ModelError(Exception):
    """The model could not be reached, or refused the request, after every retry."""


@dataclass
class ChatModel:
    base_url: str
    model: str
    api_key: str = ""
    # Fields only some servers know, such as llama.cpp's switch for turning off thinking.
    extra: dict[str, Any] = field(default_factory=dict)
    attempts: int = 4
    timeout: float = 120
    first_wait: float = 0.5
    transport: httpx.AsyncBaseTransport | None = None

    @classmethod
    def from_env(cls) -> "ChatModel":
        """Defaults to a llama.cpp server on this machine, which needs no key."""
        return cls(
            base_url=os.environ.get("COUNTERSIGN_BASE_URL", "http://127.0.0.1:8099/v1"),
            model=os.environ.get("COUNTERSIGN_MODEL", "local"),
            api_key=os.environ.get("COUNTERSIGN_API_KEY", ""),
            timeout=float(os.environ.get("COUNTERSIGN_TIMEOUT", "120")),
            extra=json.loads(
                os.environ.get(
                    "COUNTERSIGN_EXTRA", '{"chat_template_kwargs": {"enable_thinking": false}}'
                )
            ),
        )

    async def complete(self, messages: list[Message], tools: list[Message]) -> Completion:
        body = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "temperature": 0,
            "max_tokens": 1024,
            **self.extra,
        }
        data = await self._post(body)
        choice = data["choices"][0]["message"]
        message: Message = {"role": "assistant", "content": choice.get("content") or ""}
        if choice.get("tool_calls"):
            message["tool_calls"] = choice["tool_calls"]
        usage = data.get("usage") or {}
        return Completion(message, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            for attempt in range(1, self.attempts + 1):
                retry_after = 0.0
                try:
                    url = f"{self.base_url}/chat/completions"
                    response = await client.post(url, json=body, headers=headers)
                    if response.is_success:
                        data: dict[str, Any] = response.json()
                        return data
                    problem = f"HTTP {response.status_code}: {response.text[:300]}"
                    if response.status_code not in RETRY_STATUS:
                        raise ModelError(problem)
                    header = response.headers.get("retry-after", "")
                    retry_after = float(header) if header.isdigit() else 0.0
                except httpx.TransportError as error:
                    problem = f"{type(error).__name__}: {error}"
                if attempt < self.attempts:
                    # Jitter, so that many agents cut off together do not come back together.
                    wait = self.first_wait * 2 ** (attempt - 1) * random.uniform(0.5, 1.5)
                    await asyncio.sleep(max(wait, min(retry_after, 60)))
        raise ModelError(f"gave up after {self.attempts} attempts: {problem}")
