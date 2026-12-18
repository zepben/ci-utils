from pathlib import Path

import pytest

from zep_dev.infrastructure.tools import ArchiveFormat, RequiredTool

TOOL = RequiredTool(
    name="tool",
    version="1",
    url="https://example.org/{version}",
    sha256="0" * 64,
    archive_member="tool",
    archive_format=ArchiveFormat.TAR_GZ,
)
CHANGED = {
    "name": "other",
    "version": "2",
    "url": "https://example.net/{version}",
    "sha256": "1" * 64,
    "archive_member": "other",
    "archive_format": ArchiveFormat.ZIP,
}


@pytest.mark.parametrize(
    ("archive_member", "archive_format"),
    [
        ("tool", ArchiveFormat.NONE),
        (None, ArchiveFormat.TAR_GZ),
        (None, ArchiveFormat.ZIP),
    ],
)
def test_required_tool_rejects_inconsistent_archive_configuration(
    archive_member: str | None,
    archive_format: ArchiveFormat,
) -> None:
    with pytest.raises(
        ValueError,
        match="archive_member and archive_format must be set together",
    ):
        RequiredTool(
            name="test-tool",
            version="1.0.0",
            url="http://unused/{version}",
            sha256="0" * 64,
            archive_member=archive_member,
            archive_format=archive_format,
        )


def test_every_manifest_field_has_a_changed_value() -> None:
    assert CHANGED.keys() == RequiredTool.model_fields.keys()


@pytest.mark.parametrize("field", RequiredTool.model_fields)
def test_tool_record_covers_every_manifest_field(field: str, tmp_path: Path) -> None:
    TOOL.write_record(tmp_path)

    assert TOOL.is_recorded(tmp_path)
    assert not TOOL.model_copy(update={field: CHANGED[field]}).is_recorded(tmp_path)
