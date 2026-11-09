from utils.homework_manager import HomeworkManager


class _Tracker:
    def add_practice(self, *args, **kwargs):
        pass


def test_targeted_homework_is_visible_and_submittable_only_to_targets(tmp_path):
    manager = HomeworkManager(str(tmp_path))
    homework = manager.create("定向补弱", ["Q001"], target="students:1,2")

    assert [item["id"] for item in manager.get_pending(1)["pending"]] == [homework["id"]]
    assert manager.get_pending(3)["pending"] == []
    assert manager.get_detail(homework["id"], student_id=3) is None
    assert manager.get_detail(homework["id"], student_id=1)["id"] == homework["id"]
    assert manager.submit(homework["id"], 3, {"Q001": "A"}, _Tracker()) is None

    result = manager.submit(homework["id"], 1, {"Q001": "A"}, _Tracker())
    assert result["total"] == 1
    stats = manager.list_all(total_students=50)[0]
    assert stats["total_students"] == 2
    assert stats["submitted"] == 1
