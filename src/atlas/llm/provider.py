"""OpenAI-compatible adapter implementing Atlas's provider-independent LLM API."""

from collections.abc import AsyncGenerator, Sequence
from time import perf_counter
from typing import cast

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel

from atlas.llm.contracts import ChatMessage, LLMProviderError, LLMReply
from atlas.observability import current_observability, trace_span


class OpenAICompatible:
    """One adapter for OpenAI and services with an OpenAI-compatible API."""

    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        *,
        include_stream_usage: bool = True,
    ) -> None:
        self.client = client
        self.model = model
        self.include_stream_usage = include_stream_usage

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float,
    ) -> LLMReply:
        started = perf_counter()
        observability = current_observability()
        with trace_span(
            "atlas.llm.call",
            **{
                "atlas.llm.provider": "openai-compatible",
                "gen_ai.request.model": self.model,
                "atlas.llm.operation": "structured_completion",
            },
        ) as llm_span:
            try:
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=cast(list[ChatCompletionMessageParam], list(messages)),
                    max_tokens=max_tokens,
                    temperature=temperature,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": schema.__name__.lower(),
                            "strict": True,
                            "schema": schema.model_json_schema(),
                        },
                    },
                )
                elapsed_ms = int((perf_counter() - started) * 1000)
                if not response.choices:
                    raise LLMProviderError(
                        "The model provider returned no completion choices"
                    )
                if response.usage is None:
                    raise LLMProviderError("The model provider omitted token usage")

                choice = response.choices[0]
                reply = LLMReply(
                    text=choice.message.content or "",
                    model=response.model,
                    input_tokens=response.usage.prompt_tokens,
                    output_tokens=response.usage.completion_tokens,
                    finish_reason=choice.finish_reason or "unknown",
                    latency_ms=elapsed_ms,
                    refusal=choice.message.refusal,
                )
                if observability is not None:
                    observability.record_llm(
                        provider="openai-compatible",
                        model=self.model,
                        outcome="success",
                        duration_seconds=elapsed_ms / 1000,
                        input_tokens=reply.input_tokens,
                        output_tokens=reply.output_tokens,
                        span=llm_span,
                    )
                return reply
            except Exception:
                if observability is not None:
                    observability.record_llm(
                        provider="openai-compatible",
                        model=self.model,
                        outcome="failure",
                        duration_seconds=perf_counter() - started,
                        input_tokens=None,
                        output_tokens=None,
                        span=llm_span,
                    )
                raise

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
    ) -> AsyncGenerator[str, None]:
        started = perf_counter()
        observability = current_observability()
        outcome = "failure"
        with trace_span(
            "atlas.llm.call",
            **{
                "atlas.llm.provider": "openai-compatible",
                "gen_ai.request.model": self.model,
                "atlas.llm.operation": "streaming_completion",
            },
        ) as llm_span:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=cast(list[ChatCompletionMessageParam], list(messages)),
                max_tokens=max_tokens,
                temperature=temperature,
                stream=True,
                **(
                    {"stream_options": {"include_usage": True}}
                    if self.include_stream_usage
                    else {}
                ),
            )
            input_tokens: int | None = None
            output_tokens: int | None = None
            try:
                async for chunk in response:
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        input_value = getattr(usage, "prompt_tokens", None)
                        output_value = getattr(usage, "completion_tokens", None)
                        input_tokens = input_value if type(input_value) is int else None
                        output_tokens = output_value if type(output_value) is int else None
                    if not chunk.choices:
                        continue
                    content = chunk.choices[0].delta.content
                    if content:
                        yield content
                outcome = "success"
            finally:
                try:
                    await response.close()
                finally:
                    if observability is not None:
                        observability.record_llm(
                            provider="openai-compatible",
                            model=self.model,
                            outcome=outcome,
                            duration_seconds=perf_counter() - started,
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            span=llm_span,
                        )

    async def aclose(self) -> None:
        await self.client.close()
