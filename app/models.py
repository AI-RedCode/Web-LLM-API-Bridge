from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl


class ProviderStatus(str, Enum):
    disconnected = "disconnected"
    connected = "connected"
    error = "error"
    busy = "busy"


class ProviderConfig(BaseModel):
    name: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    display_name: str
    url: HttpUrl
    enabled: bool = True
    input_selector: str
    send_button_selector: str | None = None
    response_selector: str
    response_text_selector: str | None = None
    user_data_dir: str | None = None


class ProviderRuntime(BaseModel):
    name: str
    display_name: str
    url: str
    enabled: bool
    status: ProviderStatus
    error: str | None = None


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = ""


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[ChatMessage]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None


class ProviderCreateRequest(BaseModel):
    name: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    display_name: str
    url: HttpUrl
    input_selector: str
    send_button_selector: str | None = None
    response_selector: str
    response_text_selector: str | None = None
