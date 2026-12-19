"""LLM layer: NVIDIA NIM client, tool registry, conversation history."""
from theo.llm.client import NIMClient, NIMError, NIMResponse, ToolCall
from theo.llm.history import ConversationHistory
from theo.llm.tools import ToolContext, ToolRegistry, build_default_registry

__all__ = [
    "NIMClient",
    "NIMError",
    "NIMResponse",
    "ToolCall",
    "ConversationHistory",
    "ToolContext",
    "ToolRegistry",
    "build_default_registry",
]
