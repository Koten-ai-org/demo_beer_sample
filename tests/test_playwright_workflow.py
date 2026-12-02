"""The Playwright gates stay outside the image and outside pytest tests."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _job_names(workflow: str) -> list[str]:
    names: list[str] = []
    seen_jobs = False
    for line in workflow.splitlines():
        if line == "jobs:":
            seen_jobs = True
            continue
        if not seen_jobs:
            continue
        if line and not line.startswith(" "):
            break
        if line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
            names.append(line.strip()[:-1])
    return names


def _step(workflow: str, step_name: str) -> str:
    marker = f"name: {step_name}"
    return workflow.split(marker, 1)[1].split("\n      - ", 1)[0]


def test_playwright_stays_out_of_the_image() -> None:
    requirements = _text("requirements.txt").lower()
    dockerfile = _text("Dockerfile").lower()
    dev = _text("requirements-dev.txt")
    assert "playwright" not in requirements
    assert "pytest" not in requirements
    assert "playwright" not in dockerfile
    assert "pytest-playwright" in dev
    assert "-r requirements.txt" in dev


def test_ci_runs_unit_tests_and_the_stubbed_browser() -> None:
    ci = _text(".github/workflows/ci.yml")
    assert "python -m pytest tests" in ci
    assert "python -m pytest e2e\n" in ci or "python -m pytest e2e\r\n" in ci
    assert "playwright install --with-deps chromium" in ci
    assert "e2e-results" in ci
    assert "branches:" in ci
    assert "- main" in ci


def test_release_checks_the_version_image_live_zeus_and_pour() -> None:
    release = _text(".github/workflows/release.yml")
    assert _job_names(release) == ["version", "secrets", "unit", "browser", "publish"]
    assert release.count("docker build") == 1
    assert release.count("-p 8090:8090") == 1
    assert release.count("--network host") == 1
    assert "GITHUB_REF_NAME" in release
    assert "FastAPI" in release
    assert "/healthz" in release
    assert "ZEUS_URL=http://127.0.0.1:9" in release
    assert "E2E_BASE_URL=http://127.0.0.1:8090" in release
    assert "python -m pytest e2e\n" in release
    assert "python -m pytest e2e -m live" in release
    assert "python -m pytest e2e -m pour" in release
    assert "needs.secrets.outputs.live == 'true'" in release
    assert "needs.secrets.outputs.pour == 'true'" in release
    assert "secrets.ZEUS_URL" in release
    assert "secrets.ZEUS_USERNAME" in release
    assert "secrets.ZEUS_PASSWORD" in release
    assert "secrets.LLM_API_KEY" in release
    assert "gh release create" in release
    assert "gh release view" in release
    browser = release.split("\n  browser:\n", 1)[1].split("\n  publish:\n", 1)[0]
    assert "needs: [version, secrets]" in browser
    assert "!cancelled()" in browser
    assert "needs.version.result == 'success'" in browser
    live = _step(release, "Live catalog checks")
    assert "continue-on-error" not in live
    pour = _step(release, "Pour checks")
    assert "continue-on-error: true" in pour
    assert "timeout 35m" in pour
    assert "timeout-minutes" not in pour
    publish = release.split("\n  publish:\n", 1)[1]
    assert "needs: [version, secrets, unit, browser]" in publish
    assert "needs.secrets.result == 'success'" in publish
    assert "needs.browser.result == 'success'" in publish
    assert "needs.live.result" not in release


def test_workflow_doc_covers_ci_and_release() -> None:
    readme = _text("README.md")
    doc = _text("docs/workflows.md")
    assert "docs/workflows.md" in readme
    assert ".github/workflows/ci.yml" in doc
    assert ".github/workflows/release.yml" in doc
    assert "E2E_BASE_URL" in doc
    assert "ZEUS_URL" in doc
    assert "gh release view" in doc


def test_browser_suite_is_outside_the_unit_directory() -> None:
    assert (ROOT / "e2e" / "test_page.py").is_file()
    assert (ROOT / "e2e" / "test_live.py").is_file()
    assert (ROOT / "e2e" / "test_pour.py").is_file()
    assert not (ROOT / "tests" / "test_page.py").exists()
    ini = _text("e2e/pytest.ini")
    assert 'not live and not pour' in ini
    assert "--browser chromium" in ini
