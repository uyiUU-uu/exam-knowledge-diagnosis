# -*- coding: utf-8 -*-
"""教务对接（integration）导出接口单元测试：模板/成绩/明细回传包"""
import csv
import io

import pytest

from api import server


def _read_csv(resp):
    """解析 CSV 下载响应（自动去 UTF-8 BOM）"""
    text = resp.body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_csv_download_has_bom_and_header():
    resp = server._csv_download("t.csv", ["a", "b"], [["1", "2"]])
    assert resp.media_type.startswith("text/csv")
    assert resp.body.startswith(b"\xef\xbb\xbf")          # UTF-8 BOM
    rows = _read_csv(resp)
    assert rows == [["a", "b"], ["1", "2"]]


def test_integration_template_columns():
    resp = server.integration_template()
    rows = _read_csv(resp)
    assert rows[0] == ["学号", "题号", "知识点", "对错"]
    assert len(rows) >= 2                                   # 含示例行


def test_records_export_roundtrip(dp, kg, monkeypatch):
    """明细回传包：列名与导入格式一致，行数与内存中记录数一致（无损往返）"""
    monkeypatch.setattr(server, "data_processor", dp, raising=False)
    monkeypatch.setattr(server, "kg", kg, raising=False)
    resp = server.integration_records_export()
    rows = _read_csv(resp)
    assert rows[0] == ["学号", "题号", "知识点", "对错"]
    assert len(rows) - 1 == len(dp.records)
    assert all(len(r) == 4 for r in rows[1:])


def test_records_export_filter_single_student(dp, kg, monkeypatch):
    monkeypatch.setattr(server, "data_processor", dp, raising=False)
    monkeypatch.setattr(server, "kg", kg, raising=False)
    resp = server.integration_records_export(student_id="S001")
    rows = _read_csv(resp)
    assert rows[0] == ["学号", "题号", "知识点", "对错"]
    assert all(r[0] == "1" for r in rows[1:])
    assert 0 < len(rows) - 1 < len(dp.records)


def test_records_export_unknown_student_404(dp, monkeypatch):
    monkeypatch.setattr(server, "data_processor", dp, raising=False)
    with pytest.raises(server.HTTPException) as exc:
        server.integration_records_export(student_id="S99999")
    assert exc.value.status_code == 404


def test_scores_export_fast_path(dp, kg, monkeypatch):
    """成绩汇总（不含掌握度，快路径）：每生一行，表头无掌握度列"""
    monkeypatch.setattr(server, "data_processor", dp, raising=False)
    monkeypatch.setattr(server, "kg", kg, raising=False)
    monkeypatch.setattr(server, "model", None, raising=False)
    resp = server.integration_scores_export(include_mastery=False)
    rows = _read_csv(resp)
    assert rows[0] == ["学号", "内部编号", "答题总数", "答对数", "正确率(%)"]
    assert len(rows) - 1 == len(dp.student_map)


def test_scores_use_the_same_threshold_precision_as_the_student_view(dp, kg):
    from api.routers.integration import scores_response

    class BoundaryModel:
        def get_student_mastery(self, _sid, kp_ids, _device):
            return [0.39999, 0.39991] + [0.5] * (len(kp_ids) - 2)

    rows = _read_csv(scores_response(dp, kg, BoundaryModel(), student_id="1"))
    assert rows[1][rows[0].index("模型估计薄弱知识点数")] == "1"
