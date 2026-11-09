"""Synthetic training-state wiring only; no lifespan, data upload or training."""
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from api.routers import training


def make_app(private=True, current=None, jobs=None):
    app = FastAPI()  # Deliberately no production lifespan or model state.
    prefix = "_" if private else ""
    lock, job_state = threading.Lock(), {} if jobs is None else jobs
    setattr(app.state, prefix + "train_lock", lock)
    setattr(app.state, prefix + "training_jobs", job_state)
    setattr(app.state, prefix + "current_job_id", current)
    app.include_router(training.router)
    request = Request({"type": "http", "app": app})
    return app, request, lock, job_state


@pytest.mark.parametrize("private", [True, False])
def test_current_status_is_idle_for_server_private_and_legacy_public_fields(private):
    app, _, _, _ = make_app(private)
    response = TestClient(app).get("/api/training-status/current")
    assert response.status_code == 200
    assert response.json() == {"status": "idle", "finished": True, "message": "暂无训练任务"}


@pytest.mark.parametrize("private", [True, False])
def test_training_helpers_return_original_lock_and_job_dictionary(private):
    _, request, lock, jobs = make_app(private)
    assert training.get_train_lock(request) is lock
    assert training.get_training_jobs(request) is jobs
    assert training.get_current_job_id(request) is None


@pytest.mark.parametrize("private", [True, False])
def test_current_job_setter_updates_the_same_field_read_by_getter_and_polling(private):
    job = {"job_id": "synthetic-job", "status": "training", "progress_pct": 25, "finished": False}
    app, request, _, _ = make_app(private, jobs={"synthetic-job": job})
    training.set_current_job_id(request, "synthetic-job")
    assert training.get_current_job_id(request) == "synthetic-job"
    assert getattr(app.state, ("_" if private else "") + "current_job_id") == "synthetic-job"
    assert not hasattr(app.state, ("" if private else "_") + "current_job_id")
    response = TestClient(app).get("/api/training-status/current")
    assert response.status_code == 200
    assert response.json() == job


def test_private_idle_and_empty_dictionary_are_authoritative_over_stale_public_aliases():
    app, request, lock, jobs = make_app()
    app.state.train_lock = threading.Lock()
    app.state.training_jobs = {"obsolete-public-job": {"status": "training", "finished": False}}
    app.state.current_job_id = "obsolete-public-job"
    assert training.get_train_lock(request) is lock
    assert training.get_training_jobs(request) is jobs
    assert training.get_current_job_id(request) is None
    response = TestClient(app).get("/api/training-status/current")
    assert response.status_code == 200
    assert response.json()["status"] == "idle"


def test_setting_current_job_keeps_an_existing_public_alias_consistent():
    app, request, _, _ = make_app()
    app.state.current_job_id = "obsolete-public-job"
    training.set_current_job_id(request, "synthetic-new-job")
    assert app.state._current_job_id == app.state.current_job_id == "synthetic-new-job"
    assert training.get_current_job_id(request) == "synthetic-new-job"
    training.set_current_job_id(request, None)
    assert app.state._current_job_id is None
    assert app.state.current_job_id is None


@pytest.mark.parametrize("private", [True, False])
def test_start_job_only_registers_synthetic_state_and_current_poll_returns_it(private, monkeypatch):
    app, request, _, jobs = make_app(private)

    def no_training(*_args, **_kwargs):
        raise AssertionError("State wiring tests must not start training or initialize production models")

    monkeypatch.setattr(training, "_train_model_and_swap", no_training)
    from api import server
    monkeypatch.setattr(server, "_init_app_state", no_training)
    job_id = training._start_job(request, "Synthetic wiring regression", total_records=2, total_students=1)
    training.set_current_job_id(request, job_id)
    assert jobs[job_id]["total_records"] == 2
    assert jobs[job_id]["total_students"] == 1
    assert jobs[job_id]["status"] == "training"
    assert TestClient(app).get("/api/training-status/current").json() == jobs[job_id]


@pytest.mark.parametrize("private", [True, False])
def test_named_job_and_existing_current_fallback_remain_compatible(private):
    current = {"job_id": "synthetic-current", "status": "training", "finished": False}
    finished = {"job_id": "synthetic-finished", "status": "finished", "finished": True}
    app, _, _, _ = make_app(private, current="synthetic-current", jobs={"synthetic-current": current, "synthetic-finished": finished})
    client = TestClient(app)
    assert client.get("/api/training-status/synthetic-finished").json() == finished
    assert client.get("/api/training-status/unknown-synthetic-job").json() == current
