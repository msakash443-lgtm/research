"""Every model or embedding adapter is built through `app/ai_controls.py` (X.281, ARCH-001 roadmap 1.1).

That module is where a project's AI setting (Off / Suggestions only / Full), its model route and its token budget
are applied. A caller that builds `OpenAICompatibleLLM` or `OpenAICompatibleEmbeddings` itself can skip all three,
so this test finds every construction in `app/` by AST and fails on any outside the gateway. Pure AST: nothing is
imported and no database is touched. Tests may build adapters directly; only application code is checked.
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"

ADAPTERS = frozenset({"OpenAICompatibleLLM", "OpenAICompatibleEmbeddings"})
# Alternate constructors on the chat adapter; each one picks an endpoint.
ADAPTER_CONSTRUCTORS = frozenset({"local", "for_participant_data"})

# The gateway, and the two modules that define the adapters (their classmethods build `cls(...)`).
ALLOWED_FILES = frozenset({"ai_controls.py", "agent/llm.py", "agent/embeddings.py"})


def egress_violations(sources: dict[str, str]) -> list[str]:
    """`path:line` of each adapter construction in `sources` (relative path -> text) outside the allowed files."""
    found = []
    for path, text in sorted(sources.items()):
        if path in ALLOWED_FILES:
            continue
        tree = ast.parse(text, filename=path)
        # `from app.agent.llm import OpenAICompatibleLLM as Llm` must not hide a construction.
        names = set(ADAPTERS)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names.update(alias.asname for alias in node.names if alias.name in ADAPTERS and alias.asname)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            direct = isinstance(func, ast.Name) and func.id in names
            alternate = (
                isinstance(func, ast.Attribute)
                and func.attr in ADAPTER_CONSTRUCTORS
                and isinstance(func.value, ast.Name)
                and func.value.id in names
            )
            if direct or alternate:
                found.append(f"{path}:{node.lineno}")
    return found


def _app_sources() -> dict[str, str]:
    return {
        path.relative_to(APP_DIR).as_posix(): path.read_text(encoding="utf-8")
        for path in APP_DIR.rglob("*.py")
    }


def test_every_model_and_embedding_adapter_is_built_in_the_ai_controls_gateway():
    assert egress_violations(_app_sources()) == [], (
        "build model/embedding adapters through app/ai_controls.py (llm_for_project, participant_llm_for_project, "
        "embedder_for_project, ...) so the project's AI setting, route and budget apply"
    )


def test_egress_guard_flags_direct_adapters_and_ignores_everything_else():
    sources = {
        "ai_controls.py": "OpenAICompatibleLLM(settings)",
        "agent/llm.py": "cls(settings)\nOpenAICompatibleLLM.local(settings)",
        "routers/direct.py": "llm = OpenAICompatibleLLM(settings)",
        "routers/classmethod.py": "x = 1\nllm = OpenAICompatibleLLM.for_participant_data(settings)",
        "routers/embed.py": "e = OpenAICompatibleEmbeddings(settings)",
        "routers/aliased.py": "from app.agent.llm import OpenAICompatibleLLM as Llm\nllm = Llm(settings)",
        "routers/typing_only.py": "def f(llm: OpenAICompatibleLLM) -> None:\n    llm.complete('a', 'b')",
        "routers/unrelated.py": "path = Path.local(x)\nvalue = other.for_participant_data(y)",
    }
    assert egress_violations(sources) == [
        "routers/aliased.py:2",
        "routers/classmethod.py:2",
        "routers/direct.py:1",
        "routers/embed.py:1",
    ]
