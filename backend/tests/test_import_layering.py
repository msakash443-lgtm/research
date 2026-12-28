"""Import-layering baseline (X.280, ARCH-001 roadmap 0.4).

Records today's `app.*` import graph as a contract so coupling cannot grow while the code is refactored. Every
import counts, including lazy ones inside functions. Pure AST: nothing is imported, no database is touched.

The baselines below are the graph as of 2026-12-08, not an ideal. A failure means a new edge appeared:
remove it (usually by moving the shared code down a layer), or, if the edge is deliberate, add it here in the
same change so a reviewer sees it. Baselines may only shrink or be extended with review; never loosen one just
to turn the test green.
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"

# Nothing may import these: they are process entry points, not libraries.
ENTRYPOINTS = frozenset({"app.main", "app.worker", "app.worker_healthcheck"})

# Only `app.main` mounts routers. Routers may not import one another, except the edges listed here.
ALLOWED_ROUTER_TO_ROUTER = frozenset({("app.routers.uploaded_documents", "app.routers.sources")})

# Foundation modules: what each may import from the rest of `app`. These sit under everything else.
FOUNDATION_IMPORTS = {
    "app.config": frozenset({"app.connectors.access", "app.privacy_profile", "app.ui_themes"}),
    "app.database": frozenset({"app.config"}),
    "app.doi": frozenset(),
    "app.untrusted_text": frozenset(),
}

# Source connectors are leaves: besides each other they may use only these modules.
CONNECTOR_EXTERNAL_IMPORTS = frozenset({"app.config", "app.doi", "app.venue_check"})

# The agent package. The model adapters stay low; the executor is the one orchestrator and its imports are frozen.
AGENT_ADAPTER_EXTERNAL_IMPORTS = frozenset({"app.config", "app.doi", "app.models"})
AGENT_EXECUTOR_EXTERNAL_IMPORTS = frozenset(
    {
        "app.ai_controls",
        "app.ai_inputs",
        "app.ai_item_locks",
        "app.answer_guard",
        "app.artifacts",
        "app.audit",
        "app.citation_support",
        "app.config",
        "app.database",
        "app.models",
        "app.objective_context",
        "app.output_schemas",
        "app.prompt_registry",
        "app.requester_access",
        "app.source_flags",
        "app.source_gate_guard",
        "app.task_registry",
        "app.untrusted_text",
        "app.venue_check",
    }
)

# Modules that sit in an import cycle today (the models/guards/audit/gates/task-queue knot, via lazy imports).
# No module may join it. It may shrink: delete a name here when its cycle is broken.
CYCLE_BASELINE = frozenset(
    {
        "app.audit",
        "app.audit_guard",
        "app.claim_guard",
        "app.excerpt_guard",
        "app.gates",
        "app.ledger_guard",
        "app.models",
        "app.note_guard",
        "app.project_schema_guard",
        "app.research_question_guard",
        "app.research_types",
        "app.source_gate_guard",
        "app.stage_order",
        "app.suggestion_guard",
        "app.task_queue",
        "app.task_registry",
        "app.theory_construct_guard",
    }
)


def _module_names(app_dir: Path) -> dict[str, Path]:
    names = {}
    for path in app_dir.rglob("*.py"):
        parts = list(path.relative_to(app_dir.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        names[".".join(parts)] = path
    return names


def import_graph(app_dir: Path = APP_DIR) -> dict[str, set[str]]:
    """Module -> the `app` modules it imports, anywhere in the file (relative imports resolved)."""
    modules = _module_names(app_dir)
    graph: dict[str, set[str]] = {name: set() for name in modules}
    for name, path in modules.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package.split(".")
                    base = base[: len(base) - (node.level - 1)]
                    source = ".".join(base + ([node.module] if node.module else []))
                else:
                    source = node.module or ""
                # `from app.agent import llm` names a submodule; `from app.models import Foo` names the module.
                targets = [
                    f"{source}.{alias.name}" if f"{source}.{alias.name}" in modules else source
                    for alias in node.names
                ]
            graph[name].update(t for t in targets if t in modules and t != name)
    return graph


def entrypoint_violations(graph):
    return sorted(
        f"{importer} imports entry point {target}"
        for importer, targets in graph.items()
        for target in targets & ENTRYPOINTS
    )


def router_violations(graph):
    found = []
    for importer, targets in graph.items():
        for target in targets:
            if not target.startswith("app.routers."):
                continue
            if importer == "app.main":
                continue
            if importer.startswith("app.routers.") and (importer, target) in ALLOWED_ROUTER_TO_ROUTER:
                continue
            found.append(f"{importer} imports router {target}; only app.main mounts routers")
    return sorted(found)


def _outside_allowed(graph, modules, allowed, *, inside=()):
    found = []
    for importer in modules:
        for target in sorted(graph[importer]):
            if target in allowed or any(target == p or target.startswith(p + ".") for p in inside):
                continue
            found.append(f"{importer} imports {target}")
    return found


def foundation_violations(graph):
    found = []
    for module, allowed in FOUNDATION_IMPORTS.items():
        found += _outside_allowed(graph, [module], allowed)
    return found


def connector_violations(graph):
    members = [m for m in graph if m.startswith("app.connectors")]
    return _outside_allowed(graph, members, CONNECTOR_EXTERNAL_IMPORTS, inside=("app.connectors",))


def agent_violations(graph):
    members = [m for m in graph if m.startswith("app.agent")]
    found = []
    for module in members:
        allowed = AGENT_EXECUTOR_EXTERNAL_IMPORTS if module == "app.agent.executor" else AGENT_ADAPTER_EXTERNAL_IMPORTS
        found += _outside_allowed(graph, [module], allowed, inside=("app.agent",))
    return found


def cyclic_modules(graph):
    """Modules in a non-trivial strongly connected component (Tarjan)."""
    index, low, stack, on_stack, result = {}, {}, [], set(), set()

    def visit(node):
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for nxt in graph[node]:
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                result.update(component)

    for node in graph:
        if node not in index:
            visit(node)
    return result


def cycle_violations(graph):
    return sorted(f"{m} is in an import cycle" for m in cyclic_modules(graph) - CYCLE_BASELINE)


def test_layering_entry_points_are_never_imported():
    assert entrypoint_violations(import_graph()) == []


def test_layering_only_app_main_mounts_routers():
    assert router_violations(import_graph()) == []


def test_layering_foundation_modules_import_nothing_new():
    assert foundation_violations(import_graph()) == []


def test_layering_connectors_stay_leaf_modules():
    assert connector_violations(import_graph()) == []


def test_layering_agent_package_imports_stay_within_its_baseline():
    assert agent_violations(import_graph()) == []


def test_layering_no_module_joins_an_import_cycle():
    assert cycle_violations(import_graph()) == []


def test_layering_checks_catch_the_edges_they_exist_for():
    graph = {
        "app.main": {"app.routers.a"},
        "app.routers.a": {"app.routers.b"},
        "app.routers.b": set(),
        "app.agent.llm": {"app.routers.a", "app.audit"},
        "app.agent.executor": set(),
        "app.connectors.x": {"app.models"},
        "app.config": {"app.models"},
        "app.database": set(),
        "app.doi": set(),
        "app.untrusted_text": set(),
        "app.p": {"app.q"},
        "app.q": {"app.p", "app.main"},
        "app.main2": {"app.main"},
        "app.audit": set(),
        "app.models": set(),
    }
    assert entrypoint_violations(graph) == [
        "app.main2 imports entry point app.main",
        "app.q imports entry point app.main",
    ]
    assert any("app.agent.llm imports router app.routers.a" in v for v in router_violations(graph))
    assert any("app.routers.a imports router app.routers.b" in v for v in router_violations(graph))
    assert "app.agent.llm imports app.audit" in agent_violations(graph)
    assert "app.connectors.x imports app.models" in connector_violations(graph)
    assert "app.config imports app.models" in foundation_violations(graph)
    assert cycle_violations(graph) == ["app.p is in an import cycle", "app.q is in an import cycle"]
