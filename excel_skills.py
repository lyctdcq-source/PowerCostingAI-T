"""Application Excel skills: native-free reading, paged viewing, copy editing, and safety guards."""
import datetime
import json
import math
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional
import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Font, PatternFill

DEFAULT_PROTECTED_TEMPLATES: tuple[str, ...] = (
    'line_tizi_template.xlsx',
    'tizi_audit_report_template.docx',
)

# 高危公式/外链/DDE 注入黑名单（借鉴 excel-mcp-server 契约）
_DANGEROUS_FORMULA_FUNCS_RE = re.compile(
    r'(?<![A-Za-z0-9_.])('
    r'WEBSERVICE|HYPERLINK|INDIRECT|CALL|REGISTER\.ID|EXEC|SQL\.REQUEST|RTD|'
    r'FILTERXML|ENCODEURL|CUBEVALUE|CUBEMEMBER|DDE|SYSTEM|SHELL|CMD|POWERSHELL|MSHTA'
    r')\s*\(',
    re.IGNORECASE,
)
_DDE_PIPE_RE = re.compile(
    r'^\s*[=+\-@]?\s*(?:cmd|powershell|pwsh|mshta|wscript|cscript|rundll32|regsvr32|bash|sh|msexcel|dde)\b.*\|'
    r'|\|\s*[\'"/!]',
    re.IGNORECASE,
)
_EXTERNAL_REF_RE = re.compile(
    r'(\[[^\[\]]+\])'
    r'|(https?://|ftp://|file://)'
    r'|([A-Za-z]:\\)'
    r'|(\\\\[^\s\\]+\\[^\s\\]+)',
    re.IGNORECASE,
)


def validate_formula_safe(formula: Any) -> tuple[bool, str]:
    """校验 Excel 公式安全性，拦截 DDE/CMD、WEBSERVICE、HYPERLINK 外链、外部工作簿引用等高危公式。"""
    if formula is None:
        return True, ''
    text = str(formula).strip()
    if not text:
        return True, ''
    # 兼容以 =、+=、-=、@= 开头触发 Excel 计算引擎的负载
    is_formula_like = text.startswith('=') or (len(text) >= 2 and text[0] in ('+', '-', '@') and text[1] == '=')
    if not is_formula_like:
        # 即使未以 '=' 开头，若显式包含 DDE 管道触发符如 +CMD|'/C calc'!A0 也拦截
        if re.match(r'^\s*[+\-@]\s*(?:cmd|powershell|mshta|wscript|cscript|rundll32|regsvr32|exec|dde)\s*\|', text, re.IGNORECASE):
            return False, '检测到 DDE/命令行注入高危公式负载'
        return True, ''

    if _DDE_PIPE_RE.search(text):
        return False, '检测到 DDE 或系统命令执行注入（如 =CMD| / 管道调用），已拒绝写入'
    m_fn = _DANGEROUS_FORMULA_FUNCS_RE.search(text)
    if m_fn:
        fn_name = m_fn.group(1).upper()
        return False, f'禁止使用高危或外部断链函数 {fn_name}()'
    m_ext = _EXTERNAL_REF_RE.search(text)
    if m_ext:
        return False, f'禁止在公式中引用外部工作簿/盘符路径或网络外链：{m_ext.group(0)[:48]}'
    return True, ''


def validate_sandbox_path(path: str | Path, allowed_dirs: Iterable[str | Path]) -> Path:
    """路径沙箱边界校验：解析真实路径并严防 .. / 符号链接穿越至允许目录之外。"""
    raw = str(path or '').strip()
    if not raw:
        raise ValueError('路径不能为空')
    roots = [Path(d).resolve() for d in allowed_dirs if str(d or '').strip()]
    if not roots:
        raise ValueError('未配置允许的沙箱目录白名单')
    target = Path(raw).resolve()
    for root in roots:
        try:
            if target == root or target.is_relative_to(root):
                return target
        except AttributeError:
            if str(target).lower().startswith(str(root).lower().rstrip('\\/') + '\\') or target == root:
                return target
    raise ValueError(f'路径越权：目标路径超出允许沙箱目录范围（{Path(raw).name}）')


def check_protected_template(
    path: str | Path,
    protect_templates: tuple[str, ...] = DEFAULT_PROTECTED_TEMPLATES,
) -> None:
    """院标母版只读保护校验：严禁覆盖受保护母版文件或 tizi/defaults/templates 目录内文件。"""
    p = Path(path)
    lower_name = p.name.lower()
    protected_set = {t.lower() for t in (protect_templates or ())}
    if lower_name in protected_set:
        raise ValueError(f'母版只读保护：禁止直接覆写受保护院标母版文件（{p.name}）')
    norm_parts = [part.lower() for part in p.resolve().parts]
    for i in range(len(norm_parts) - 2):
        if norm_parts[i] == 'tizi' and norm_parts[i + 1] == 'defaults' and norm_parts[i + 2] == 'templates':
            raise ValueError(f'母版只读保护：禁止写入内置模板目录（{p.name}）')


def inspect_workbook_metadata(
    path: str | Path,
    allowed_dirs: Optional[Iterable[str | Path]] = None,
    protect_templates: tuple[str, ...] = DEFAULT_PROTECTED_TEMPLATES,
) -> dict[str, Any]:
    """只读探查工作簿元数据：返回工作表列表、行列规模、合并区域数、公式掩码与数据验证区。"""
    target = validate_sandbox_path(path, allowed_dirs) if allowed_dirs is not None else Path(path).resolve()
    if not target.is_file():
        raise ValueError(f'工作簿文件不存在：{target.name}')

    lower_name = target.name.lower()
    is_protected_tpl = lower_name in {t.lower() for t in (protect_templates or ())}
    ext = target.suffix.lower()
    sheets_meta: list[dict[str, Any]] = []
    total_merged = 0
    total_formulas = 0
    total_dvs = 0

    if ext == '.xls':
        import xlrd
        book = xlrd.open_workbook(str(target), formatting_info=True)
        try:
            for s in book.sheets():
                merges = [f'R{a + 1}C{c + 1}:R{b}C{d}' for a, b, c, d in s.merged_cells]
                total_merged += len(merges)
                sheets_meta.append({
                    'name': s.name,
                    'max_row': s.nrows,
                    'max_col': s.ncols,
                    'rows': s.nrows,
                    'columns': s.ncols,
                    'merged_ranges': merges,
                    'merged_count': len(merges),
                    'formula_cells': [],
                    'formula_count': 0,
                    'data_validations': [],
                    'data_validation_count': 0,
                    'protected': False,
                })
        finally:
            book.release_resources()
    else:
        book = openpyxl.load_workbook(target, data_only=False)
        try:
            for ws in book.worksheets:
                merges = [str(rng) for rng in ws.merged_cells.ranges]
                formula_cells: list[str] = []
                for row in ws.iter_rows():
                    for cell in row:
                        if cell.data_type == 'f' or (isinstance(cell.value, str) and cell.value.startswith('=')):
                            formula_cells.append(cell.coordinate)
                dvs: list[dict[str, Any]] = []
                if ws.data_validations is not None:
                    for dv in ws.data_validations.dataValidation:
                        dvs.append({
                            'sqref': str(dv.sqref),
                            'type': str(dv.type or ''),
                            'formula1': str(dv.formula1 or ''),
                        })
                total_merged += len(merges)
                total_formulas += len(formula_cells)
                total_dvs += len(dvs)
                sheets_meta.append({
                    'name': ws.title,
                    'max_row': int(ws.max_row or 0),
                    'max_col': int(ws.max_column or 0),
                    'rows': int(ws.max_row or 0),
                    'columns': int(ws.max_column or 0),
                    'merged_ranges': merges,
                    'merged_count': len(merges),
                    'formula_cells': formula_cells,
                    'formula_count': len(formula_cells),
                    'data_validations': dvs,
                    'data_validation_count': len(dvs),
                    'protected': bool(ws.protection.sheet),
                })
        finally:
            book.close()

    return {
        'path': str(target),
        'file_name': target.name,
        'is_protected_template': is_protected_tpl,
        'sheet_count': len(sheets_meta),
        'total_merged_ranges': total_merged,
        'total_formulas': total_formulas,
        'total_data_validations': total_dvs,
        'sheets': sheets_meta,
    }


def describe_workbook_safe(
    path: str | Path,
    allowed_dirs: Iterable[str | Path],
    protect_templates: tuple[str, ...] = DEFAULT_PROTECTED_TEMPLATES,
) -> dict[str, Any]:
    """校验目录沙箱白名单后返回工作簿结构、合并区、公式只读掩码与数据验证区（excel-mcp-server 契约）。"""
    return inspect_workbook_metadata(path, allowed_dirs=allowed_dirs, protect_templates=protect_templates)


def write_analysis_workbook(
    out_path: str | Path,
    sheets: dict[str, list[list[Any]]],
    *,
    allowed_dirs: Iterable[str | Path],
    protect_templates: tuple[str, ...] = DEFAULT_PROTECTED_TEMPLATES,
    allow_formulas: bool = False,
) -> dict[str, Any]:
    """在沙箱目录内安全新建非母版分析工作簿：校验沙箱、母版保护、公式黑名单与公式注入转义。"""
    target = validate_sandbox_path(out_path, allowed_dirs)
    check_protected_template(target, protect_templates=protect_templates)

    # 若目标已存在且含公式单元格或受工作表保护，拒绝覆写
    if target.is_file() and target.suffix.lower() in ('.xlsx', '.xlsm'):
        meta = inspect_workbook_metadata(target, allowed_dirs=allowed_dirs, protect_templates=protect_templates)
        if meta['total_formulas'] > 0 or any(s.get('protected') for s in meta['sheets']):
            raise ValueError('公式区/母版保护：拒绝覆写含公式单元格或受保护工作表的既有文件')

    if not isinstance(sheets, dict) or not sheets:
        raise ValueError('sheets 不能为空，须提供至少一张工作表数据')

    book = openpyxl.Workbook()
    book.remove(book.active)
    row_counts: dict[str, int] = {}

    try:
        for title, table_rows in sheets.items():
            ws = book.create_sheet(str(title)[:31] or 'Sheet1')
            cnt = 0
            for raw_row in (table_rows or []):
                clean_row = []
                for v in raw_row:
                    if isinstance(v, str):
                        ok_f, reason = validate_formula_safe(v)
                        if not ok_f:
                            raise ValueError(f'公式安全拦截：{reason}')
                        if not allow_formulas and v.startswith(('=', '+', '-', '@')):
                            clean_row.append("'" + v)
                        else:
                            clean_row.append(v)
                    else:
                        clean_row.append(v)
                ws.append(clean_row)
                cnt += 1
            row_counts[ws.title] = cnt
        target.parent.mkdir(parents=True, exist_ok=True)
        book.save(target)
    finally:
        book.close()

    return {
        'ok': True,
        'path': str(target),
        'file_name': target.name,
        'sheets': list(row_counts.keys()),
        'row_counts': row_counts,
    }


def safe_update_workbook_cells(
    path: str | Path,
    sheet_name: str,
    updates: dict[str, Any],
    *,
    allowed_dirs: Iterable[str | Path],
    protect_templates: tuple[str, ...] = DEFAULT_PROTECTED_TEMPLATES,
    allow_formulas: bool = False,
) -> dict[str, Any]:
    """在校验沙箱、母版保护、公式只读掩码与高危公式黑名单后安全更新指定单元格。"""
    target = validate_sandbox_path(path, allowed_dirs)
    check_protected_template(target, protect_templates=protect_templates)
    if not target.is_file():
        raise ValueError(f'工作簿文件不存在：{target.name}')

    meta = inspect_workbook_metadata(target, allowed_dirs=allowed_dirs, protect_templates=protect_templates)
    sheet_meta = next((s for s in meta['sheets'] if s['name'] == sheet_name), None)
    if sheet_meta is None:
        raise ValueError(f'工作表不存在：{sheet_name}')
    if sheet_meta.get('protected'):
        raise ValueError(f'工作表受保护，拒绝写入：{sheet_name}')
    formula_mask = set(sheet_meta.get('formula_cells') or [])

    from openpyxl.utils.cell import coordinate_to_tuple

    # 预检全部写入项，任一违规整批拒写
    parsed_updates: list[tuple[str, int, int, Any]] = []
    for coord, val in (updates or {}).items():
        addr = str(coord).strip().upper()
        try:
            row, col = coordinate_to_tuple(addr)
        except Exception as exc:
            raise ValueError(f'无效单元格地址：{coord}') from exc
        if addr in formula_mask:
            raise ValueError(f'公式只读掩码保护：拒绝覆写公式单元格 {sheet_name}!{addr}')
        if isinstance(val, str):
            ok_f, reason = validate_formula_safe(val)
            if not ok_f:
                raise ValueError(f'公式安全拦截（{addr}）：{reason}')
        parsed_updates.append((addr, row, col, val))

    book = openpyxl.load_workbook(target)
    try:
        ws = book[sheet_name]
        for addr, row, col, val in parsed_updates:
            cell = ws.cell(row, col)
            if isinstance(cell, MergedCell):
                raise ValueError(f'拒绝写入合并区域非主格：{addr}')
            if isinstance(val, str) and not allow_formulas and val.startswith(('=', '+', '-', '@')):
                cell.value = "'" + val
                cell.data_type = 's'
            else:
                cell.value = val
                if isinstance(val, str) and not (allow_formulas and val.startswith('=')):
                    cell.data_type = 's'
        book.save(target)
    finally:
        book.close()

    return {'ok': True, 'path': str(target), 'sheet': sheet_name, 'updated': len(parsed_updates)}


def scalar(value):
    if value is None: return ''
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)): return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value): return str(value)
    return value if isinstance(value, (str, int, float, bool)) else str(value)


class ExcelSkills:
    def __init__(self, data, skills):
        self.output = Path(data) / 'outputs'
        self.output.mkdir(exist_ok=True, parents=True)
        self.skills = skills

    def path(self, item):
        path = (self.output / item['id']).resolve()
        if path.parent != self.output.resolve() or not path.is_file(): raise ValueError('表格文件不存在')
        return path

    def register(self, path, name, kind, **extra):
        return dict(id=path.name, name=name, kind=kind, **extra)

    def snapshot(self, source, relative):
        source = Path(source)
        if not self.skills.call('excel_read', 'allow_format', source.suffix.lower()): raise ValueError('不支持的表格格式')
        if source.stat().st_size > 100_000_000: raise ValueError('表格超过100MB，请拆分后读取')
        target=self.output/(uuid.uuid4().hex+source.suffix.lower())
        shutil.copyfile(source,target)
        return self.register(target, source.name, 'original', source=relative)

    def cleaned(self, rows, name):
        path=self.output/(uuid.uuid4().hex+'.xlsx')
        book=openpyxl.Workbook();sheet=book.active;sheet.title='清洗结果'
        headers=list(dict.fromkeys(k for row in rows for k in row if not k.startswith('_')))
        headers+=['来源文件','来源工作表','来源行号','数量列']
        sheet.append(headers)
        for row in rows:
            source=row.get('_source') or {}
            values=[row.get(k,'') for k in headers[:-4]]+[source.get('file',''),source.get('sheet',''),source.get('row',''),source.get('quantity_column','')]
            sheet.append([json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else scalar(v) for v in values])
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value,str): cell.data_type='s'
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]: cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='334155')
        for column in sheet.columns: sheet.column_dimensions[column[0].column_letter].width=25
        book.save(path);book.close()
        return self.register(path,name,'cleaned')

    def prepare(self, dataset):
        root=Path(dataset['origin']).resolve();items=[]
        # Preserve every input workbook, including sheets excluded by the cleaning plan.
        for file in dataset.get('files',[]):
            relative=file.get('path','');source=(root/relative).resolve()
            if not source.is_relative_to(root): raise ValueError('原表路径超出工程目录')
            if source.suffix.lower() in ('.xls','.xlsx') and source.is_file(): items.append(self.snapshot(source,relative))
        items += [self.cleaned(dataset['sources'],'可研估算_清洗后.xlsx'),self.cleaned(dataset['targets'],'设计清册_清洗后.xlsx')]
        return items

    def view(self, item, sheet_name=None, row=1, column=1):
        path=self.path(item);row=int(row);column=int(column)
        if row<1 or column<1: raise ValueError('行列号须从1开始')
        size=max(10,min(200,int(self.skills.call('excel_view','page_size'))));width=40
        if path.suffix=='.xls':
            import xlrd
            book=xlrd.open_workbook(str(path),formatting_info=True)
            try:
                sheets=[dict(name=s.name,rows=s.nrows,columns=s.ncols) for s in book.sheets()]
                sheet=book.sheet_by_name(sheet_name or sheets[0]['name']);merges=[[a+1,b,c+1,d] for a,b,c,d in sheet.merged_cells]
                total,cols=sheet.nrows,sheet.ncols;data=[]
                for r in range(row-1,min(total,row-1+size)):
                    values=[]
                    for c in range(column-1,min(cols,column-1+width)):
                        cell=sheet.cell(r,c);value=cell.value
                        if cell.ctype==xlrd.XL_CELL_DATE:
                            value=xlrd.xldate_as_datetime(value,book.datemode)
                        values.append(dict(value=scalar(value),formula=''))
                    data.append(values)
                title=sheet.name
            finally: book.release_resources()
        else:
            book=openpyxl.load_workbook(path,data_only=False);cached=openpyxl.load_workbook(path,data_only=True)
            try:
                sheets=[dict(name=s.title,rows=s.max_row,columns=s.max_column) for s in book]
                sheet=book[sheet_name or sheets[0]['name']];total,cols=sheet.max_row,sheet.max_column;title=sheet.title
                merges=[[m.min_row,m.max_row,m.min_col,m.max_col] for m in sheet.merged_cells.ranges];data=[]
                for cells in sheet.iter_rows(min_row=row,max_row=min(total,row+size-1),min_col=column,max_col=min(cols,column+width-1)) if row<=total and column<=cols else []:
                    data.append([dict(value=scalar(cached[title][c.coordinate].value if c.data_type=='f' else c.value),formula=c.value if c.data_type=='f' else '') for c in cells])
            finally: book.close();cached.close()
        return dict(book=item,sheets=sheets,sheet=title,rows=total,columns=cols,row=row,column=column,page_size=size,column_size=width,cells=data,merges=merges,
                    note='显示完整单元格数据，可翻页浏览所有行列。公式显示原公式及文件内缓存值，不在本机重算；图表、图片和宏暂不渲染。')

    def values(self, item, sheet_name):
        """整张工作表的单元格值（不含格式），供程序查找原表行。"""
        path=self.path(item)
        if path.suffix=='.xls':
            import xlrd
            book=xlrd.open_workbook(str(path))
            try:
                sheet=book.sheet_by_name(sheet_name)
                return [tuple(sheet.row_values(r)) for r in range(sheet.nrows)]
            finally: book.release_resources()
        book=openpyxl.load_workbook(path,read_only=True,data_only=True)
        try: return [tuple(row) for row in book[sheet_name].iter_rows(values_only=True)]
        finally: book.close()

    def sheet(self, item, sheet_name, max_rows=20000, max_columns=80):
        """整张工作表的显示值，供原表对照在界面中筛选、排序；去掉末尾空行空列。"""
        rows=self.values(item, sheet_name)
        truncated=len(rows)>max_rows
        cells=[[scalar(v) for v in row[:max_columns]] for row in rows[:max_rows]]
        while cells and not any(v!='' for v in cells[-1]): cells.pop()
        width=max((max((i+1 for i,v in enumerate(row) if v!=''),default=0) for row in cells),default=0)
        return dict(sheet=sheet_name,rows=len(rows),columns=width,truncated=truncated or any(len(r)>max_columns for r in rows),
                    cells=[row[:width]+['']*(width-len(row[:width])) for row in cells])

    def edit(self, item, sheet_name, address, value, value_type, *, allow_formula_overwrite=False):
        if not self.skills.call('excel_edit','allow_operation','set_cell'): raise ValueError('当前技能不允许修改单元格')
        check_protected_template(item.get('name', ''))
        from openpyxl.utils.cell import coordinate_to_tuple
        try: row,col=coordinate_to_tuple(address.upper())
        except Exception: raise ValueError('请输入有效单元格地址，例如 B12')
        if not 1<=row<=1048576 or not 1<=col<=16384: raise ValueError('单元格地址超出Excel范围')
        if value_type=='number':
            value=float(value)
            if not math.isfinite(value): raise ValueError('数值必须有限')
        elif value_type=='blank': value=None
        elif value_type=='text':
            value=str(value)
            if len(value)>32767: raise ValueError('单元格文本过长')
        elif value_type=='formula':
            value=str(value)
            if not value.strip().startswith('='): raise ValueError('公式须以 = 开头')
            ok_f, reason = validate_formula_safe(value)
            if not ok_f: raise ValueError(f'公式安全拦截：{reason}')
        else: raise ValueError('仅支持文本、数值或清空')
        path=self.path(item)
        if path.suffix=='.xls': raise ValueError('XLS原表支持读取；请先另存为XLSX副本后编辑')
        book=openpyxl.load_workbook(path)
        try:
            sheet=book[sheet_name]
            if sheet.protection.sheet: raise ValueError('受保护工作表禁止直接写入')
            cell=sheet.cell(row,col)
            if isinstance(cell,MergedCell): raise ValueError('请修改合并区域左上角单元格')
            if not allow_formula_overwrite and (cell.data_type=='f' or (isinstance(cell.value,str) and cell.value.startswith('='))):
                raise ValueError(f'公式只读掩码保护：拒绝覆写公式单元格 {address.upper()}')
            before=scalar(cell.value);cell.value=value
            if value_type=='text': cell.data_type='s'
            target=self.output/(uuid.uuid4().hex+'.xlsx');book.save(target)
        finally: book.close()
        return self.register(target,Path(item['name']).stem+'_编辑副本.xlsx','edited',parent=item['id'],change=dict(sheet=sheet_name,cell=address,before=before,after=value))

    def convert(self,item):
        path=self.path(item);target=self.output/(uuid.uuid4().hex+'.xlsx')
        if path.suffix=='.xlsx': shutil.copyfile(path,target)
        else:
            import xlrd
            original=xlrd.open_workbook(str(path),formatting_info=True);book=openpyxl.Workbook();book.remove(book.active)
            try:
                for source in original.sheets():
                    sheet=book.create_sheet(source.name)
                    for r in range(source.nrows):
                        for c in range(source.ncols):
                            value=source.cell_value(r,c)
                            if source.cell_type(r,c)==xlrd.XL_CELL_DATE: value=xlrd.xldate_as_datetime(value,original.datemode)
                            cell=sheet.cell(r+1,c+1,value)
                            if isinstance(value,str):cell.data_type='s'
                    for a,b,c,d in source.merged_cells:sheet.merge_cells(start_row=a+1,end_row=b,start_column=c+1,end_column=d)
                book.save(target)
            finally:original.release_resources();book.close()
        return self.register(target,Path(item['name']).stem+'_副本.xlsx','edited',parent=item['id'],note='XLS转换只保留单元格值和合并区域，原公式与格式不保留。' if path.suffix=='.xls' else '')
