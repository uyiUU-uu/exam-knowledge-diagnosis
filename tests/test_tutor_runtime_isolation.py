"""Regression tests must never inherit this computer's saved provider keys."""
from pathlib import Path

from tutor import runtime


def test_default_test_runtime_has_no_production_model_credentials(tmp_path):
    assert Path(runtime.PATH).parent == tmp_path
    assert not Path(runtime.PATH).exists()
    assert not runtime.status()["llm_available"]
    assert not runtime.status()["vision_available"]


def test_explicit_fake_settings_still_work_and_remain_in_the_test_directory(tmp_path):
    runtime.save_settings({"TUTOR_LLM_API_KEY": "synthetic-test-only-credential",
                           "TUTOR_LLM_BASE_URL": "https://example.test/v1",
                           "TUTOR_LLM_MODEL": "synthetic-test-model"})
    assert Path(runtime.PATH).parent == tmp_path
    assert runtime.status()["llm_available"]
    assert runtime.status()["config"]["TUTOR_LLM_API_KEY"] is True
