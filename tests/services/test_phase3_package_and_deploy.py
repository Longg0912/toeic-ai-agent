"""Tests for Phase 3 upgrades:
- Modular backend/app/services/tutor_tools/ package structure & 100% backward compatibility
- Dockerization files (Dockerfile.backend, Dockerfile.frontend, docker-compose.yml, .dockerignore)
- Engineering tooling (pyproject.toml, .github/workflows/ci.yml)
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from backend.app.services import tutor_tools
from backend.app.services.gemini_tutor import build_gemini_tool
from backend.app.services.tutor_tools import (
    TUTOR_TOOL_REGISTRY,
    ToolDefinition,
    ToolError,
    ToolExecutionError,
    ToolInputError,
    ToolRegistry,
    UnknownToolError,
    action_tools,
    quiz_tools,
    rag_tools,
    registry,
    student_tools,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_tutor_tools_is_modular_package_with_all_ten_tools() -> None:
    assert hasattr(tutor_tools, "__path__"), "tutor_tools must be a package directory"
    assert hasattr(registry, "ToolRegistry")
    assert hasattr(student_tools, "register_student_tools")
    assert hasattr(quiz_tools, "register_quiz_tools")
    assert hasattr(rag_tools, "register_rag_tools")
    assert hasattr(action_tools, "register_action_tools")

    # Backward-compatible re-exports
    assert tutor_tools.ToolRegistry is ToolRegistry
    assert tutor_tools.ToolDefinition is ToolDefinition
    assert tutor_tools.ToolError is ToolError
    assert tutor_tools.ToolInputError is ToolInputError
    assert tutor_tools.UnknownToolError is UnknownToolError
    assert tutor_tools.ToolExecutionError is ToolExecutionError
    assert callable(tutor_tools._get_retrieval_service)

    names = {d.name for d in TUTOR_TOOL_REGISTRY.get_all()}
    assert len(names) == 10
    assert names == {
        "get_student_profile",
        "get_weak_skills",
        "get_learning_progress",
        "search_question",
        "recommend_questions",
        "retrieve_global_knowledge",
        "retrieve_personal_documents",
        "add_vocab_card",
        "update_target_score",
        "adapt_active_study_plan",
    }

    gemini_tool = build_gemini_tool()
    assert {d.name for d in gemini_tool.function_declarations} == names


def test_docker_and_ci_configuration_files_exist_and_are_valid() -> None:
    docker_backend = PROJECT_ROOT / "Dockerfile.backend"
    docker_frontend = PROJECT_ROOT / "Dockerfile.frontend"
    docker_compose = PROJECT_ROOT / "docker-compose.yml"
    dockerignore = PROJECT_ROOT / ".dockerignore"
    pyproject = PROJECT_ROOT / "pyproject.toml"
    ci_workflow = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"

    for path in (
        docker_backend,
        docker_frontend,
        docker_compose,
        dockerignore,
        pyproject,
        ci_workflow,
    ):
        assert path.is_file(), f"Missing expected deployment/CI file: {path}"

    backend_text = docker_backend.read_text(encoding="utf-8")
    assert "uvicorn backend.app.main:app" in backend_text
    assert "HEALTHCHECK" in backend_text

    frontend_text = docker_frontend.read_text(encoding="utf-8")
    assert "streamlit" in frontend_text
    assert "toeic_scoring.py" in frontend_text

    compose_text = docker_compose.read_text(encoding="utf-8")
    assert "backend:" in compose_text
    assert "frontend:" in compose_text
    assert "TOEIC_API_BASE_URL: http://backend:8765" in compose_text
    assert "service_healthy" in compose_text

    parsed_toml = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert parsed_toml["project"]["name"] == "toeic-ai-agent"
    assert "ruff" in parsed_toml["tool"]
    assert "pytest" in parsed_toml["tool"]

    ci_text = ci_workflow.read_text(encoding="utf-8")
    assert "ruff check" in ci_text
    assert "pytest" in ci_text
