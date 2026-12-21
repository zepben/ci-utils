import os
from pathlib import Path

import pytest

from zep_dev.agent_sandboxes.config import read_config
from zep_dev.errors import ZepDevError


def test_missing_or_empty_configuration_selects_no_agents_or_mounts(
    sandboxes_config: Path,
) -> None:
    missing = read_config(os.environ)
    assert not missing.agents and not missing.mounts
    sandboxes_config.touch()
    assert read_config(os.environ) == missing


@pytest.mark.parametrize(
    "text",
    [
        "mounts: [~/a]\nextra: 1\n",
        "mounts: ~/a\n",
        "mounts: [\n",
        "- ~/a\n",
        "[]",
        "false",
        "agents: [~/client]",
        "agents: {client: false}",
    ],
)
def test_an_invalid_sandboxes_yaml_is_refused_naming_it(
    sandboxes_config: Path, text: str
) -> None:
    sandboxes_config.write_text(text)
    with pytest.raises(ZepDevError, match=f"Cannot read {sandboxes_config}"):
        read_config(os.environ)
