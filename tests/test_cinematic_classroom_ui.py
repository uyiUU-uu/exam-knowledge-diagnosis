"""Offline classroom layout contracts; these do not certify browser/media quality."""
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
VOID = {"br", "img", "input", "link", "meta", "source", "track", "wbr"}


class Layout(HTMLParser):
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

    def by_id(self, value):
        matches = [node for node in self.nodes if node["attrs"].get("id") == value]
        assert len(matches) == 1
        return matches[0]

    @staticmethod
    def inside(node, css):
        return any(css in parent["attrs"].get("class", "").split() for parent in node["parents"])


@pytest.fixture
def layout():
    source = (ROOT / "frontend/js/live-lesson.js").read_text(encoding="utf-8")
    markup = re.search(r"dialog\.innerHTML=`(.*?)`;", source, re.S).group(1)
    return Layout(markup)


def css_rule(css, selector):
    return css_rules(css, selector)[0]


def css_rules(css, selector):
    bodies = re.findall(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]+)\}", css)
    assert bodies, f"Missing CSS rule: {selector}"
    return [
        dict(declaration.strip().split(":", 1) for declaration in body.split(";") if declaration.strip())
        for body in bodies
    ]


def rgb_from_hex(color):
    digits = color.lstrip("#")
    if len(digits) in (3, 4):
        digits = "".join(digit * 2 for digit in digits)
    assert len(digits) in (6, 8)
    return tuple(int(digits[index:index + 2], 16) for index in (0, 2, 4))


def assert_light_background(rule):
    colors = re.findall(r"#[\da-fA-F]{3,8}\b", rule["background"])
    assert colors, "The scene background must have explicit light colors"
    assert all(min(rgb_from_hex(color)) >= 230 for color in colors)


def resolve_scene_vars(css, declaration):
    scene = css_rule(css, ".live-lesson")
    return re.sub(r"var\((--[a-z-]+)\)", lambda match: scene[match.group(1)], declaration)


def media_rules(css, condition):
    start = re.search(r"@media\s*" + re.escape(condition) + r"\s*\{", css).end()
    depth = 1
    for index in range(start, len(css)):
        depth += (css[index] == "{") - (css[index] == "}")
        if depth == 0:
            return css[start:index]
    raise AssertionError("Unclosed media rule")


def test_every_cinematic_classroom_id_is_unique(layout):
    counts = Counter(node["attrs"]["id"] for node in layout.nodes if "id" in node["attrs"])
    assert len(counts) > 30
    assert all(count == 1 for count in counts.values())


def test_teacher_whiteboard_and_bottom_question_have_distinct_regions(layout):
    assert layout.inside(layout.by_id("lesson-teacher"), "lesson-rail")
    assert not layout.inside(layout.by_id("lesson-teacher"), "lesson-board")
    assert layout.inside(layout.by_id("lesson-reply"), "lesson-footer")
    assert not layout.inside(layout.by_id("lesson-reply"), "lesson-board")
    assert layout.by_id("lesson-history") in layout.by_id("lesson-reply")["parents"]
    assert layout.inside(layout.by_id("lesson-form"), "lesson-footer")
    assert not layout.inside(layout.by_id("lesson-form"), "lesson-rail")
    assert layout.by_id("lesson-reply")["attrs"]["aria-label"]


def test_reference_question_and_auxiliary_panels_use_native_details(layout):
    for name in ("lesson-question-panel", "lesson-history", "lesson-settings"):
        panel = layout.by_id(name)
        assert panel["tag"] == "details"
        assert any(node["tag"] == "summary" and panel in node["parents"] for node in layout.nodes)
    assert layout.inside(layout.by_id("lesson-question"), "lesson-pinned-question")
    assert layout.inside(layout.by_id("lesson-options"), "lesson-pinned-question")
    assert not layout.inside(layout.by_id("lesson-question"), "lesson-question-body")
    assert layout.inside(layout.by_id("lesson-reference"), "lesson-question-body")


def test_complete_question_is_pinned_outside_the_scrolling_narration_and_evidence_details(layout):
    question = layout.by_id("lesson-question")
    options = layout.by_id("lesson-options")
    evidence = layout.by_id("lesson-question-panel")
    pinned = [node for node in layout.nodes if "lesson-pinned-question" in node["attrs"].get("class", "").split()]
    assert len(pinned) == 1
    assert pinned[0]["tag"] == "section"
    assert pinned[0]["attrs"]["aria-label"]
    for node in (question, options):
        assert layout.inside(node, "lesson-study")
        assert not layout.inside(node, "lesson-paper")
        assert evidence not in node["parents"]
        assert layout.nodes.index(node) < layout.nodes.index(evidence)
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    panel = css_rule(css, ".lesson-pinned-question")
    assert panel["flex-shrink"] == "0"
    assert panel["overflow"] == "auto"
    assert css_rule(css, ".lesson-pinned-question h2")["white-space"] == "pre-wrap"
    assert css_rule(css, ".lesson-pinned-question pre")["white-space"] == "pre-wrap"
    for selector in (".lesson-pinned-question h2", ".lesson-pinned-question pre"):
        rule = css_rule(css, selector)
        assert rule.get("text-overflow") != "ellipsis"
        assert rule.get("display") != "none"


def test_full_analysis_is_an_explicit_board_action_and_unstarted_narration_has_a_hint(layout):
    actions = [node for node in layout.nodes if node["attrs"].get("data-lesson") == "read-analysis"]
    assert len(actions) == 1
    assert actions[0]["tag"] == "button"
    assert actions[0]["attrs"]["type"] == "button"
    assert layout.inside(actions[0], "lesson-board-toolbar")
    hint = layout.by_id("lesson-reveal-hint")
    assert hint["tag"] == "p"
    assert layout.inside(hint, "lesson-paper")


def test_teacher_video_has_no_demo_source_or_auto_loop(layout):
    videos = [node for node in layout.nodes if node["tag"] == "video"]
    assert len(videos) == 1
    attrs = videos[0]["attrs"]
    assert attrs["id"] == "lesson-avatar-video"
    assert {"playsinline", "muted", "hidden"} <= attrs.keys()
    assert not {"src", "loop", "autoplay", "poster"} & attrs.keys()
    assert "composited-source" in attrs["class"].split()
    assert "AI合成" in attrs["aria-label"]
    assert not any(node["attrs"].get("id") == "lesson-portrait" for node in layout.nodes)
    assert not any(node["tag"] == "img" for node in layout.nodes)
    placeholder = layout.by_id("lesson-presenter-placeholder")
    assert placeholder["attrs"]["role"] == "status"
    assert layout.inside(placeholder, "lesson-presenter-stage")


def test_return_and_interruption_remain_explicit_keyboard_buttons(layout):
    actions = {node["attrs"]["data-lesson"]: node for node in layout.nodes if "data-lesson" in node["attrs"]}
    for action in ("close", "pause", "play", "connect-avatar", "disconnect-avatar"):
        assert actions[action]["tag"] == "button"
        assert actions[action]["attrs"]["type"] == "button"
    assert "返回批改" in actions["close"]["attrs"]["aria-label"]
    assert layout.inside(actions["pause"], "lesson-footer")


def test_connection_devices_are_in_the_bottom_controls_and_not_on_the_video(layout):
    devices = layout.by_id("lesson-avatar-actions")
    assert layout.inside(devices, "lesson-footer")
    assert layout.inside(devices, "lesson-controls")
    assert not layout.inside(devices, "lesson-rail")
    for action in ("connect-avatar", "disconnect-avatar"):
        matches = [node for node in layout.nodes if node["attrs"].get("data-lesson") == action]
        assert len(matches) == 1
        assert devices in matches[0]["parents"]
        assert layout.inside(matches[0], "lesson-footer")
        assert not layout.inside(matches[0], "lesson-presenter-stage")


def test_capability_disclosure_is_static_inside_the_privacy_panel(layout):
    note = layout.by_id("lesson-persona-note")
    assert layout.by_id("lesson-settings") in note["parents"]
    assert layout.inside(note, "lesson-extra-body")
    assert not layout.inside(note, "lesson-rail")
    captions = [node for node in layout.nodes if "lesson-teacher-caption" in node["attrs"].get("class", "").split()]
    assert len(captions) == 1
    assert layout.inside(captions[0], "lesson-presenter-stage")
    assert layout.inside(layout.by_id("lesson-media-state"), "lesson-presenter-stage")


def test_compose_textarea_has_implicit_label_and_never_replaces_text_input_with_microphone(layout):
    field = layout.by_id("lesson-input")
    assert field["tag"] == "textarea"
    assert field["attrs"]["maxlength"] == "4000"
    assert any(parent["tag"] == "label" for parent in field["parents"])
    assert layout.by_id("lesson-send")["attrs"]["type"] == "submit"


def test_presenter_framing_preserves_proportion_and_provides_narrow_and_short_layouts(layout):
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    framing = css_rule(css, ".lesson-avatar-video,.lesson-avatar-canvas")
    assert framing["object-fit"] == "contain"
    assert framing["position"] == "absolute"
    assert framing["inset"] == "0"
    assert framing["height"] == framing["max-width"] == "100%"
    assert framing["width"] == "auto"
    ratio_width, ratio_height = map(int, framing["aspect-ratio"].split("/"))
    assert (ratio_width, ratio_height) == (3, 4)
    assert framing["object-position"] == "center bottom"
    for rule in css_rules(css, ".lesson-avatar-video,.lesson-avatar-canvas"):
        assert rule.get("transform", "none") == "none"
        assert rule.get("filter", "none") == "none"
        assert rule.get("object-fit", "contain") == "contain"
    # The real alpha canvas must not be animated or reshaped to fabricate body
    # motion; all visible movement is provided by the actual RTC frames.
    assert "@keyframes" not in css
    assert all(value.strip().startswith("none") for value in re.findall(r"\banimation\s*:\s*([^;}]+)", css))
    assert css_rule(css, ".lesson-presenter-stage")["position"] == "relative"
    assert "@media(max-width:760px)" in css
    assert "@media(max-height:600px)" in css
    columns = css_rule(css, ".lesson-content")["grid-template-columns"]
    assert columns == "minmax(0,3fr) minmax(0,2fr)"
    motion = css_rules(css, ".live-lesson *")[-1]
    assert motion["animation"] == "none!important"
    assert motion["transition"] == "none!important"
    assert motion["scroll-behavior"] == "auto!important"


def test_transparent_canvas_preserves_decoding_but_never_exposes_raw_video_or_portrait(layout):
    canvas = layout.by_id("lesson-avatar-canvas")
    assert canvas["tag"] == "canvas"
    assert "hidden" in canvas["attrs"]
    assert "AI合成" in canvas["attrs"]["aria-label"]
    assert layout.inside(canvas, "lesson-presenter-stage")
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    source = css_rule(css, ".live-lesson .lesson-avatar-video")
    assert source["opacity"] == "0!important"
    assert source["pointer-events"] == "none"
    assert source.get("display") != "none"
    assert source.get("visibility") != "hidden"
    assert "mask-image" not in css
    assert ".lesson-portrait" not in css
    stage = css_rule(css, ".lesson-presenter-stage")
    assert stage["background"] == "transparent"
    assert stage["isolation"] == "isolate"
    assert "poster" not in layout.by_id("lesson-avatar-video")["attrs"]


def test_desktop_is_one_bright_scene_without_separate_board_or_presenter_cards():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    for selector in (".live-lesson", ".lesson-header"):
        background = resolve_scene_vars(css, css_rule(css, selector)["background"])
        assert_light_background({"background": background})
        red, green, blue = rgb_from_hex(background)
        assert red >= green >= blue, "The bright classroom paper should be warm, not cold blue"
    footer = rgb_from_hex(css_rule(css, ".lesson-footer")["background"])
    assert min(footer) >= 220 and sum(footer) / 3 >= 230
    assert footer[0] > footer[2], "Controls belong to the light wood-colored classroom edge"
    room = css_rule(css, ".lesson-rail")
    asset = "../assets/classroom/study-room-v1.png"
    assert room["background-image"] == f'url("{asset}")'
    assert room["background-repeat"] == "no-repeat"
    assert room["background-position"] == "center bottom"
    assert room["background-size"] == "cover"
    assert (ROOT / "frontend/css" / asset).resolve().is_file()
    # The bottom edge crops the actual room's wood desk, not a plain subtitle bar.
    edge = css_rule(css, ".lesson-content")["background"]
    assert f'url("{asset}")' in edge
    assert "center bottom / 100% auto no-repeat" in edge
    assert "linear-gradient" not in edge
    for selector in (".lesson-question", ".lesson-board", ".lesson-board-toolbar", ".lesson-teacher", ".lesson-presenter-stage"):
        rule = css_rule(css, selector)
        assert rule["background"] == "transparent"
        assert rule.get("border", "0") == "0"
        assert rule.get("border-radius", "0") == "0"
        assert rule.get("box-shadow", "none") == "none"


def test_desktop_presenter_sits_at_the_bottom_of_its_own_grid_column():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    content = css_rule(css, ".lesson-content")
    rail = css_rule(css, ".lesson-rail")
    teacher = css_rule(css, ".lesson-teacher")
    assert content["display"] == "grid"
    assert rail["display"] == "flex"
    assert rail["flex-direction"] == "column"
    assert rail["justify-content"] == "flex-end"
    assert content["grid-template-columns"] == "minmax(0,3fr) minmax(0,2fr)"
    assert teacher["height"] == "100%"
    assert teacher["max-height"] == "none"
    assert rail.get("position", "static") not in ("absolute", "fixed")
    assert teacher.get("position", "static") not in ("absolute", "fixed")


def test_presenter_caption_and_connection_status_overlay_the_video_without_consuming_rows():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    caption = css_rule(css, ".lesson-teacher-caption")
    state = css_rule(css, ".lesson-media-state")
    assert caption["position"] == state["position"] == "absolute"
    assert int(caption["z-index"]) >= 1
    assert int(state["z-index"]) >= 1
    assert caption["pointer-events"] == "none"
    assert_light_background(state)
    assert sum(rgb_from_hex(state["color"])) / 3 < 160


def test_ai_badge_and_media_state_remain_visible_when_repeated_presenter_copy_is_compact():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    compact_copy = css_rule(css, ".lesson-teacher-caption>div")
    assert compact_copy["position"] == "absolute"
    assert compact_copy["width"] == compact_copy["height"] == "1px"
    assert compact_copy["clip"] == "rect(0,0,0,0)"
    for selector in (".lesson-teacher-caption", ".lesson-ai-badge", ".lesson-media-state"):
        for rule in css_rules(css, selector):
            assert rule.get("display") != "none"
            assert rule.get("visibility") != "hidden"
            assert rule.get("opacity") != "0"
            assert "clip" not in rule
            assert "mask-image" not in rule
    assert_light_background(css_rule(css, ".lesson-ai-badge"))


def test_mobile_keeps_teacher_and_internal_scrolling_whiteboard_in_the_visible_scene():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    mobile = media_rules(css, "(max-width:760px)")
    stage = css_rule(mobile, ".lesson-presenter-stage")
    teacher = css_rule(mobile, ".lesson-teacher")
    content = css_rule(mobile, ".lesson-content")
    study = css_rule(mobile, ".lesson-study")
    paper = css_rule(mobile, ".lesson-paper")
    board = css_rule(mobile, ".lesson-board")
    rail = css_rule(mobile, ".lesson-rail")
    assert content["display"] == "flex"
    assert content["flex-direction"] == "column"
    assert content["overflow"] == "hidden"
    assert content["--lesson-mobile-presenter"] == "clamp(160px,22dvh,190px)"
    assert study["flex"] == "1 1 0"
    assert study["min-height"] == "0"
    assert board["flex"] == "1 1 0"
    assert board["min-height"] == "0"
    assert paper["min-height"] == "0"
    assert paper["max-height"] == "none"
    assert css_rule(css, ".lesson-paper")["overflow"] == "auto"
    assert stage["width"] == "100%"
    assert stage["height"] == teacher["height"] == "100%"
    assert stage["min-height"] == teacher["min-height"] == "0"
    assert rail["flex"] == "0 0 var(--lesson-mobile-presenter)"
    assert rail["height"] == "var(--lesson-mobile-presenter)"
    assert rail["min-height"] == "0"
    assert teacher.get("position", "static") not in ("absolute", "fixed")
    assert rail.get("position", "static") not in ("absolute", "fixed")
    assert "grid-template-columns" not in teacher
    assert "grid-column" not in css_rule(mobile, ".lesson-avatar-actions")
    smallest = media_rules(css, "(max-width:400px)")
    assert "grid-template-columns" not in smallest
    assert "height:148px" not in smallest
    ledge = css_rule(mobile, ".lesson-content::after")
    assert ledge["flex"] == "0 0 54px" and ledge["min-height"] == "54px"
    assert 'url("../assets/classroom/study-room-v1.png")' in ledge["background"]
    assert "linear-gradient" not in ledge["background"]
    assert int(study["order"]) < int(rail["order"]) < int(ledge["order"])


def test_status_keyboard_actions_and_privacy_panels_are_not_clipped_by_scene_styling():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    assert css_rule(css, ".live-lesson [hidden]")["display"] == "none!important"
    focus = css_rule(css, ".live-lesson :is(button,input,textarea,select,summary):focus-visible")
    assert "outline" in focus and focus["outline"] != "none"
    for selector in (".lesson-header", ".lesson-footer"):
        assert css_rule(css, selector)["flex-shrink"] == "0"
    assert css_rule(css, ".lesson-controls")["flex-wrap"] == "wrap"
    assert css_rule(css, "#lesson-status")["overflow"] == "auto"
    assert css_rule(css, ".lesson-paper")["overflow"] == "auto"
    subtitle = css_rule(css, ".lesson-subtitle")
    assert subtitle["position"] == "absolute"
    assert subtitle["width"] == subtitle["height"] == "1px"
    assert subtitle["clip"] == "rect(0,0,0,0)"
    assert subtitle["overflow"] == "hidden"
    panel = css_rule(css, ".lesson-extra-body")
    assert panel["overflow"] == "auto"
    assert int(panel["z-index"]) > int(css_rule(css, ".lesson-media-state")["z-index"])


def test_primary_actions_use_sage_green_with_white_text_and_a_darker_hover():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    primary = css_rule(css, ".live-lesson button.primary")
    hover = css_rule(css, ".live-lesson button.primary:hover:not(:disabled)")
    assert primary["color"] == hover["color"] == "#fff"
    assert primary["border-color"] == primary["background"]
    background = rgb_from_hex(resolve_scene_vars(css, primary["background"]))
    highlighted = rgb_from_hex(hover["background"])
    assert background[1] > max(background[0], background[2])
    assert highlighted[1] > max(highlighted[0], highlighted[2])
    assert all(after < before for after, before in zip(highlighted, background))


def test_phone_keeps_full_question_above_teacher_with_bounded_evidence_and_paper_scrolling():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    mobile = media_rules(css, "(max-width:760px)")
    study = css_rule(mobile, ".lesson-study")
    assert study["display"] == "flex"
    assert study["min-height"] == "0"
    assert int(study["order"]) < int(css_rule(mobile, ".lesson-rail")["order"])
    question = css_rule(mobile, ".lesson-pinned-question")
    evidence = css_rule(mobile, ".lesson-question")
    assert question["min-height"] == "0" and question["max-height"] == "35%"
    assert css_rule(css, ".lesson-pinned-question")["overflow"] == "auto"
    assert evidence["min-height"] == "0" and evidence["max-height"] == "40%"
    assert evidence["overflow"] == "auto"
    assert css_rule(css, ".lesson-pinned-question h2")["white-space"] == "pre-wrap"
    assert css_rule(css, ".lesson-paper")["overflow"] == "auto"


def test_synchronized_captions_are_a_separate_white_unboxed_scene_layer(layout):
    captions = layout.by_id("lesson-captions")
    assert captions["tag"] == "p"
    assert "hidden" in captions["attrs"]
    assert captions["attrs"]["aria-live"] == "off"
    assert layout.inside(captions, "lesson-content")
    assert not layout.inside(captions, "lesson-study")
    assert not layout.inside(captions, "lesson-rail")
    assert layout.by_id("lesson-subtitle")["attrs"]["aria-live"] == "polite"
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    caption = css_rule(css, ".lesson-captions")
    assert caption["position"] == "absolute"
    assert caption["color"] == "#fff"
    assert caption["font-size"] == "18px"
    assert caption["text-align"] == "center"
    assert caption["white-space"] == "pre-line"
    assert caption["pointer-events"] == "none"
    for rule in css_rules(css, ".lesson-captions"):
        assert rule.get("background", "none") == "none"
        assert rule.get("text-shadow", "none") == "none"
        assert rule.get("-webkit-text-stroke", "0") == "0"
        assert rule.get("border", "0") == "0"
    mobile = css_rule(media_rules(css, "(max-width:760px)"), ".lesson-captions")
    assert mobile["position"] == "absolute" and mobile["bottom"] == "0"
    assert mobile["left"] == mobile["right"] == "0"
    assert mobile["min-height"] == "54px"


def test_narrow_short_viewports_allow_dialog_and_open_settings_to_scroll_into_reach():
    css = (ROOT / "frontend/css/live-lesson.css").read_text(encoding="utf-8")
    compact = media_rules(css, "(max-width:760px) and (max-height:600px)")
    dialog = css_rule(compact, ".live-lesson[open]")
    assert dialog["overflow"] == "auto"
    assert dialog["display"] == "block"
    assert css_rule(compact, ".lesson-content")["overflow"] == "visible"
    assert css_rule(compact, ".lesson-extra-body")["position"] == "static"
    assert css_rule(compact, ".lesson-study")["min-height"] == "260px"
    assert css_rule(compact, ".lesson-paper")["max-height"] == "300px"
