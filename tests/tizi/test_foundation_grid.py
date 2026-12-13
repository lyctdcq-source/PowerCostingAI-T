"""基础详图汇总区单元格与数值防错。"""
import pytest

from tizi.extractors.foundation_grid import decode_summary, GridConflict


def sample():
    return [["汇总", "混凝土(m³)", "钢材(kg)"],
            ["桩体", "C30", "12.15", "HRB400", "708.12"],
            ["", "", "", "HPB300", "85.56"],
            ["", "", "", "其他钢材", "6.32"],
            ["合计", "12.15", "800.00"]]


def decode(rows, exps=()):
    boxes = [[[c*20, r*10, c*20+18, r*10+9] for c in range(len(row))] for r,row in enumerate(rows)]
    return decode_summary(rows, boxes, exps)


def test_pile_merge_has_source_for_every_component():
    result = decode(sample())
    assert result["hrb400_kg"] == 708.12
    assert result["hpb300_kg"] == 85.56 and result["other_steel_kg"] == 6.32
    assert result["field_sources"]["other_steel_kg"]["bbox"] == [80, 30, 98, 39]
    assert result["concrete_m3"] == 12.15
    assert result["field_sources"]["concrete_m3"]["cell_ref"]["row"] == 1


@pytest.mark.parametrize("row,col,replacement", [
    (0,1,"混凝土(m²)"), (0,2,"钢材(t)"), (1,2,"12.1.5"), (1,2,"-12.15"),
    (2,3,"HRB400"), (1,3,"HRB500"), (2,4,""), (3,4,"钢6.32"),
    (4,2,"810.00"), (4,1,"13.15"), (1,1,"C2S"),
])
def test_reject_unsafe_summary(row,col,replacement):
    rows = sample()
    rows[row][col] = replacement
    with pytest.raises(GridConflict):
        decode(rows)


def test_conflicting_unit_recrops_and_merged_cushion():
    rows = sample()
    rows[0][1] = "混凝(m²)"
    with pytest.raises(GridConflict):
        decode(rows, ["3", "2"])
    rows[1][0] = "基础"
    rows[2][:3] = ["垫层","铺石加浇C15","是.27"]
    rows.pop(3)
    rows[-1] = ["合计","15.42","793.68"]
    result = decode(rows, ["3","3"])
    assert result["cushion_unreadable"] and result["cushion_concrete_m3"] is None
    assert result["unit_readings"] == ["混凝(m²)", "3", "3"]
    rows[2][2] = "0.00"
    with pytest.raises(GridConflict):
        decode(rows)


def _run_pdf(tmp_path, monkeypatch, conflict=False):
    import pymupdf
    from tizi.extractors import foundation_detail as detail
    from tizi.extractors import foundation_grid as grid

    path = tmp_path / "WK1490基础施工图.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    monkeypatch.setattr(detail, "detect_adaptive_table_bbox", lambda *a, **kw: ((0, 0, 200, 120), []))
    monkeypatch.setattr(detail, "extract_notes_box_text", lambda *a, **kw: ("", []))
    monkeypatch.setattr(detail.ocr_layout, "available", lambda: False)

    class Router:
        def foundation_grid_recognizer(self):
            return lambda crops: None

        def parse_pdf_page(self, *args, **kwargs):
            pytest.fail("已识别的汇总区不能再降级猜测")

    def read(*args):
        if conflict:
            raise GridConflict("钢材不闭合")
        rows = sample()
        lines = [dict(text=t, x0=j*20, y0=i*10, x1=j*20+18, y1=i*10+9)
                 for i,row in enumerate(rows) for j,t in enumerate(row) if t]
        return decode(rows), lines

    monkeypatch.setattr(grid, "read_grid", read)
    events, progress = [], []
    result = detail.parse_foundation_detail_pdfs(
        [{"path": str(path), "rel": path.name}], ocr_router=Router(), grid_events=events,
        progress_cb=lambda *args: progress.append(args))
    assert progress == [(1, 1, "WK1490")]
    return result, events


def test_grid_pipeline_preserves_measurements_and_pending(tmp_path, monkeypatch):
    from tizi.extractors.foundation import build_foundation_library_rows

    specs, events = _run_pdf(tmp_path, monkeypatch)
    assert events[0]["status"] == "ocr_pending"
    spec = specs["WK1490"]
    assert spec["hpb300_orig_kg"] == 85.56
    assert spec["hpb300_kg"] == 91.88
    assert spec["quad_verified"] and not spec["verified"]
    rows, _ = build_foundation_library_rows(unique_models=["WK1490", "WK1490(8.5)"], detail_specs=specs)
    for row in rows:
        exact = row["out"]["基础型号"] == "WK1490"
        hpb = "基础钢筋量（kg）.HPB300"
        assert row["out"][hpb] == 91.88
        assert row["prov"]["基础型号"]["status"] == "pending"
        assert row["prov"]["基础类型"]["status"] == "pending"
        for key in ("混凝土标号", "基础.砼量(m³)", hpb):
            assert row["prov"][key]["status"] == ("ocr_pending" if exact else "pending")
        evs = row["prov"][hpb]["evidences"]
        assert [e["raw_value"] for e in evs[:2]] == [85.56, 6.32]
        assert row["prov"]["基础.砼量(m³)"]["evidences"][0]["unit_readings"] == ["混凝土(m³)"]


def test_grid_conflict_has_diagnostic_and_no_guess(tmp_path, monkeypatch):
    specs, events = _run_pdf(tmp_path, monkeypatch, conflict=True)
    assert not specs and events[0]["reason"] == "钢材不闭合"


@pytest.mark.parametrize("preference,enabled", [("winrt_only", True), ("auto", False), ("pp_structure_v3", True)])
def test_grid_respects_router_switch(preference, enabled, monkeypatch):
    from tizi.ocr_structured import StructuredOcrRouter
    router = StructuredOcrRouter(rules_cfg={"integrations": {"enable_rapid_onnx": enabled}},
                                 preferred_engine=preference)
    monkeypatch.setattr(router, "_get_inproc_rapid_ocr", lambda: pytest.fail("不应加载本机模型"))
    assert router.foundation_grid_recognizer() is None


def test_conflict_invalidates_old_values_and_respects_human(tmp_path, monkeypatch):
    from tizi.job import TiziJob
    from tizi.extractors import foundation_detail

    job = TiziJob(tmp_path / "job")
    job._ensure_defaults()
    job.pipe = job._new_pipeline()
    job.signoff_note = job.pipe.store.signoff_note = "old"
    path = tmp_path / "WK1490.pdf"
    path.touch()
    job.pipe.aux_sources = {"fdn_details": [{"path": str(path), "name": path.name}]}
    old = {"基础型号": "WK1490", "基础.砼量(m³)": 4, "基础钢筋量（kg）.HRB400": 32}
    job.pipe.store.set_sheet("基础库", [{"row_id":"WK1490", "out":old,
        "prov":{"基础钢筋量（kg）.HRB400":{"method":"manual"}}}])

    def fake(files, grid_events, **kwargs):
        grid_events.append({"model":"WK1490", "status":"conflict", "reason":"单位不明"})
        return {}

    monkeypatch.setattr(foundation_detail, "parse_foundation_detail_pdfs", fake)
    result = job.parse_foundation_lib_details()
    row = job.pipe.store.get_sheet("基础库")["rows"][0]
    assert result["detail_parse"]["grid_conflicts"] == 1
    assert row["out"]["基础.砼量(m³)"] is None
    assert row["prov"]["基础.砼量(m³)"]["status"] == "conflict"
    assert row["out"]["基础钢筋量（kg）.HRB400"] == 32
    assert not job.signoff_note


def test_partial_tower_not_counted_and_steel_rounds_after_sum(tmp_path):
    from tizi.job import TiziJob
    from tizi.extractors.foundation import recalc_foundation_links

    job = TiziJob(tmp_path / "job")
    job._ensure_defaults()
    pipe = job._new_pipeline()
    rows = [{"out": {"杆塔号": str(n), **{f"基础型号.{leg}腿":"WK1490" for leg in legs}}, "prov":{}}
            for n, legs in enumerate(["ABCD", "ABC"])]
    pipe.store.set_sheet("基础明细表", rows)
    pipe.store.set_sheet("基础库", [{"out": {"基础型号":"WK1490", "基础.砼量(m³)": 2,
                         "基础钢筋量（kg）.HRB400": 123.04, "基础钢筋量（kg）.HPB300": 22}, "prov":{}}])
    pipe.store.set_sheet("结构设备材料表", [], meta={"rebar_body_t":0.58, "concrete_body_m3":8})
    recalc_foundation_links(pipe.store)
    assert rows[0]["out"]["基础总钢筋(参考kg)"] == 580.2
    assert rows[1]["out"]["基础总钢筋(参考kg)"] is None
    checks = {c["code"]: c for c in pipe.recompute_workbook_checks()}
    for code in ("CHK-08","CHK-10"):
        assert checks[code]["coverage"] == .5


def test_same_filename_new_template_and_no_overwrite(tmp_path):
    import openpyxl
    from tizi.template_writer import _load_template_wb, export_single_workbook
    path = tmp_path / "source.xlsx"
    for val in ("one", "new template"):
        wb = openpyxl.Workbook()
        wb.active["A1"] = val
        wb.save(path)
        assert _load_template_wb(path).active["A1"].value == val
    with pytest.raises(ValueError, match="原始提资模板"):
        export_single_workbook(None, [], tmp_path, filename=path.name, template_path=path, audit_mode=False)


def test_missing_sheet_and_template_demo_handling(tmp_path):
    import openpyxl
    from tizi.template_writer import DEFAULT_TEMPLATE_PATH, _fill_basic_sheet_inplace, export_single_workbook
    wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, keep_links=False)
    sheet = wb["基本信息"]
    sheet["A4"] = "样例工程"
    sheet["Z5"] = 15
    _fill_basic_sheet_inplace(sheet, {"rows":[]})
    assert sheet["A4"].value is None and sheet["Z5"].value is None
    del wb["串型汇总表"]
    tpl = tmp_path/"bad.xlsx"
    wb.save(tpl)
    with pytest.raises(ValueError, match="串型汇总表"):
        export_single_workbook(None, [], tmp_path, template_path=tpl, audit_mode=False)
