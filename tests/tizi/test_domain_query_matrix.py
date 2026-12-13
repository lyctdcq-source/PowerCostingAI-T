"""50 条合成离线问答回归，覆盖路由、拒答与来源。不能作异院验收集。"""
import pytest

from tizi.api.chat_driver import _try_answer_with_domain_mcp_and_skills as ask


@pytest.mark.parametrize("number,topic", list(enumerate((
    "杆塔总基数", "亘长", "角钢塔", "钢管杆", "接地装置", "单重", "四腿", "基础本体混凝土",
    "地脚螺栓", "基础本体钢筋", "护壁混凝土", "地形比例", "防振锤", "导线设计长度",
    "OPGW", "土质", "三选一"), 1)))
def test_rule_explanation_is_not_a_run(number, topic):
    code = f"CHK-{number:02}"
    result = ask(f"解释 {code}，为什么拦截？")
    assert topic in result["answer"] and "尚无该项运行记录" in result["answer"]
    assert result["used_mcp"] == ["aux_rules_get"]
    assert result["trace"][0]["source"] == "tizi/pipeline.py"
    assert result["trace"][0]["args"] == {"chk_code": code}


@pytest.mark.parametrize("before,after,price,expected", [
    ("t","kg",100,0.1), ("kg","t",100,100000), ("m","km",100,100000),
    ("km","m",100,0.1), ("t","t",200,200), ("kg","kg",300,300)])
@pytest.mark.parametrize("reverse", [True,False])
def test_tax_conversion(before, after, price, expected, reverse):
    if reverse:
        question = f"含税 {price*113//100} 元/{before} 转不含税 元/{after} 税率13%"
    else:
        question = f"除税 {price} 元/{before} 按13%转含税 元/{after}"
        expected = round(expected*1.13, 4)
    result = ask(question)
    assert f"换算结果：{float(expected)} 元/{after}" in result["answer"]
    assert result["trace"][0]["source"] == "输入单价"


@pytest.mark.parametrize("question,expected,tool,scope", [
    ("CHK-99", "依据未取得", "aux_rules_get", {}),
    ("查单重", "补充材料", None, {}),
    ("查定额", "请明确", None, {}),
    ("损耗率", "请明确", None, {}),
    ("查定额 水泥", "请明确", None, {"region":"混合"}),
    ("查定额 不存在的材料ZZ99", "无匹配", "quota_lookup_base_price", {}),
    ("不存在的ZZ99损耗率", "无匹配", "quota_lookup_loss_rate", {}),
    ("架空线路 导线的施工损耗率是多少？", "「导线」", "quota_lookup_loss_rate", {}),
    ("导线损耗率", "导线", "quota_lookup_loss_rate", {}),
    ("导线定额基价", "「导线」", "quota_lookup_base_price", {}),
    ("单重 未知代号", "不能合计", "kg_calc_unit_weight", {}),
    ("铜母线 TMY-50×5 100 m 单重", "222.25", "kg_calc_unit_weight", {}),
    ("铜母线 TMY-50×5 1 km 单重", "2222.5", "kg_calc_unit_weight", {}),
    ("云南2021永久占地", "仅供参考", "aux_rules_get", {}),
    ("永久占地", "请明确项目地区", None, {}),
    ("临时占地", "未套用云南", None, {"province":"广东"}),
    ("云南2021征地清理费", "未套用云南", None, {"region":"混合"}),
    ("含税 5650 转除税", "缺少有效税率", "price_calc_comparable", {}),
    ("含税 113 转除税 元/kg", "缺少原单价单位", None, {}),
    ("含税 113 元/t 转除税 元/m 税率13%", "拦截", "price_calc_comparable", {}),
    ("检索未挂载的规范全文第十条", None, None, {}),
])
def test_lookup_and_abstention(question, expected, tool, scope):
    result = ask(question, scope)
    if expected is None:
        assert result is None  # 未支持全文检索，快捷工具不可伪造条文。
        return
    assert expected in result["answer"]
    assert result["used_mcp"] == ([tool] if tool else [])
    if tool and result["trace"][0]["status"] == "done":
        assert result["trace"][0]["source"]
