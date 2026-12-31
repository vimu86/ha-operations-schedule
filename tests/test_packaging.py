"""Verify the custom integration's HACS repository layout."""

import json
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image


def test_hacs_custom_integration_package() -> None:
    """Provide one discoverable integration with HACS metadata and a valid brand icon."""
    root = Path(__file__).parents[1]
    integrations = root / "custom_components"
    assert {path.name for path in integrations.iterdir() if path.is_dir()} == {
        "operations_schedule"
    }
    component = integrations / "operations_schedule"
    manifest = json.loads((component / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == component.name
    assert {"name", "version", "codeowners", "documentation", "issue_tracker"} <= manifest.keys()
    assert all(urlparse(manifest[key]).scheme == "https" for key in ("documentation", "issue_tracker"))
    assert (component / "__init__.py").is_file()
    hacs = json.loads((root / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["name"] and hacs["homeassistant"]
    with Image.open(component / "brand/icon.png") as icon:
        assert icon.format == "PNG" and icon.size == (256, 256)
        icon.verify()
