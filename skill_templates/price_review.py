def classify_price(delta, significant_threshold, category):
    # 偏差分档按品类：大宗金属材料价格透明、波动小，档位最严；设备个性化配置多，档位最宽。
    # 对话里改的“价格阈值”是一般材料的显著偏差线；大宗金属材料与设备按下表。
    bands = {'大宗金属材料': (2, 5, 10), '一般材料': (3, 8, significant_threshold), '设备': (5, 10, 20)}
    consistent, basic, significant = bands.get(category, bands['一般材料'])
    deviation = abs(delta)
    if deviation <= consistent:
        return '一致'
    if deviation <= basic:
        return '基本一致'
    if deviation <= significant:
        return '偏差'
    return '显著偏差'
