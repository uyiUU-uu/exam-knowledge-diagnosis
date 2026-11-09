"""Structural checks, not a substitute for real-browser visual acceptance."""
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class Structure(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.nodes = []
        self.stack = []
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "parents": tuple(self.stack)}
        self.nodes.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                self.stack = self.stack[:index]
                break

    def by_id(self, name):
        matches = [node for node in self.nodes if node["attrs"].get("id") == name]
        assert len(matches) == 1, f"ID {name} should occur once"
        return matches[0]

    def has_parent(self, node, *, name=None, css=None):
        return any((name and parent["attrs"].get("id") == name) or
                   (css and css in parent["attrs"].get("class", "").split()) for parent in node["parents"])


@pytest.fixture
def index():
    return Structure((FRONTEND / "index.html").read_text(encoding="utf-8"))


@pytest.fixture
def lesson():
    source = (FRONTEND / "js/live-lesson.js").read_text(encoding="utf-8")
    markup = re.search(r"dialog\.innerHTML=`(.*?)`;", source, re.S).group(1)
    return Structure(markup)


def test_main_landmark_and_accessible_account_controls(index):
    assert index.by_id("workspace-content")["tag"] == "main"
    assert index.by_id("main-nav")["attrs"]["role"] == "tablist"
    assert index.by_id("auth-form")["attrs"]["aria-modal"] == "true"
    assert index.by_id("auth-password")["attrs"]["minlength"] == "8"
    assert index.by_id("auth-message")["attrs"]["role"] == "alert"
    assert any(node["attrs"].get("href") == "#workspace-content" for node in index.nodes)


def test_all_sections_remain_inside_workspace_and_scripts_outside(index):
    sections = [node for node in index.nodes if node["attrs"].get("id", "").startswith("section-")]
    assert len(sections) == 24
    assert all(index.has_parent(node, name="workspace-content") for node in sections)
    scripts = [node for node in index.nodes if node["tag"] == "script"]
    assert not any(index.has_parent(node, name="workspace-content") for node in scripts)


def test_personal_paper_entry_available_to_students_and_teachers(index):
    tab = index.by_id("tab-paper-check")
    assert tab["attrs"]["data-role"] == "both"
    assert tab["attrs"]["aria-controls"] == "section-paper-check"
    assert index.has_parent(index.by_id("personal-paper-workspace"), name="section-paper-check")


def test_css_and_javascript_links_are_local_existing_and_ordered(index):
    links = [node["attrs"].get("href", "") for node in index.nodes if node["tag"] == "link"]
    scripts = [node["attrs"].get("src", "") for node in index.nodes if node["tag"] == "script"]
    for resource in links + scripts:
        if resource:
            assert not re.match(r"https?://", resource)
            assert (FRONTEND / resource.split("?")[0]).is_file()
    assert any(resource.startswith("css/ui-refresh.css?v=") for resource in links)
    assert scripts.index(next(value for value in scripts if value.startswith("js/ui-workspace.js"))) < scripts.index(next(value for value in scripts if value.startswith("js/live-lesson.js")))


def test_original_teacher_is_text_and_live_presenter_waits_for_connected_media(index, lesson):
    original = index.by_id("tutor-avatar")
    assert "文字" in original["attrs"]["aria-label"]
    assert not any(node["tag"] in {"img", "video", "canvas", "svg"} and original in node["parents"] for node in index.nodes)
    video = lesson.by_id("lesson-avatar-video")
    canvas = lesson.by_id("lesson-avatar-canvas")
    assert video["tag"] == "video" and canvas["tag"] == "canvas"
    assert "hidden" in video["attrs"] and "hidden" in canvas["attrs"]
    assert {"playsinline", "muted"} <= video["attrs"].keys()
    assert "src" not in video["attrs"]
    assert "AI合成" in video["attrs"]["aria-label"]
    assert lesson.by_id("lesson-presenter-placeholder")["attrs"]["role"] == "status"
    assert not any(node["tag"] == "img" and lesson.has_parent(node, name="lesson-teacher") for node in lesson.nodes)


def test_teacher_and_questions_never_overlay_whiteboard(lesson):
    assert lesson.has_parent(lesson.by_id("lesson-teacher"), name="lesson-rail")
    assert not lesson.has_parent(lesson.by_id("lesson-teacher"), css="lesson-board")
    assert lesson.has_parent(lesson.by_id("lesson-question"), css="lesson-study")
    assert lesson.has_parent(lesson.by_id("lesson-steps"), css="lesson-board")
    assert lesson.has_parent(lesson.by_id("lesson-form"), css="lesson-footer")
    assert lesson.has_parent(lesson.by_id("lesson-reply"), css="lesson-footer")
    assert lesson.has_parent(lesson.by_id("lesson-reply"), name="lesson-history")
    assert not lesson.has_parent(lesson.by_id("lesson-reply"), css="lesson-board")
    assert lesson.by_id("lesson-input")["tag"] == "textarea"


def test_main_lesson_actions_stay_in_footer_and_voice_explanations_stay_available(lesson):
    actions = [node for node in lesson.nodes if node["attrs"].get("data-lesson") in {"play", "pause", "auto-voice"}]
    assert len(actions) == 3
    assert all(lesson.has_parent(node, css="lesson-footer") for node in actions)
    assert lesson.by_id("lesson-voice-mode")["attrs"]["aria-describedby"] == "lesson-voice-help"
    assert lesson.has_parent(lesson.by_id("lesson-voice-help"), name="lesson-settings")


def test_scan_followup_is_secondary_without_removing_review_or_diagnosis(index):
    followup = index.by_id("flow-followup")
    assert followup["tag"] == "details"
    assert "open" not in followup["attrs"]
    for name in ("flow-analysis-header", "flow-grade", "flow-review", "flow-analysis", "flow-suggest"):
        assert index.has_parent(index.by_id(name), name="flow-followup")
    assert not index.has_parent(index.by_id("scan-workspace"), name="flow-followup")


@pytest.mark.parametrize("resource", ["index.html", "css/ui-refresh.css", "css/live-lesson.css", "css/tutor-classroom.css", "js/ui-workspace.js", "js/avatar-compositor.js"])
def test_static_assets_served_without_external_or_model_calls(resource, monkeypatch):
    from api.server import app
    def forbidden_startup(_):
        raise AssertionError("Static asset checks must not initialize training or production state")
    monkeypatch.setattr("api.server._init_app_state", forbidden_startup)
    client = TestClient(app)
    try:
        response = client.get(f"/frontend/{resource}")
    finally:
        client.close()
    assert response.status_code == 200
    assert response.content == (FRONTEND / resource).read_bytes()


@pytest.mark.parametrize("filename", ["ui-refresh.css", "live-lesson.css", "tutor-classroom.css"])
def test_stylesheets_have_valid_css_structure(filename):
    tinycss2 = pytest.importorskip("tinycss2")
    rules = tinycss2.parse_stylesheet((FRONTEND / "css" / filename).read_text(encoding="utf-8"), skip_whitespace=True, skip_comments=True)
    def validate(nodes):
        for node in nodes:
            assert node.type != "error", getattr(node, "message", "CSS syntax error")
            if node.type == "qualified-rule":
                for declaration in tinycss2.parse_declaration_list(node.content, skip_whitespace=True, skip_comments=True):
                    assert declaration.type != "error", getattr(declaration, "message", "CSS declaration error")
            elif node.type == "at-rule" and node.content:
                validate(tinycss2.parse_rule_list(node.content, skip_whitespace=True, skip_comments=True))
    validate(rules)
