from utils.storage_config import storage_settings, storage_status


def test_json_is_the_safe_default():
    status = storage_status({})
    assert status["mode"] == "json" and status["ready"] is True


def test_invalid_backend_is_rejected():
    try:
        storage_settings({"DATA_BACKEND": "mysql"})
    except ValueError:
        pass
    else:
        raise AssertionError("未知存储后端必须被拒绝")


def test_postgres_needs_url_before_starting_cutover():
    status = storage_status({"DATA_BACKEND": "postgres"})
    assert status["ready"] is False
    assert "DATABASE_URL" in status["message"]
