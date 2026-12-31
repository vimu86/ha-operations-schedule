"""Fixtures for isolated custom-integration tests."""

import inspect
import shutil
from pathlib import Path

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Attach each test's documented objective to its reports."""
    for item in items:
        objective = inspect.getdoc(getattr(item, "obj", None))
        item.user_properties.append(
            ("objective", objective.splitlines()[0] if objective else item.name)
        )


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Report the objectives and outcomes of tests that ran."""
    results = []
    for outcome in ("passed", "failed", "error", "skipped", "xfailed", "xpassed"):
        for report in terminalreporter.getreports(outcome):
            objective = next(
                (
                    value
                    for key, value in getattr(report, "user_properties", ())
                    if key == "objective"
                ),
                report.nodeid,
            )
            results.append(
                (report.nodeid, outcome, getattr(report, "when", "collection"), objective)
            )
    if results:
        terminalreporter.section("Test objectives")
        for nodeid, outcome, phase, objective in sorted(results):
            terminalreporter.write_line(
                f"{outcome.upper()} ({phase}): {objective} [{nodeid}]"
            )


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """Copy the scaffold and test-only integration into a temporary config."""
    source = Path(__file__).parents[1] / "custom_components"
    destination = Path(hass_tmp_config_dir) / "custom_components"
    shutil.copytree(source, destination)
    shutil.copytree(
        Path(__file__).parent / "fixtures" / "operations_feasibility",
        destination / "operations_feasibility",
    )
    shutil.copytree(
        Path(__file__).parent / "fixtures" / "operations_parity",
        destination / "operations_parity",
    )
    # Keep the test-only integrations visible alongside the repository's HACS package.
    monkeypatch.syspath_prepend(hass_tmp_config_dir)
    return hass_tmp_config_dir
