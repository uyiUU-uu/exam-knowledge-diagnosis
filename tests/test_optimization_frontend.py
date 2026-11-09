"""Run real frontend functions with isolated mock HTTP/DOM; no live accounts or model calls."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_current_entrypoint_sources_cover_the_extracted_global_functions():
    from tests.frontend_source import loaded_frontend_scripts
    source = loaded_frontend_scripts(ROOT / "frontend")
    for function in ("authSubmit", "loadMyDiagnosis", "loadLearningTasks", "loadLearningProgress", "submitAnswer", "renderExamHeader", "authenticatedDownload"):
        assert f"function {function}(" in source
    assert "Extracted classic script" in source


def test_student_flow_and_authenticated_exports():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; run tests/js/optimization-flow.test.cjs with the bundled runtime")
    result = subprocess.run(
        [node, "--test", str(ROOT / "tests/js/optimization-flow.test.cjs")],
        cwd=ROOT, text=True, encoding="utf-8", capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
