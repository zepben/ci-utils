"""Dependency rules for configuration, workflows, and integrations."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src/zep_dev"
CONFIGURATION = {"templates", "bindings", "names", "services", "distributions"}
ENVIRONMENTS = "zep_dev.development_environments"
SANDBOXES = "zep_dev.agent_sandboxes"
CONTEXTS = (ENVIRONMENTS, "zep_dev.ci", SANDBOXES)
EFFECTS = {"click", "os", "requests", "socket", "subprocess", "sys"}


def module_name(path: Path) -> str:
    parts = path.relative_to(SRC.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(path: Path) -> set[str]:
    module = module_name(path)
    package = module if path.stem == "__init__" else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            base = resolve_name(prefix, package) if node.level else prefix
            base_path = SRC.parent.joinpath(*base.split("."))
            if base_path.is_dir():
                for alias in node.names:
                    candidate = base_path / alias.name
                    if (
                        candidate.with_suffix(".py").is_file()
                        or (candidate / "__init__.py").is_file()
                    ):
                        found.add(f"{base}.{alias.name}")
                    else:
                        found.add(base)
            else:
                found.add(base)
    return found


def cli_module(name: str) -> bool:
    return (
        name == "zep_dev.cli"
        or any(name == f"{context}.cli" for context in CONTEXTS)
        or name in {"zep_dev.commands", "zep_dev.groups"}
        or name.startswith(("zep_dev.commands.", "zep_dev.groups."))
    )


def in_context(name: str, context: str) -> bool:
    return name == context or name.startswith(f"{context}.")


def asserts_never(body: list[ast.stmt]) -> bool:
    return (
        len(body) == 1
        and isinstance(body[0], ast.Expr)
        and isinstance(call := body[0].value, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "assert_never"
    )


def test_non_cli_modules_do_not_import_cli() -> None:
    violations = [
        f"{module_name(path)} -> {name}"
        for path in SRC.rglob("*.py")
        if not cli_module(module_name(path))
        for name in imports(path)
        if cli_module(name) or name == "click" or name.startswith("click.")
    ]
    assert violations == []


@pytest.mark.parametrize("module", ["tools.py", "tool_installation.py"])
def test_managed_tool_support_does_not_import_command_execution(module: str) -> None:
    # Execution validates tools; the reverse dependency would create a cycle.
    assert "zep_dev.infrastructure.execution" not in imports(
        SRC / "infrastructure" / module
    )


def test_configuration_does_not_import_effects_or_workflows() -> None:
    violations = [
        f"{module_name(path)} -> {name}"
        for path in (SRC / "development_environments").glob("*.py")
        if path.stem in CONFIGURATION
        for name in imports(path)
        if name.split(".")[0] in EFFECTS
        or (
            name.startswith("zep_dev.")
            and not any(
                name == f"{ENVIRONMENTS}.{module}"
                or name.startswith(f"{ENVIRONMENTS}.{module}.")
                for module in CONFIGURATION
            )
        )
    ]
    assert violations == []


def test_integrations_do_not_import_lifecycle_or_cli() -> None:
    violations = [
        f"{module_name(path)} -> {name}"
        for path in (SRC / "development_environments").glob("*.py")
        if path.stem not in CONFIGURATION | {"__init__", "lifecycle", "cli"}
        for name in imports(path)
        if name == f"{ENVIRONMENTS}.lifecycle"
        or name.startswith(f"{ENVIRONMENTS}.lifecycle.")
        or cli_module(name)
    ]
    assert violations == []


def test_sandbox_spec_does_no_io_and_imports_nothing_of_ours() -> None:
    violations = [
        name
        for name in imports(SRC / "agent_sandboxes/spec.py")
        if name.split(".")[0] in EFFECTS or name.startswith("zep_dev.")
    ]
    assert violations == []


def test_sandbox_integrations_do_not_import_lifecycle_or_cli() -> None:
    violations = [
        f"{module_name(path)} -> {name}"
        for path in (SRC / "agent_sandboxes").glob("*.py")
        if path.stem not in {"__init__", "spec", "lifecycle", "cli"}
        for name in imports(path)
        if name == f"{SANDBOXES}.lifecycle"
        or name.startswith(f"{SANDBOXES}.lifecycle.")
        or cli_module(name)
    ]
    assert violations == []


@pytest.mark.parametrize("context", CONTEXTS)
def test_context_is_private_except_for_root_cli_registration(context: str) -> None:
    violations = [
        f"{module_name(path)} -> {name}"
        for path in SRC.rglob("*.py")
        if not in_context(module_name(path), context)
        for name in imports(path)
        if in_context(name, context)
        and not (module_name(path) == "zep_dev.cli" and name == f"{context}.cli")
    ]
    assert violations == []


def test_image_archives_do_not_depend_on_warm_up_or_chart_rendering() -> None:
    dependencies = imports(SRC / "development_environments/images.py")
    assert dependencies.isdisjoint(
        f"{ENVIRONMENTS}.{module}"
        for module in (
            "image_warm_up",
            "helm",
            "chart_sources",
            "templates",
            "services",
        )
    )


def test_kubernetes_observation_does_not_depend_on_warm_up_policy() -> None:
    assert f"{ENVIRONMENTS}.image_warm_up" not in imports(
        SRC / "development_environments/kubernetes.py"
    )


def test_wildcard_case_only_asserts_never() -> None:
    """A wildcard arm absorbs new union members where mypy cannot see them."""
    violations = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Match):
                continue
            for case in node.cases:
                pattern = case.pattern
                irrefutable = (
                    isinstance(pattern, ast.MatchAs)
                    and pattern.pattern is None
                    and case.guard is None
                )
                if irrefutable and not asserts_never(case.body):
                    violations.append(f"{module_name(path)}:{pattern.lineno}")
    assert violations == []
