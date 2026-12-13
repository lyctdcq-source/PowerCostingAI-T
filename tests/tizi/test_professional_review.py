"""九表扩展技能与只读工具行为约束。"""
from copy import deepcopy
import pytest
from tizi.mcp.domain_server import DomainMcpServer
from tizi.skills.loader import build_skill_context_for_prompt


def call(tool, **args):
    result = DomainMcpServer().call_tool(tool, args)
    assert result["provenance"]["destination"] == "reference_only"
    assert "confirmed" not in str(result.get("status"))
    return result


def test_reading_consensus_requires_source_unit_and_geometry():
    read = dict(value="3.90", unit="m³", engine="rapid", model="pp3", page=1,
                document="a", bbox=[0, 0, 40, 20], field="body")
    def vote(**changes):
        return call("ocr_cross_verify", readings=[read, {**read, "engine":"paddle", **changes}])["status"]
    assert vote() == "same_model"
    assert vote(model="pp5", value="3.9") == "agreement_pending"
    assert vote(model="pp5", value="3.8") == "conflict"
    assert vote(model="pp5", unit="m²") == "conflict"
    assert vote(model="pp5", unit="") == "insufficient"
    assert vote(model="pp5", bbox=[90, 20, 120, 50]) == "unaligned"
    assert vote(model="pp5", document="b") == "unaligned"
    assert vote(model="pp5", bbox=None) == "insufficient"


def test_exact_variant_and_tower_lookup():
    f = dict(project="P", model="WK1055(4.9)", source="D1", value=4.1)
    def variant(model):
        return call("foundation_variant_lookup", target=f, rows=[{**f,"model":model}])["status"]
    assert variant("WK1055（4.9）") == "candidate"
    assert variant("WK1055") == "base_only"
    assert variant("WK1055(5.0)") == "missing"
    assert variant("WZ1055") == "missing"
    t = dict(project="P", model="Z1", height=24, legs="A", source="D2", weight_t=12.2)
    assert call("tower_weight_lookup", target=t, rows=[t])["found"]
    for key,value in [("height",26), ("legs","B"), ("project","Q"), ("source",""), ("weight_t",0)]:
        assert not call("tower_weight_lookup", target=t, rows=[{**t,key:value}])["found"]
    assert call("tower_weight_lookup", target=t, rows=[t,{**t,"weight_t":13}])["status"] == "conflict"


def test_materials_and_incomplete_closure():
    row = dict(project="P", name="地线", spec="GJ-50", unit="kg", basis="净量")
    assert call("material_spec_match",target=row,rows=[row])["found"]
    for key,value in [("spec","GJ-500"), ("basis","含损耗"), ("unit","m"), ("project","Q")]:
        assert not call("material_spec_match",target=row,rows=[{**row,key:value}])["found"]
    items = [{"value":1, "unit":"t"}, {"value":500, "unit":"kg"}]
    def check(parts):
        return call("quantity_reconcile", parts=parts, unit="kg", expected=1500, required=2)
    assert check(items)["status"] == "balanced_reference"
    assert check(items[:1])["status"] == "incomplete"
    assert check(items+items)["status"] == "incomplete"
    assert check([items[0],dict(value=500,unit="m")])["status"] == "unit_mismatch"


def test_evidence_revision_parse():
    block = dict(text="塔号\t型号\nNA1\tZ1", page=1, document="A", bbox=[0,0,20,30])
    result = call("document_parse_structured",blocks=[block])
    assert result["tables"][0]["rows"][1] == ["NA1","Z1"]
    assert call("drawing_evidence_search", query="NA1", blocks=[block])["hits"][0]["page"] == 1
    assert not call("drawing_evidence_search",query="NA1",blocks=[{**block,"text":"NA11"}])["found"]
    drawing = dict(number="T-01", project="P", revision="A")
    res = call("drawing_revision_check", drawings=[drawing,{**drawing,"revision":"B"}])
    assert res["status"] == "conflict"
    assert call("drawing_revision_check", drawings=[drawing,{**drawing,"project":"Q","revision":"B"}])["status"] != "conflict"


@pytest.mark.parametrize("query,skill", [
    ("图纸版本", "drawing-classifier"), ("多源互证", "cross-source-reconcile"),
    ("塔重匹配", "tower-weight"), ("埋深变体", "foundation-variant"),
    ("清册对账", "material-reconcile"), ("串组换算", "string-assembly"),
    ("地质分层", "geological-survey"), ("余缆", "cable-design")])
def test_specific_skills(query, skill):
    assert build_skill_context_for_prompt(query)["matched_skill_ids"][0] == "power-"+skill


def test_nine_review_does_not_write_or_invent():
    from tizi.skills.professional import review_project
    from tizi.store import ProjectTiziStore
    from tizi.mcp import get_mcp_bridge
    s = ProjectTiziStore()
    s.set_sheet("基础库",[{"row_id":"1","out":{"基础型号":"WK1055(5.0)"},"prov":{}}])
    original = deepcopy(s.to_dict())
    result = review_project(s, [], [], get_mcp_bridge())
    assert result["sheets"]["基础库"]["missing_models"] == ["WK1055(5.0)"]
    assert result["calls"]["foundation_variant_lookup"]["success"] >= 1
    assert original == s.to_dict()
    assert not review_project(s, [], [], None)["calls"]


def test_local_review_filters_inputs(tmp_path):
    from tizi.skills.local_readers import select_cells
    ev = dict(file="a.pdf", page=1, bbox=[1,2,10,20], source_field="concrete_m3",
              raw_text="4.1", engine="rapid_onnx_grid", unit="m³")
    row = {"out":{"基础型号":"WK1490"}, "prov":{"基础.砼量(m³)":{"evidences":[ev,ev]}}}
    assert not select_cells([row], tmp_path)
    (tmp_path/"a.pdf").touch()
    assert len(select_cells([row], tmp_path)) == 1
    ev["file"] = "../a.pdf"
    assert not select_cells([row], tmp_path)


def test_ocr_result_replay_and_review_event(tmp_path):
    from tizi.skills.professional import run_review
    from tizi.store import ProjectTiziStore
    from tizi.mcp import get_mcp_bridge
    from types import SimpleNamespace
    from tizi.harness.workspace import TiziWorkspace
    events = []
    ctx = SimpleNamespace(workspace=TiziWorkspace(tmp_path), pipeline=SimpleNamespace(data_root=None),
                          emit=lambda event,**kw: events.append((event,kw)))
    store = ProjectTiziStore()
    store.set_sheet("基础库",[{"row_id":"1","out":{"基础型号":"WK1055"},"prov":{}}])
    result = run_review(ctx,store,[],{},1,get_mcp_bridge())
    assert result["sheets"]["基础库"]["missing_models"] == ["WK1055"]
    assert ctx.workspace.read_json("06_constraints/professional_round_1.json")["destination"] == "reference_only"
    assert any("WK1055" in e.get("text","") for _,e in events)

def test_second_review_separates_variant_markdown_and_ambiguous_models():
    block = dict(text="WK1055（4.9）")
    assert not call("drawing_evidence_search", query="WK1055", blocks=[block])["found"]
    assert call("drawing_evidence_search", query="WK1055(4.9)", blocks=[block])["found"]
    b = dict(text="|A|B|C|\n||2||")
    assert call("document_parse_structured", blocks=[b])["tables"][0]["rows"][1] == ["","2",""]
    read = dict(document="A",page=1,bbox=[0,0,2,4],engine="rapid",model="PP-OCRv5_mobile_rec",
                field="body",unit="m³",value="1.2")
    assert call("ocr_cross_verify",readings=[read,dict(read,model="pp_ocrv5-mobile-rec")])["status"]=="same_model"


def test_second_review_opgw_and_non_project_weights():
    from tizi.skills.professional import review_project
    from tizi.store import ProjectTiziStore
    from tizi.mcp import get_mcp_bridge
    store = ProjectTiziStore()
    store.set_sheet("光缆设备材料表", [dict(project_id="P",row_id=str(i),
                    out={"材料名称":name,"规格型号":"48芯","单位":"km"})
                    for i,name in enumerate(["OPGW-48","导引光缆OPGW-48"])])
    store.set_sheet("基础库",[dict(project_id="P",out={"基础型号":"A"})],
                    meta={"detail_parse":{"grid_events":[dict(project_id="Q",model="A",file="a",status="ocr_pending")]}})
    result = review_project(store,[],[],get_mcp_bridge())
    assert [i["row_id"] for i in result["findings"] if i["code"]=="CHK-15"]==["0"]
    assert not result["calls"]["foundation_variant_lookup"]["results"].get("candidate")

def test_cad_title_revision_and_replay_model(monkeypatch):
    from tizi.skills.local_readers import paired
    from tizi.skills.professional import review_project
    from tizi.mcp import get_mcp_bridge
    from tizi.store import ProjectTiziStore
    monkeypatch.delenv("TIZI_RAPID_MODEL_ID",raising=False)
    cell = dict(document="A",page=1,bbox=[1,1,5,5],field="concrete_header",raw="混凝(m²)",
                unit="",model="ch_PP-OCRv3_rec")
    pair = paired(cell,"混凝土(m³)",0.9)
    assert pair[0]["model"] == cell["model"]
    assert call("ocr_cross_verify", readings=pair)["status"]=="conflict"
    files = [dict(titleblock=dict(project_name="工程1",drawing_no="T1",revision=v)) for v in ("1","2")]
    result = review_project(ProjectTiziStore(),[],files,get_mcp_bridge())
    assert result["sheets"]["基本信息"]["revision_conflicts"]


def test_independent_local_failure_does_not_abort(tmp_path, monkeypatch):
    from tizi.skills.professional import run_review
    from tizi.store import ProjectTiziStore
    from tizi.mcp import get_mcp_bridge
    from types import SimpleNamespace
    from tizi.harness.workspace import TiziWorkspace
    ctx = SimpleNamespace(workspace=TiziWorkspace(tmp_path), pipeline=SimpleNamespace(data_root=tmp_path),
                          emit=lambda *a,**kw:None)
    monkeypatch.setenv("TIZI_PRO_REVIEW","1")
    def fail(*args):
        raise RuntimeError("private-path")
    monkeypatch.setattr("tizi.skills.local_readers.read_note",fail)
    store = ProjectTiziStore()
    res = run_review(ctx,store,[],{},0,get_mcp_bridge())
    assert res["readers"]["mineru"] == {"status":"error","reason":"RuntimeError"}
    assert "private-path" not in str(res)
    assert run_review(ctx,store,[],{},1,get_mcp_bridge())["readers"]["mineru"]["status"]=="skipped"

def test_local_reader_decodes_one_page_and_keeps_input_order(tmp_path,monkeypatch):
    import pymupdf
    from tizi.skills import local_readers
    with pymupdf.open() as doc:
        page=doc.new_page()
        page.insert_text((25,30),"11.00")
        page.insert_text((25,60),"42.01")
        doc.save(tmp_path/"a.pdf")
    def invoke(kind,folder,count):
        assert kind=="paddle" and count==2
        assert all((folder/f"{i}.png").stat().st_size for i in range(count))
        return [["11.00",.9],["42.01",.93]]
    monkeypatch.setattr(local_readers,"invoke",invoke)
    cells = [dict(document="a.pdf",page=1,field="hrb400_kg",bbox=[20,y,80,y+20],
                  raw=raw,unit="kg",model="m1") for y,raw in [(15,"11.00"),(45,"42.01")]]
    results = local_readers.reread(cells,tmp_path)
    assert len(results)==2 and all(a["raw"]==b["raw"] for a,b in results)
    assert not any(tmp_path.glob("*.png"))

def test_real_n4_writes_review_artifact(tmp_path,monkeypatch):
    from tizi.nodes import NodeContext
    from tizi.nodes.n4_validate import make_n4_validate
    from tizi.harness.workspace import TiziWorkspace
    from tizi.store import ProjectTiziStore
    monkeypatch.delenv("TIZI_PRO_REVIEW", raising=False)
    store=ProjectTiziStore()
    store.set_sheet("基础库",[dict(row_id="F1",out={"基础型号":"WK1055"})])
    ctx=NodeContext(workspace=TiziWorkspace(tmp_path),folder=str(tmp_path),store=store)
    state=make_n4_validate(ctx)({})
    assert state["current_node"]=="n4_validate"
    report=ctx.workspace.read_json("06_constraints/professional_round_0.json")
    assert report["calls"]["foundation_variant_lookup"]["results"]=={"missing":1}
    assert report["readers"]["paddle"]["status"]=="skipped"
    assert set(report["sheets"])==set(store.sheets)

def test_alias_does_not_masquerade_as_equal_model():
    from tizi.extractors.foundation import build_foundation_library_rows
    from tizi.skills.professional import review_project
    from tizi.store import ProjectTiziStore
    spec = dict(model="GZZ24168",alias_of="GZ24168",concrete_m3=76,hrb400_kg=3600,
                hpb300_kg=430,rel="GZ24168基础结构图.pdf",page=1,bbox=[1,2,3,4])
    rows,_ = build_foundation_library_rows(unique_models=["GZZ24168(12.0)"],detail_specs={"GZZ24168":spec})
    p=rows[0]["prov"]["基础.砼量(m³)"]
    assert p["status"]=="pending" and "GZ24168" in p["note"] and "插值核填" not in p["note"]
    store=ProjectTiziStore()
    store.set_sheet("基础库",rows)
    result=review_project(store,[],[],None)
    assert "GZ24168" in result["findings"][0]["reason"]

def test_no_raster_wall_rounding_or_interpolation():
    from tizi.extractors.foundation import _lookup_wall_section_for_height
    row = dict(engine="rapid_onnx_grid",body_m3_per_m=1.5,excav_m3_per_m=.7)
    table = {1.:row,2.:row}
    assert _lookup_wall_section_for_height(table,1.)[0]==.7
    for height in (1.01,1.5):
        assert _lookup_wall_section_for_height(table,height)[2] is None


def test_conflicting_scan_sections_not_first_wins(monkeypatch):
    from tizi.extractors import foundation_detail as fd, aux_raster
    from tizi.ocr_structured import StructuredOcrRouter
    monkeypatch.setattr(fd.ocr_layout,"available",lambda:False)
    monkeypatch.setattr(StructuredOcrRouter,"foundation_grid_recognizer",lambda self:lambda:None)
    def section(path,reader):
        return dict(engine="rapid_onnx_grid",body_m3_per_m=float(path),excav_m3_per_m=.5)
    monkeypatch.setattr(aux_raster,"wall",lambda p,r:{1.5:section(p,r)})
    monkeypatch.setattr(aux_raster,"ditch",section)
    result=fd.parse_aux_section_unit_volumes(["1","2"],["1","2"])
    assert not result["retaining_wall"]["by_height"]
    assert result["drainage_ditch"]["default"] is None
    assert len(result["scan_errors"])==2
