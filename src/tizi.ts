import fs from 'node:fs';
import path from 'node:path';

export interface TiziSummary {
  status: 'idle' | 'running' | 'ready' | 'error';
  step: string;
  steps_done: string[];
  folder: string;
  project_name: string;
  cfg_mode: string;
  summary: {
    rows: number;
    targets: number;
    filled: number;
    total_cells: number;
    coverage: number;
    pending: number;
    revisions: number;
    checks_ok: number;
    checks_total: number;
    unmapped: number;
    exports: number;
  };
  workbook_summary?: {
    towers: number;
    sheets_ready: number;
    pending: number;
  };
  error: string;
}

export interface SkillMdMeta {
  id: string;
  name: string;
  version: string;
  description: string;
  triggers: string[];
  applicable_sheets: string[];
  required_mcp_tools: string[];
  references: string[];
  summary_tokens: number;
  body: string;
}

export function tiziDefault(): TiziSummary {
  return {
    status: 'idle',
    step: '',
    steps_done: [],
    folder: '',
    project_name: '',
    cfg_mode: 'manual',
    summary: {
      rows: 0,
      targets: 0,
      filled: 0,
      total_cells: 0,
      coverage: 0,
      pending: 0,
      revisions: 0,
      checks_ok: 0,
      checks_total: 0,
      unmapped: 0,
      exports: 0,
    },
    error: '',
  };
}

function parseSimpleFrontmatter(raw: string): { meta: Record<string, string | string[]>; body: string } {
  const match = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/);
  if (!match) return { meta: {}, body: raw.trim() };
  const yamlText = match[1];
  const body = match[2].trim();
  const meta: Record<string, string | string[]> = {};
  let currentListKey = '';
  for (const line of yamlText.split(/\r?\n/)) {
    const listMatch = line.match(/^\s*-\s+(.+)$/);
    if (listMatch && currentListKey) {
      const arr = Array.isArray(meta[currentListKey]) ? (meta[currentListKey] as string[]) : [];
      arr.push(listMatch[1].trim().replace(/^["']|["']$/g, ''));
      meta[currentListKey] = arr;
      continue;
    }
    const kvMatch = line.match(/^([a-zA-Z0-9_-]+):\s*(.*)$/);
    if (kvMatch) {
      const key = kvMatch[1].trim();
      const val = kvMatch[2].trim();
      if (!val) {
        currentListKey = key;
        meta[key] = [];
      } else {
        currentListKey = '';
        meta[key] = val.replace(/^["']|["']$/g, '');
      }
    }
  }
  return { meta, body };
}

export function loadTiziSkillsCatalog(rootDir: string, skillId = ''): {
  ok: boolean;
  skills: Array<Omit<SkillMdMeta, 'body'>>;
  count: number;
  detail?: { id: string; name: string; version: string; body: string; content: string };
  detail_error?: string;
} {
  const skillsDir = path.join(rootDir, 'tizi', 'defaults', 'skills');
  const parsedList: SkillMdMeta[] = [];
  if (fs.existsSync(skillsDir)) {
    const dirs = fs.readdirSync(skillsDir).sort();
    for (const dirName of dirs) {
      const fullDir = path.join(skillsDir, dirName);
      const mdPath = path.join(fullDir, 'SKILL.md');
      if (!fs.statSync(fullDir).isDirectory() || !fs.existsSync(mdPath)) continue;
      const raw = fs.readFileSync(mdPath, 'utf-8');
      const { meta, body } = parseSimpleFrontmatter(raw);
      const refDir = path.join(fullDir, 'references');
      const references = fs.existsSync(refDir) && fs.statSync(refDir).isDirectory()
        ? fs.readdirSync(refDir).sort()
        : [];
      const desc = String(meta.description || '');
      parsedList.push({
        id: String(meta.id || dirName),
        name: String(meta.name || dirName),
        version: String(meta.version || '1.0.0'),
        description: desc,
        triggers: Array.isArray(meta.triggers) ? meta.triggers : [],
        applicable_sheets: Array.isArray(meta.applicable_sheets) ? meta.applicable_sheets : [],
        required_mcp_tools: Array.isArray(meta.required_mcp_tools) ? meta.required_mcp_tools : [],
        references,
        summary_tokens: Math.max(24, Math.ceil((desc.length + dirName.length) * 0.8)),
        body,
      });
    }
  }

  const skills = parsedList.map(({ body: _b, ...rest }) => rest);
  const out: ReturnType<typeof loadTiziSkillsCatalog> = {
    ok: true,
    skills,
    count: skills.length,
  };
  if (skillId) {
    const found = parsedList.find(s => s.id === skillId);
    if (found) {
      out.detail = {
        id: found.id,
        name: found.name,
        version: found.version,
        body: found.body,
        content: found.body,
      };
    } else {
      out.detail_error = `未找到技能 ${skillId}`;
    }
  }
  return out;
}

interface McpServerRecord {
  id: string;
  server_id: string;
  display_name: string;
  transport: string;
  enabled: boolean;
  circuit_state: string;
  tool_count: number;
  manifest_status: string;
  last_error: string;
}

export class TiziWorkspace {
  private rootDir: string;
  private state: TiziSummary = tiziDefault();
  private mcpServers: McpServerRecord[] = [
    {
      id: 'powercosting-domain-mcp',
      server_id: 'powercosting-domain-mcp',
      display_name: '电力造价定额与单重核查 MCP',
      transport: 'stdio',
      enabled: true,
      circuit_state: 'CLOSED',
      tool_count: 6,
      manifest_status: 'ok',
      last_error: '',
    },
    {
      id: 'cad-dxf-inspector-mcp',
      server_id: 'cad-dxf-inspector-mcp',
      display_name: 'CAD/DXF 图元与图签解析 MCP',
      transport: 'stdio',
      enabled: true,
      circuit_state: 'CLOSED',
      tool_count: 4,
      manifest_status: 'ok',
      last_error: '',
    },
  ];

  private tables: Record<string, {
    sheet: string;
    columns: Array<{ key: string; label: string; col_idx: number }>;
    rows: Array<{ row_idx: number; anchor: string; project_id: string; cells: Record<string, { value: string | number | null; status: string; method: string; source?: string; page?: number; revised?: boolean }> }>;
  }> = {};

  private relationsDraft: { revision: number; relations: Array<Record<string, unknown>> } = {
    revision: 1,
    relations: [],
  };

  constructor(rootDir: string) {
    this.rootDir = rootDir;
    this.seedSampleTables();
  }

  private seedSampleTables(): void {
    this.tables = {
      基本信息: {
        sheet: '基本信息',
        columns: [
          { key: '工程名称', label: '工程名称', col_idx: 1 },
          { key: '电压等级', label: '电压等级', col_idx: 2 },
          { key: '线路亘长(km)', label: '线路亘长(km)', col_idx: 3 },
          { key: '回路数', label: '回路数', col_idx: 4 },
          { key: '导线型号', label: '导线型号', col_idx: 5 },
          { key: '地线1(OPGW)', label: '地线1(OPGW)', col_idx: 6 },
        ],
        rows: [
          {
            row_idx: 1,
            anchor: '35kV鲁纳线新建段',
            project_id: 'P01',
            cells: {
              工程名称: { value: '35kV鲁纳输变电工程架空线路段', status: 'extract', method: 'extract', source: '总说明书.pdf', page: 3 },
              电压等级: { value: '35kV', status: 'extract', method: 'extract', source: '总说明书.pdf', page: 3 },
              '线路亘长(km)': { value: 14.62, status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 1 },
              回路数: { value: '单回', status: 'extract', method: 'extract', source: '总说明书.pdf', page: 4 },
              导线型号: { value: 'JL/G1A-150/25', status: 'extract', method: 'extract', source: '机电施工图说明.pdf', page: 2 },
              '地线1(OPGW)': { value: 'OPGW-24B1-50', status: 'pending', method: 'ocr_local', source: '光缆施工图.pdf', page: 1 },
            },
          },
        ],
      },
      杆塔明细表: {
        sheet: '杆塔明细表',
        columns: [
          { key: '塔号', label: '塔号', col_idx: 1 },
          { key: '杆塔型号', label: '杆塔型号', col_idx: 2 },
          { key: '呼称高(m)', label: '呼称高(m)', col_idx: 3 },
          { key: '单基塔重(t)', label: '单基塔重(t)', col_idx: 4 },
          { key: '线路转角度数（耐张），直线塔不填', label: '线路转角度数（耐张），直线塔不填', col_idx: 5 },
          { key: '接地型号', label: '接地型号', col_idx: 6 },
        ],
        rows: [
          {
            row_idx: 1,
            anchor: 'N1',
            project_id: 'P01',
            cells: {
              塔号: { value: 'N1', status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              杆塔型号: { value: '35-J2-15', status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              '呼称高(m)': { value: 15, status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              '单基塔重(t)': { value: 4.28, status: 'extract', method: 'std_lib_lookup', source: '铁塔一览图.pdf', page: 1 },
              '线路转角度数（耐张），直线塔不填': { value: '左18°24′', status: 'pending', method: 'ocr_local', source: '杆塔明细表.pdf', page: 2 },
              接地型号: { value: 'TS3', status: 'extract', method: 'extract', source: '接地施工图.pdf', page: 1 },
            },
          },
          {
            row_idx: 2,
            anchor: 'Z2',
            project_id: 'P01',
            cells: {
              塔号: { value: 'Z2', status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              杆塔型号: { value: '35-Z1-18', status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              '呼称高(m)': { value: 18, status: 'extract', method: 'extract', source: '杆塔明细表.pdf', page: 2 },
              '单基塔重(t)': { value: 2.95, status: 'extract', method: 'std_lib_lookup', source: '铁塔一览图.pdf', page: 1 },
              '线路转角度数（耐张），直线塔不填': { value: '', status: 'empty', method: 'derive', source: '' },
              接地型号: { value: 'TS2', status: 'extract', method: 'extract', source: '接地施工图.pdf', page: 1 },
            },
          },
        ],
      },
    };
  }

  getSummary(): TiziSummary {
    return JSON.parse(JSON.stringify(this.state));
  }

  bindAndRunSample(folder = '示例工程/35kV鲁纳输变电线路施工图'): TiziSummary {
    this.state = {
      status: 'ready',
      step: 'validate',
      steps_done: ['discover', 'carrier', 'parse', 'mapping', 'rules', 'validate'],
      folder,
      project_name: path.basename(folder),
      cfg_mode: 'auto',
      summary: {
        rows: 2,
        targets: 18,
        filled: 17,
        total_cells: 18,
        coverage: 0.944,
        pending: 2,
        revisions: 0,
        checks_ok: 6,
        checks_total: 6,
        unmapped: 0,
        exports: 0,
      },
      workbook_summary: {
        towers: 2,
        sheets_ready: 9,
        pending: 2,
      },
      error: '',
    };
    return this.getSummary();
  }

  getStatus() {
    const sheets = this.getSheets().sheets;
    return {
      ok: true,
      ...this.state,
      running: false,
      sheets,
      checks: [
        { id: 'CHK-01', title: '工程基本信息必填项完整性', ok: true, required_for_export: true, detail: '电压等级、回路数、导线型号齐全' },
        { id: 'CHK-02', title: '分段亘长与线路总亘长闭合（±0.01km）', ok: true, required_for_export: true, detail: '14.62 km = 14.62 km' },
        { id: 'CHK-03', title: '角钢塔有效基数与单基塔重汇总对账', ok: true, required_for_export: true, detail: '共 2 基，合计 7.23 t' },
        { id: 'CHK-05', title: '接地装置套数与有效杆塔基数一致', ok: true, required_for_export: true, detail: '2 套 = 2 基' },
        { id: 'CHK-07', title: '铁塔 A/B/C/D 四腿基础物理完整性', ok: true, required_for_export: true, detail: '全部杆塔四腿配置完整' },
        { id: 'CHK-14', title: '主导线设计长度与亘长理论比校核', ok: true, required_for_export: true, detail: '长度比 1.032 ∈ [0.98, 1.15]' },
      ],
      discover: {
        folder: this.state.folder,
        files: this.state.folder
          ? [
              { name: '01-线路总说明书.pdf', kind: 'doc', pages: 18, carrier: 'vector' },
              { name: '02-杆塔明细表.pdf', kind: 'table', pages: 6, carrier: 'vector' },
              { name: '03-基础明细及配置表.pdf', kind: 'table', pages: 5, carrier: 'vector' },
              { name: '04-铁塔一览图.dxf', kind: 'drawing', pages: 1, carrier: 'cad_dxf' },
            ]
          : [],
      },
    };
  }

  getSheets() {
    const allNames = ['基本信息', '杆塔明细表', '基础库', '基础明细表', '串型汇总表', '勘测信息一览表', '结构设备材料表', '电气设备材料表', '光缆设备材料表'];
    return {
      ok: true,
      sheets: allNames.map((name, idx) => {
        const tbl = this.tables[name];
        const rows = tbl && this.state.folder ? tbl.rows.length : 0;
        let pending = 0;
        if (tbl && this.state.folder) {
          for (const r of tbl.rows) {
            for (const c of Object.values(r.cells)) {
              if (c.status === 'pending' || c.status === 'conflict') pending++;
            }
          }
        }
        return {
          name,
          tier: idx < 4 ? 'core' : 'aux',
          rows,
          pending,
          filled: rows > 0 ? rows * (tbl?.columns.length || 1) : 0,
        };
      }),
    };
  }

  getTable(sheetName: string) {
    const name = sheetName || '基本信息';
    const tbl = this.tables[name] || {
      sheet: name,
      columns: [{ key: '项目', label: '项目', col_idx: 1 }, { key: '数值', label: '数值', col_idx: 2 }],
      rows: [],
    };
    const activeRows = this.state.folder ? tbl.rows : [];
    return {
      ok: true,
      sheet: name,
      columns: tbl.columns,
      rows: activeRows,
      total: activeRows.length,
    };
  }

  updateCell(sheetName: string, rowIdx: number, colKey: string, value: unknown, status?: string, action?: string) {
    const tbl = this.tables[sheetName];
    if (!tbl) throw new Error('未找到指定工作表');
    const row = tbl.rows.find(r => r.row_idx === Number(rowIdx));
    if (!row) throw new Error('未找到指定行');
    const cell = row.cells[colKey] || { value: '', status: 'manual', method: 'manual' };
    if (value !== null && value !== undefined) {
      cell.value = value as string | number;
      cell.revised = true;
      cell.method = 'manual';
    }
    if (action === 'confirm') {
      cell.status = 'manual';
    } else if (status) {
      cell.status = status;
    } else {
      cell.status = 'manual';
    }
    row.cells[colKey] = cell;
    return { ok: true, cell };
  }

  getEnginesStatus() {
    return {
      ok: true,
      active_engine: 'cad_dxf',
      feature_flags: {
        clean_red_stamp: true,
        small_font_reconcile_px: 18,
      },
      models_manifest: {
        valid: true,
      },
      engines: [
        {
          id: 'cad_dxf',
          display_name: 'Tier 0 · CAD/DXF 原生矢量图元解析器',
          tier: 'tier0_cad',
          available: true,
          version: 'dxf-ascii-v2',
          mode: 'inproc',
          status_tone: 'good',
          status_label: '已就绪',
          reason: '支持 DXF 图层、多段线、块参照及表格文字零损直取。',
        },
        {
          id: 'pymupdf_vector',
          display_name: 'Tier 1 · PDF 矢量文本与几何线框引擎',
          tier: 'tier1_vector',
          available: true,
          builtin_fallback_ready: true,
          version: 'vector-stream-v1',
          mode: 'inproc',
          fallback: 'rapid_onnx',
          status_tone: 'good',
          status_label: '已就绪',
          reason: '优先直取设计院导出矢量 PDF 表格与图签坐标。',
        },
        {
          id: 'rapid_onnx',
          display_name: 'Tier 2 · 离线轻量版面与表格 OCR',
          tier: 'tier2_onnx',
          available: false,
          builtin_fallback_ready: true,
          version: 'onnx-cpu',
          mode: 'sidecar_or_inproc',
          fallback: 'pymupdf_vector',
          status_tone: 'muted',
          status_label: '内置回退就绪',
          reason: '扫描件或光栅图按需回退至在线多模态视觉通道核验。',
          install_hint: '在桌面工作站放置 sidecar 模型包即可启用纯离线 ONNX 识别。',
        },
        {
          id: 'pp_structure_v3',
          display_name: 'Tier 3 · 复杂跨页异形表版面恢复 Sidecar',
          tier: 'tier3_sidecar',
          available: false,
          builtin_fallback_ready: true,
          version: 'v3',
          mode: 'sidecar',
          fallback: 'pymupdf_vector',
          status_tone: 'muted',
          status_label: '按需启用',
          install_hint: '仅高密度扫描件与复杂合并表需挂载独立 Sidecar。',
        },
      ],
    };
  }

  getMcpServers() {
    return {
      ok: true,
      offline_only: true,
      servers: this.mcpServers.map(s => ({ ...s })),
    };
  }

  checkMcpHealth(serverId = '') {
    const targets = serverId
      ? this.mcpServers.filter(s => s.id === serverId)
      : this.mcpServers;
    const results = targets.map(s => ({
      server_id: s.id,
      ok: true,
      circuit_state: s.circuit_state,
      tool_count: s.tool_count,
      latency_ms: 4,
    }));
    return { ok: true, results };
  }

  toggleMcpServer(serverId: string, enabled: boolean, approveManifest = false) {
    const srv = this.mcpServers.find(s => s.id === serverId);
    if (!srv) return { ok: false, error: `未找到 MCP 服务 ${serverId}` };
    srv.enabled = enabled;
    if (approveManifest) srv.manifest_status = 'ok';
    return {
      ok: true,
      server_id: serverId,
      enabled: srv.enabled,
      message: `已${srv.enabled ? '启用' : '停用'} MCP 服务「${srv.display_name}」`,
    };
  }

  detectOda() {
    return {
      ok: true,
      available: false,
      exe_path: '',
      version: '',
      guide_url: 'https://www.opendesign.com/guestfiles/oda_file_converter',
      message: '当前容器环境未安装 ODA File Converter，请上传 DXF 或矢量 PDF 图纸。',
    };
  }

  getRelationsConfig() {
    const jsonPath = path.join(this.rootDir, 'static', 'tizi', 'meeting-20261203.json');
    let builtinMappings: Array<Record<string, unknown>> = [];
    if (fs.existsSync(jsonPath)) {
      try {
        builtinMappings = JSON.parse(fs.readFileSync(jsonPath, 'utf-8'));
      } catch {
        builtinMappings = [];
      }
    }
    const fieldsBySheet: Record<string, string[]> = {};
    for (const item of builtinMappings) {
      const sheet = String(item.sheet || '基本信息');
      const field = String(item.field || item.attribute || '');
      if (!fieldsBySheet[sheet]) fieldsBySheet[sheet] = [];
      if (field && !fieldsBySheet[sheet].includes(field)) {
        fieldsBySheet[sheet].push(field);
      }
    }
    if (!Object.keys(fieldsBySheet).length) {
      fieldsBySheet['基本信息'] = ['工程名称', '电压等级', '线路亘长(km)', '回路数'];
      fieldsBySheet['杆塔明细表'] = ['塔号', '杆塔型号', '呼称高(m)', '单基塔重(t)'];
    }
    return {
      ok: true,
      template: '某线路工程提资单.xlsx',
      builtin_mappings: builtinMappings,
      fields: fieldsBySheet,
      draft: this.relationsDraft,
      published: this.relationsDraft,
      j4_scope: null,
    };
  }

  saveRelationsDraft(relations: Array<Record<string, unknown>>) {
    this.relationsDraft = {
      revision: this.relationsDraft.revision + 1,
      relations: Array.isArray(relations) ? relations : [],
    };
    return { ok: true, draft: this.relationsDraft, published: this.relationsDraft };
  }
}
