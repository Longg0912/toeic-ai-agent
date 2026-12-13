"""Modular, provider-independent tools package for the TOEIC Tutor Agent.

Refactored from a monolithic module into focused submodules:
- registry.py:      ToolRegistry, ToolDefinition, schema validation, exceptions
- student_tools.py: profile, weak skills, learning progress, target score
- quiz_tools.py:    question search (anti-leakage), recommendations
- rag_tools.py:     Global Hybrid RAG & owner-isolated Personal RAG
- action_tools.py:  Vocabulary SRS card creation & adaptive study plan optimization

All public symbols and `_get_retrieval_service` are re-exported here to maintain
100% backward compatibility with existing imports and test monkeypatches.
"""

from __future__ import annotations

from backend.app.services.tutor_tools.action_tools import (
    _adapt_active_study_plan,
    _add_vocab_card,
    register_action_tools,
)
from backend.app.services.tutor_tools.quiz_tools import (
    _recommend_questions,
    _search_question,
    register_quiz_tools,
)
from backend.app.services.tutor_tools.rag_tools import (
    _get_retrieval_service,
    _retrieve_global_knowledge,
    _retrieve_personal_documents,
    register_rag_tools,
)
from backend.app.services.tutor_tools.registry import (
    ToolDefinition,
    ToolError,
    ToolExecutionError,
    ToolHandler,
    ToolInputError,
    ToolRegistry,
    UnknownToolError,
)
from backend.app.services.tutor_tools.student_tools import (
    _get_learning_progress,
    _get_student_profile,
    _get_weak_skills,
    _update_target_score,
    register_student_tools,
)


def build_default_registry() -> ToolRegistry:
    """Create and populate the default 10-tool Tutor ToolRegistry (7 Read + 3 Action)."""
    registry = ToolRegistry()
    register_student_tools(registry)
    register_quiz_tools(registry)
    register_rag_tools(registry)
    register_action_tools(registry)
    return registry


TUTOR_TOOL_REGISTRY = build_default_registry()

__all__ = [
    "TUTOR_TOOL_REGISTRY",
    "ToolDefinition",
    "ToolError",
    "ToolExecutionError",
    "ToolHandler",
    "ToolInputError",
    "ToolRegistry",
    "UnknownToolError",
    "build_default_registry",
    "_get_retrieval_service",
    "_get_student_profile",
    "_get_weak_skills",
    "_get_learning_progress",
    "_search_question",
    "_recommend_questions",
    "_retrieve_global_knowledge",
    "_retrieve_personal_documents",
    "_add_vocab_card",
    "_update_target_score",
    "_adapt_active_study_plan",
]
