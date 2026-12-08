from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from tests.support.execution import ExecuteHook, FakeExecute, option_value


def write_chart(chart_dir: Path, chart_yaml: dict[str, object]) -> Path:
    chart_dir.mkdir(parents=True, exist_ok=True)
    (chart_dir / "Chart.yaml").write_text(yaml.dump(chart_yaml))
    return chart_dir


def values_layers(args: Sequence[str]) -> list[Any]:
    """Read Helm's values files in argument order, before their cleanup."""
    return [
        yaml.safe_load(Path(args[index + 1]).read_text())
        for index, argument in enumerate(args)
        if argument == "-f"
    ]


def _pulled_reference(args: tuple[str, ...]) -> str:
    return args[args.index("pull") + 1]


def pulled_charts(fake: FakeExecute) -> dict[str, str]:
    """Version requested for each OCI reference the fake saw `helm pull`."""
    return {
        _pulled_reference(entry.args): option_value(entry.args, "--version")
        for entry in fake.calls_for("helm", "pull")
    }


def pulls_published_chart(annotations: dict[str, str] | None = None) -> ExecuteHook:
    """Hook for `helm pull --untar`: untars the chart named by the OCI reference.

    Like helm, the chart lands in a directory named after the chart under
    --destination, and its Chart.yaml is what zep-dev reads.
    """

    def pull(args: tuple[str, ...], kwargs: dict[str, object]) -> None:
        name = _pulled_reference(args).rsplit("/", 1)[-1]
        write_chart(
            Path(option_value(args, "--destination")) / name,
            {
                "name": name,
                "version": option_value(args, "--version"),
                "annotations": annotations or {},
            },
        )

    return pull


def renders_manifests(*manifests: str) -> ExecuteHook:
    """Hook for `helm template --output-dir`: writes one template file per manifest.

    Like helm, the files land under <output-dir>/<chart>/templates/, and their
    contents are what zep-dev reads.
    """

    def render(args: tuple[str, ...], kwargs: dict[str, object]) -> None:
        templates = Path(option_value(args, "--output-dir")) / "chart" / "templates"
        templates.mkdir(parents=True)
        for index, manifest in enumerate(manifests):
            (templates / f"{index}.yaml").write_text(manifest, encoding="utf-8")

    return render
