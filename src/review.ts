import crypto from 'node:crypto';
import { KnowledgeStore } from './knowledge.ts';
import { PriceStore, isPriceAnomaly } from './prices.ts';
import { SkillsManager } from './skills.ts';
import { TiziWorkspace, tiziDefault, type TiziSummary } from './tizi.ts';
import { EarthworkWorkspace } from './earthwork.ts';
import type { PublicUser } from './auth.ts';

export interface ChatMessage {
  role: 'user' | 'assistant' | 'system';
  text: string;
  time?: string;
  stage?: string;
}

export interface SessionData {
  id: string;
  project: string;
  workspace: string;
  session_kind: '' | 'quantity' | 'drawing' | 'earthwork';
  created: string;
  updated: string;
  dataset: Record<string, unknown> | null;
  stage: number;
  scope: string;
  rows: Array<Record<string, unknown>>;
  pairs: Record<string, string>;
  covers: Record<string, unknown>;
  messages: ChatMessage[];
  history: Array<Record<string, unknown>>;
  logs: Array<{ time: string; text: string }>;
  executions: Array<Record<string, unknown>>;
  price_results: Array<Record<string, unknown>>;
  price_picks: Record<string, unknown>;
  price_web_refs: Record<string, unknown>;
  price_checks: Record<string, unknown> | null;
  material_artifacts: Array<Record<string, unknown>>;
  knowledge_used: Array<Record<string, unknown>>;
  error: string;
  tizi: TiziSummary;
  result_edits: Array<Record<string, unknown>>;
  last_edit: string;
  edit_mode: 'ask' | 'auto';
  approval: Record<string, unknown> | null;
  documents: Array<Record<string, unknown>>;
}

const INITIAL_GREETING =
  '你好，我是造价研究助手。添加工程文件夹后，我会先整理估算与清册，再分步完成核对。每个检查点都可以查看数据、修改条件并继续。';

function nowDateTime(): string {
  return new Date().toISOString().replace('T', ' ').slice(0, 16);
}

function nowTime(): string {
  return new Date().toTimeString().slice(0, 8);
}

export function buildSampleDataset(folderName = '35kV鲁纳输变电工程（内置样例）') {
  const sources = [
    {
      序号: '1',
      层级: '继电保护及自动装置',
      层级路径: ['安装工程', '二次系统', '继电保护及自动装置'],
      编制依据: '（甲设）',
      Supply_Type: '甲设',
      Estimation_Name: '1号主变保护屏（费用包含1.1~1.2）',
      项目名称及规格: '1号主变保护屏：费用包含1.1~1.2',
      型号及规范: '2260×800×600mm 成套屏柜',
      Estimation_Unit: '面',
      Estimation_Quantity: 1,
      Estimation_Price: 120000,
      设备费单价: 120000,
      装置性材料单价: 0,
      成套组成: ['1.1 1号主变压器保护1', '1.2 打印机'],
      _source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 3, original_id: '1' },
    },
    {
      序号: '2',
      层级: '全站电缆及接地',
      层级路径: ['安装工程', '全站电缆及接地'],
      编制依据: '（乙材）',
      Supply_Type: '乙材',
      Estimation_Name: '电力电缆',
      项目名称及规格: '电力电缆 ZR-YJV22 1kV 双芯 10',
      型号及规范: 'ZR-YJV22-0.6/1kV-2×10',
      Estimation_Unit: 'km',
      Estimation_Quantity: 0.3,
      Estimation_Price: 52000,
      设备费单价: 0,
      装置性材料单价: 52000,
      _source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 7, original_id: '2' },
    },
    {
      序号: '3',
      层级: '全站电缆及接地',
      层级路径: ['安装工程', '全站电缆及接地'],
      编制依据: '（乙材）',
      Supply_Type: '乙材',
      Estimation_Name: '电力电缆',
      项目名称及规格: '电力电缆 ZR-YJV22 1kV 四芯 4',
      型号及规范: 'ZR-YJV22-0.6/1kV-4×4',
      Estimation_Unit: 'km',
      Estimation_Quantity: 0.2,
      Estimation_Price: 26000,
      设备费单价: 0,
      装置性材料单价: 26000,
      _source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 8, original_id: '3' },
    },
    {
      序号: '4',
      层级: '全站电缆及接地',
      层级路径: ['安装工程', '全站电缆及接地'],
      编制依据: '（乙材）',
      Supply_Type: '乙材',
      Estimation_Name: '镀锌钢管',
      项目名称及规格: '镀锌钢管 φ40',
      型号及规范: 'φ40×3.5',
      Estimation_Unit: 't',
      Estimation_Quantity: 4.92,
      Estimation_Price: 6800,
      设备费单价: 0,
      装置性材料单价: 6800,
      _source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 9, original_id: '4' },
    },
    {
      序号: '5',
      层级: '通信及远动系统',
      层级路径: ['安装工程', '二次系统', '通信及远动系统'],
      编制依据: '（甲设）',
      Supply_Type: '甲设',
      Estimation_Name: '时钟同步系统',
      项目名称及规格: '时钟同步系统（GPS+北斗）',
      型号及规范: '含主时钟1台、从时钟1台',
      Estimation_Unit: '套',
      Estimation_Quantity: 1,
      Estimation_Price: 68200,
      设备费单价: 68200,
      装置性材料单价: 0,
      _source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 10, original_id: '5' },
    },
  ];

  const targets = [
    {
      序号: '101',
      层级: '继电保护及自动装置',
      层级路径: ['电气二次清册', '继电保护及自动装置'],
      设备材料名称: '1号主变保护屏',
      型号及规范: '2260×800×600mm（含主后一体保护1台、打印机1台）',
      单位: '面',
      数量: 1,
      备注: '整屏成套供货',
      成套行: true,
      下级物资: ['1号主变压器保护1', '打印机'],
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 3, original_id: '1' },
    },
    {
      序号: '102',
      层级: '全站电缆及接地',
      层级路径: ['电气二次清册', '全站电缆及接地'],
      设备材料名称: '电力电缆',
      型号及规范: 'ZR-YJV22-0.6/1kV-2×10',
      单位: '米',
      数量: 300,
      备注: '户外端子箱动力电源回路',
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 9, original_id: '2' },
    },
    {
      序号: '103',
      层级: '全站电缆及接地',
      层级路径: ['电气二次清册', '全站电缆及接地'],
      设备材料名称: '电力电缆',
      型号及规范: 'ZR-YJV22-0.6/1kV-4×4',
      单位: '米',
      数量: 200,
      备注: '照明及检修回路',
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 10, original_id: '3' },
    },
    {
      序号: '104',
      层级: '全站电缆及接地',
      层级路径: ['电气二次清册', '全站电缆及接地'],
      设备材料名称: '热镀锌钢管',
      型号及规范: 'φ40×3.5',
      单位: '米',
      数量: 1200,
      备注: '二次电缆穿管保护',
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 11, original_id: '4' },
    },
    {
      序号: '105',
      层级: '通信及远动系统',
      层级路径: ['电气二次清册', '通信及远动系统'],
      设备材料名称: '时钟同步系统',
      型号及规范: '主时钟（GPS+北斗）1台 + 从时钟1台',
      单位: '套',
      数量: 1,
      备注: '主从成套配置',
      成套行: true,
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 6, original_id: '5' },
    },
    {
      序号: '106',
      层级: '其他服务与试验',
      层级路径: ['电气二次清册', '其他服务与试验'],
      设备材料名称: '等级保护测评',
      型号及规范: '三级等保服务项',
      单位: '项',
      数量: 1,
      备注: '列计工程其他费用',
      计量性质: '技术服务费',
      _source: { file: '样例清册.xlsx', sheet: '电气二次', row: 12, original_id: '6' },
    },
  ];

  return {
    project: folderName.split(/[\\/]/).filter(Boolean).pop() || '35kV鲁纳输变电工程',
    origin: folderName,
    sources,
    targets,
    warnings: [
      '造价 1 个成套项在原表列出了 2 个组成件，已随成套项保留，用于一对多核对。',
      '按领域知识标记为不参与数量核对：技术服务费 1 条；条目保留，可在结果中复核。',
      '以设计清册为基准选择造价表；请确认选表台账、数量口径和异常行后继续匹配。',
    ],
    files: [
      {
        name: '样例可研.xlsx',
        file: '样例可研.xlsx',
        type: '.xlsx',
        size: 55296,
        role: '估算/概算表',
        sheets: ['安装单位工程汇总表（表三甲）'],
        rows: sources.length,
      },
      {
        name: '样例清册.xlsx',
        file: '样例清册.xlsx',
        type: '.xlsx',
        size: 43008,
        role: '设计设备材料清册',
        sheets: ['电气二次'],
        rows: targets.length,
      },
    ],
    sheet_audit: [
      {
        file: '样例可研.xlsx',
        sheet: '安装单位工程汇总表（表三甲）',
        side: 'sources',
        status: '已提取',
        rows: sources.length,
        reason: '估算书工作表属于安装单位工程明细（按编制依据甲设/乙设/甲材/乙材取物资行）',
      },
      {
        file: '样例清册.xlsx',
        sheet: '电气二次',
        side: 'targets',
        status: '已提取',
        rows: targets.length,
        reason: '设计清册：表头含名称、单位、数量列',
      },
    ],
    excluded: [
      { file: '样例可研.xlsx', sheet: '表三甲', item: 'GD5-13 变电站保护盘台柜安装', reason: '安装定额子目，非主材设备采购项' },
      { file: '样例可研.xlsx', sheet: '表三甲', item: 'YD5-52 数字同步设备安装调测', reason: '安装调试定额子目，非设备本体' },
    ],
  };
}

export function buildSampleReviewedRows() {
  return [
    {
      id: 1,
      mode: '规则+知识库核对',
      source_id: '1',
      name: '1号主变保护屏（费用包含1.1~1.2）',
      spec: '2260×800×600mm 成套屏柜',
      unit: '面',
      quantity: 1,
      target_id: '101',
      target: '1号主变保护屏',
      target_spec: '2260×800×600mm（含主后一体保护1台、打印机1台）',
      target_unit: '面',
      target_quantity: 1,
      score: 98,
      band: '一致',
      reason: '一致。成套屏柜整套计价（含主后一体保护装置1台、打印机1台），双侧单位均为“面”，数量均为 1 面，偏差 0.00%。',
      confirmed: false,
      human_note: '',
      source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 3, original_id: '1' },
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 3, original_id: '1' },
      源_序号: '1',
      匹配_序号: '101',
    },
    {
      id: 2,
      mode: '规则+知识库核对',
      source_id: '2',
      name: '电力电缆',
      spec: 'ZR-YJV22-0.6/1kV-2×10',
      unit: 'km',
      quantity: 0.3,
      target_id: '102',
      target: '电力电缆',
      target_spec: 'ZR-YJV22-0.6/1kV-2×10',
      target_unit: '米',
      target_quantity: 300,
      score: 97,
      band: '基本一致',
      reason: '基本一致。阻燃铠装铜芯电力电缆 ZR-YJV22-0.6/1kV-2×10 身份属性完全一致；单位换算：0.3 km × 1000 = 300 米，与清册 300 米一致。',
      confirmed: false,
      human_note: '',
      source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 7, original_id: '2' },
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 9, original_id: '2' },
      源_序号: '2',
      匹配_序号: '102',
    },
    {
      id: 3,
      mode: '规则+知识库核对',
      source_id: '3',
      name: '电力电缆',
      spec: 'ZR-YJV22-0.6/1kV-4×4',
      unit: 'km',
      quantity: 0.2,
      target_id: '103',
      target: '电力电缆',
      target_spec: 'ZR-YJV22-0.6/1kV-4×4',
      target_unit: '米',
      target_quantity: 200,
      score: 97,
      band: '基本一致',
      reason: '基本一致。阻燃铠装电力电缆 ZR-YJV22-0.6/1kV-4×4 芯数与截面一致；单位换算：0.2 km × 1000 = 200 米，与清册 200 米一致。',
      confirmed: false,
      human_note: '',
      source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 8, original_id: '3' },
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 10, original_id: '3' },
      源_序号: '3',
      匹配_序号: '103',
    },
    {
      id: 4,
      mode: '规则+知识库核对',
      source_id: '4',
      name: '镀锌钢管',
      spec: 'φ40×3.5',
      unit: 't',
      quantity: 4.92,
      target_id: '104',
      target: '热镀锌钢管',
      target_spec: 'φ40×3.5',
      target_unit: '米',
      target_quantity: 1200,
      score: 86,
      band: '部分一致',
      reason: '部分一致。热镀锌钢管 φ40×3.5 理论线密度约 3.845 kg/m（镀锌系数1.06后约 4.08 kg/m），1200 米折合 4.896 t，估算 4.92 t 含定额损耗差异 +0.49%，请核实壁厚标准。',
      confirmed: false,
      human_note: '',
      source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 9, original_id: '4' },
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 11, original_id: '4' },
      源_序号: '4',
      匹配_序号: '104',
    },
    {
      id: 5,
      mode: '规则+知识库核对',
      source_id: '5',
      name: '时钟同步系统',
      spec: '含主时钟1台、从时钟1台',
      unit: '套',
      quantity: 1,
      target_id: '105',
      target: '时钟同步系统',
      target_spec: '主时钟（GPS+北斗）1台 + 从时钟1台',
      target_unit: '套',
      target_quantity: 1,
      score: 96,
      band: '一致',
      reason: '一致。成套时钟同步系统（主时钟+从时钟）整套核对，双侧均为 1 套。',
      confirmed: false,
      human_note: '',
      source: { file: '样例可研.xlsx', sheet: '安装单位工程汇总表（表三甲）', row: 10, original_id: '5' },
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 6, original_id: '5' },
      源_序号: '5',
      匹配_序号: '105',
    },
    {
      id: 6,
      mode: '规则+知识库核对',
      source_id: '',
      name: '',
      spec: '',
      unit: '',
      quantity: '',
      target_id: '106',
      target: '等级保护测评',
      target_spec: '三级等保服务项',
      target_unit: '项',
      target_quantity: 1,
      score: 0,
      band: '不参与核对',
      reason: '不参与核对。属于安全测评技术服务费（列计其他费用），不纳入安装工程甲乙供实物设备材料核对范围。',
      confirmed: false,
      human_note: '',
      source: null,
      evidence: { file: '样例清册.xlsx', sheet: '电气二次', row: 12, original_id: '6' },
      源_序号: '',
      匹配_序号: '106',
    },
  ];
}

export class PlatformController {
  readonly serverRevision = crypto.randomBytes(6).toString('hex');
  readonly appVersion: string;
  readonly knowledge: KnowledgeStore;
  readonly prices: PriceStore;
  readonly skills: SkillsManager;
  readonly tizi: TiziWorkspace;
  readonly earthwork: EarthworkWorkspace;

  revision = 1;
  running = false;
  pause = false;

  private sessions = new Map<string, SessionData>();
  private activeSessionId = '';

  models = [
    {
      id: 'deepseek',
      label: 'DeepSeek',
      base_url: 'https://api.deepseek.com',
      model: 'deepseek-chat',
      api_key: process.env.DEEPSEEK_API_KEY || '',
      ok: Boolean(process.env.DEEPSEEK_API_KEY),
      error: '',
      concurrency: 4,
      rpm: 60,
      active: true,
    },
    {
      id: 'qwen',
      label: '通义千问 Qwen',
      base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
      model: 'qwen-plus',
      api_key: process.env.QWEN_API_KEY || '',
      ok: Boolean(process.env.QWEN_API_KEY),
      error: '',
      concurrency: 4,
      rpm: 60,
      active: false,
    },
    {
      id: 'kimi',
      label: 'Kimi Moonshot',
      base_url: 'https://api.moonshot.cn/v1',
      model: 'moonshot-v1-32k',
      api_key: process.env.KIMI_API_KEY || '',
      ok: Boolean(process.env.KIMI_API_KEY),
      error: '',
      concurrency: 3,
      rpm: 45,
      active: false,
    },
  ];

  config = {
    mode: 'online',
    base_url: 'https://api.deepseek.com',
    model: 'deepseek-chat',
    batch: 12,
    web_search: true,
    profile: 'deepseek',
    api_key: process.env.DEEPSEEK_API_KEY || '',
  };

  visionConfig = {
    base_url: '',
    model: 'qwen3.8-max',
    api_key: '',
    reuse_active_multimodal: true,
  };

  drawingFields = [
    { field: '工程名称', value: '35kV鲁纳输变电工程架空线路段', source: '总说明书 P3' },
    { field: '线路总长(km)', value: '14.62', source: '杆塔明细表 P1' },
    { field: '杆塔总基数', value: '48', source: '杆塔明细表 P6' },
    { field: '接地装置套数', value: '48', source: '接地施工图 P1' },
  ];

  constructor(rootDir: string, appVersion = '0.8.0') {
    this.appVersion = appVersion;
    this.knowledge = new KnowledgeStore(rootDir);
    this.prices = new PriceStore();
    this.skills = new SkillsManager(rootDir);
    this.tizi = new TiziWorkspace(rootDir);
    this.earthwork = new EarthworkWorkspace(rootDir);
    this.createNewSession();
  }

  bump(): void {
    this.revision += 1;
  }

  get activeSession(): SessionData {
    return this.sessions.get(this.activeSessionId)!;
  }

  createNewSession(kind: '' | 'quantity' | 'drawing' | 'earthwork' = ''): SessionData {
    const id = 'sess-' + crypto.randomBytes(5).toString('hex');
    const now = nowDateTime();
    const sess: SessionData = {
      id,
      project: '工程造价智能工作台',
      workspace: '',
      session_kind: kind,
      created: now,
      updated: now,
      dataset: null,
      stage: 0,
      scope: '',
      rows: [],
      pairs: {},
      covers: {},
      messages: [
        {
          role: 'assistant',
          text: INITIAL_GREETING,
          time: nowTime(),
        },
      ],
      history: [],
      logs: [],
      executions: [],
      price_results: [],
      price_picks: {},
      price_web_refs: {},
      price_checks: null,
      material_artifacts: [],
      knowledge_used: [],
      error: '',
      tizi: tiziDefault(),
      result_edits: [],
      last_edit: '',
      edit_mode: 'ask',
      approval: null,
      documents: [],
    };
    this.sessions.set(id, sess);
    this.activeSessionId = id;
    this.bump();
    return sess;
  }

  openSession(id: string): SessionData {
    const sess = this.sessions.get(id);
    if (!sess) throw new Error('未找到指定的历史任务');
    this.activeSessionId = id;
    this.bump();
    return sess;
  }

  deleteSession(id: string): void {
    if (!this.sessions.has(id)) return;
    this.sessions.delete(id);
    if (this.activeSessionId === id) {
      const next = Array.from(this.sessions.keys())[0];
      if (next) this.activeSessionId = next;
      else this.createNewSession();
    }
    this.bump();
  }

  listSessions() {
    const stageNames = ['等待资料', '已清洗', '数量评审中', '数量评审', '成果报告'];
    return Array.from(this.sessions.values())
      .slice()
      .reverse()
      .map(s => {
        const kind = s.dataset ? 'quantity' : s.session_kind || (s.tizi.folder ? 'drawing' : 'quantity');
        const firstUser = s.messages.find(m => m.role === 'user')?.text || '';
        const title = s.workspace || s.dataset
          ? s.project
          : s.tizi.project_name || (firstUser ? firstUser.slice(0, 18) : kind === 'drawing' ? '新建提资' : '新建任务');
        return {
          id: s.id,
          project: title || '未命名评审',
          workspace: s.workspace || s.tizi.folder || '',
          kind,
          created: s.created,
          updated: s.updated,
          stage: kind === 'drawing' ? (s.tizi.folder ? '杆塔提资 · 2基' : '图纸提资') : stageNames[s.stage] || '等待资料',
          rows: s.rows.length,
          messages: s.messages.length,
        };
      });
  }

  loadFolder(folderPath: string): SessionData {
    const sess = this.activeSession;
    const folder = String(folderPath || '').trim() || '35kV鲁纳输变电工程（内置样例）';
    const ds = buildSampleDataset(folder);
    sess.project = ds.project;
    sess.workspace = folder;
    sess.session_kind = 'quantity';
    sess.dataset = ds;
    sess.stage = 1;
    sess.rows = [];
    sess.price_results = [];
    sess.updated = nowDateTime();
    sess.logs.push({
      time: nowTime(),
      text: `已完成工程「${ds.project}」本机规则选表与数据清洗：识别估算物资 ${ds.sources.length} 条、设计清册 ${ds.targets.length} 条。`,
    });
    sess.messages.push({
      role: 'assistant',
      text: `已完成「${ds.project}」数据清洗：从造价表提取实物设备材料 ${ds.sources.length} 条（自动排除安装定额子目 ${ds.excluded.length} 条），从设计清册提取 ${ds.targets.length} 条。可在右侧“清洗结果”核查，或点击“开始数量评审”继续。`,
      time: nowTime(),
    });
    sess.history.push({
      id: 'cp-' + crypto.randomBytes(3).toString('hex'),
      stage: 1,
      label: '清洗检查点',
      time: nowTime(),
    });
    this.bump();
    return sess;
  }

  advanceReview(): SessionData {
    const sess = this.activeSession;
    if (!sess.dataset) {
      this.loadFolder('35kV鲁纳输变电工程（内置样例）');
    }
    const ds = sess.dataset as ReturnType<typeof buildSampleDataset>;
    const rows = buildSampleReviewedRows();
    sess.rows = rows;
    sess.pairs = { '1': '101', '2': '102', '3': '103', '4': '104', '5': '105' };
    sess.stage = 3;
    sess.price_results = this.prices.compareSources(ds.sources as unknown as Array<Record<string, unknown>>) as unknown as Array<Record<string, unknown>>;
    const kbHits = this.knowledge.search('成套 电缆 钢管 数量核对', 4);
    sess.knowledge_used = kbHits as unknown as Array<Record<string, unknown>>;
    sess.updated = nowDateTime();
    sess.logs.push({
      time: nowTime(),
      text: `数量匹配与信息价核对完成：共生成 ${rows.length} 个核对单元，引用电力知识库 ${kbHits.length} 条规则。`,
    });
    sess.messages.push({
      role: 'assistant',
      text: `数量评审与信息价核对已完成：共 ${rows.length} 组核对单元（一致 2 项、基本一致 2 项、部分一致 1 项、不参与核对 1 项），并同步完成 ${sess.price_results.length} 项主材设备信息价偏差分级。请在右侧“数量评审”和“价格评审”页签查看明细。`,
      time: nowTime(),
    });
    sess.history.push({
      id: 'cp-' + crypto.randomBytes(3).toString('hex'),
      stage: 3,
      label: '数量与价格评审完成',
      time: nowTime(),
    });
    this.bump();
    return sess;
  }

  handleChat(textRaw: string): SessionData {
    const text = String(textRaw || '').trim();
    if (!text) throw new Error('消息内容不能为空');
    const sess = this.activeSession;
    sess.messages.push({ role: 'user', text, time: nowTime() });
    sess.updated = nowDateTime();

    if (text.startsWith('/技能 ')) {
      const rest = text.slice(4).trim();
      const sp = rest.indexOf(' ');
      const skillId = sp === -1 ? rest : rest.slice(0, sp).trim();
      const jsonStr = sp === -1 ? '{}' : rest.slice(sp + 1).trim();
      try {
        const input = JSON.parse(jsonStr || '{}');
        const out = this.skills.runCustomSkill(skillId, input);
        sess.messages.push({
          role: 'assistant',
          text: `已执行自定义技能 \`${skillId}\`：\n\`\`\`json\n${JSON.stringify(out, null, 2)}\n\`\`\``,
          time: nowTime(),
        });
      } catch (err) {
        sess.messages.push({
          role: 'assistant',
          text: `执行技能 \`${skillId}\` 失败：${(err as Error).message}`,
          time: nowTime(),
        });
      }
      this.bump();
      return sess;
    }

    if (/样例|示例|演示|清洗|开始评审|核对/.test(text) && !sess.dataset) {
      this.loadFolder('35kV鲁纳输变电工程（内置样例）');
      if (/评审|核对/.test(text)) {
        this.advanceReview();
      }
      return sess;
    }

    if (/评审|核对|继续/.test(text) && sess.dataset && sess.stage < 3) {
      return this.advanceReview();
    }

    const kbMatches = this.knowledge.search(text, 3);
    if (kbMatches.length) {
      sess.knowledge_used = kbMatches as unknown as Array<Record<string, unknown>>;
      const summary = kbMatches
        .map((k, idx) => `${idx + 1}. **${k.title}**（${k.category}）：${k.content.slice(0, 140)}${k.content.length > 140 ? '…' : ''}`)
        .join('\n');
      sess.messages.push({
        role: 'assistant',
        text: `根据电力知识库检索到以下相关规则与造价口径：\n${summary}\n\n如需加载内置示例工程体验完整清洗与数量/价格核对流程，可发送“加载示例工程并开始评审”或点击左下角选择工作空间。`,
        time: nowTime(),
      });
    } else {
      sess.messages.push({
        role: 'assistant',
        text: sess.dataset
          ? `当前工程「${sess.project}」处于阶段：${['等待资料', '已清洗', '数量评审中', '数量评审完成'][sess.stage] || '处理中'}。你可以发送“开始评审”执行匹配核对，或在右侧表格点击具体物资行发起修订。`
          : '你可以点击左下角“选择工作空间”加载内置示例工程（35kV鲁纳输变电工程），或直接询问电力物资配对、计量换算与信息价偏差规则。',
        time: nowTime(),
      });
    }
    this.bump();
    return sess;
  }

  buildStatePayload(user: PublicUser) {
    const sess = this.activeSession;
    const priceSlice = this.prices.prices.slice(0, 200);
    const anomalyCodes = priceSlice
      .filter(p => isPriceAnomaly(p.price, p.previous, this.prices.threshold))
      .map(p => p.code);

    return {
      project: sess.project,
      workspace: sess.workspace,
      session_id: sess.id,
      session_kind: sess.session_kind,
      dataset: sess.dataset,
      stage: sess.stage,
      running: this.running,
      pause: this.pause,
      scope: sess.scope,
      rows: sess.rows,
      pairs: sess.pairs,
      covers: sess.covers,
      messages: sess.messages,
      history: sess.history,
      logs: sess.logs,
      executions: sess.executions,
      prices: priceSlice,
      price_total: this.prices.prices.length,
      price_approved: this.prices.prices.filter(p => p.approved).length,
      price_blocks: this.prices.blocks,
      price_duplicates: this.prices.duplicates.slice(0, 30),
      price_duplicate_total: this.prices.duplicates.length,
      price_rejected: this.prices.rejected.slice(0, 30),
      price_rejected_total: this.prices.rejected.length,
      price_results: sess.price_results,
      price_picks: sess.price_picks,
      price_web_refs: sess.price_web_refs,
      price_checks: sess.price_checks,
      versions: this.prices.versions.map(v => ({
        id: v.id,
        time: v.time,
        period: v.period,
        rows: v.rows.length,
      })),
      drawing: this.drawingFields,
      drawing_conflicts: [],
      anomaly_codes: anomalyCodes,
      threshold: this.prices.threshold,
      cost_tax: '13%',
      error: sess.error,
      revision: this.revision,
      documents: sess.documents,
      artifacts: [],
      material_artifacts: sess.material_artifacts,
      knowledge_used: sess.knowledge_used,
      tizi: this.tizi.getSummary(),
      earthwork: this.earthwork.getStateSummary(),
      result_edits: sess.result_edits,
      last_edit: sess.last_edit,
      edit_mode: sess.edit_mode,
      approval: sess.approval,
      config: {
        mode: this.config.mode,
        base_url: this.config.base_url,
        model: this.config.model,
        batch: this.config.batch,
        web_search: this.config.web_search,
        profile: this.config.profile,
        has_key: Boolean(this.config.api_key),
      },
      quota: [],
      quota_draft: null,
      models: this.models.map(m => ({
        id: m.id,
        label: m.label,
        base_url: m.base_url,
        model: m.model,
        has_key: Boolean(m.api_key),
        ok: m.ok,
        error: m.error,
        concurrency: m.concurrency,
        rpm: m.rpm,
        active: m.active,
      })),
      vision_config: {
        base_url: this.visionConfig.base_url,
        model: this.visionConfig.model,
        has_key: Boolean(this.visionConfig.api_key),
        reuse_active_multimodal: this.visionConfig.reuse_active_multimodal,
        active_multimodal_ready: false,
        effective_vision_model: this.visionConfig.model,
      },
      knowledge_entries: this.knowledge.list(),
      skill_files: user.admin ? this.skills.describeRuleSkills() : [],
      skill_versions: user.admin ? this.skills.ruleVersions : [],
      user,
      sessions: this.listSessions(),
      default_folder: (sess.dataset as { origin?: string } | null)?.origin || '35kV鲁纳输变电工程（内置样例）',
      app_id: 'power-cost-agent-platform',
      version: this.appVersion,
      server_revision: this.serverRevision,
    };
  }
}
