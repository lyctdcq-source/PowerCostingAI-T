import crypto from 'node:crypto';

export interface RedactTaskSummary {
  id: string;
  name: string;
}

const CATEGORIES = [
  { id: 'company', label: '单位与企业名称' },
  { id: 'project', label: '工程与站点名称' },
  { id: 'location', label: '行政区划与地名' },
  { id: 'person', label: '人员姓名与签字' },
  { id: 'stamp', label: '印章与注册执业章' },
  { id: 'contact', label: '电话、邮箱与证件号' },
  { id: 'coord', label: '控制点坐标与图签编号' },
];

export class RedactWorkspace {
  private activeTaskId = 'task-default';
  private tasks = new Map<string, {
    name: string;
    settings: { output_dir: string; extra_keywords: string; desensitize_filenames: boolean };
    history: Array<{ role: string; text: string; time: string }>;
    keywords: string[];
  }>();

  private job = {
    running: false,
    kind: '',
    phase: '',
    current: 0,
    total: 0,
    percent: 0,
    error: '',
    id: 0,
  };

  private llmEnabled = true;

  constructor() {
    this.tasks.set(this.activeTaskId, {
      name: '施工图交付前脱敏（默认任务）',
      settings: {
        output_dir: '',
        extra_keywords: '',
        desensitize_filenames: true,
      },
      history: [
        {
          role: 'assistant',
          text: '本地脱敏工作台已就绪。支持 PDF、Excel (.xlsx/.xls)、Word (.docx) 图签、印章、签名及敏感词脱敏与二次问答修订。',
          time: new Date().toTimeString().slice(0, 8),
        },
      ],
      keywords: [],
    });
  }

  getJob() {
    return { ...this.job };
  }

  getPublicState() {
    const task = this.tasks.get(this.activeTaskId)!;
    return {
      task_id: this.activeTaskId,
      tasks: Array.from(this.tasks.entries()).map(([id, t]) => ({ id, name: t.name })),
      format: 'pdf',
      file: '',
      name: '',
      page_count: 0,
      metadata: {},
      has_scan: false,
      pages: [],
      items: [],
      clusters: [],
      keywords: [...task.keywords],
      deleted_pages: [],
      output: '',
      target_output: '',
      report: null,
      selected_index: 0,
      settings: { ...task.settings },
      history: [...task.history],
      llm: {
        installed: false,
        state: 'stopped',
        enabled: this.llmEnabled,
        model: '内置规则与关键词脱敏引擎',
        message: '规则脱敏引擎已就绪',
      },
      job: { ...this.job },
      batch: null,
      categories: CATEGORIES,
    };
  }

  createTask(nameRaw: string) {
    const name = String(nameRaw || '').trim() || '新建脱敏任务';
    const id = 'task-' + crypto.randomBytes(4).toString('hex');
    this.tasks.set(id, {
      name,
      settings: { output_dir: '', extra_keywords: '', desensitize_filenames: true },
      history: [
        {
          role: 'assistant',
          text: `已创建脱敏任务「${name}」，请选择待脱敏文件或输入敏感词规则。`,
          time: new Date().toTimeString().slice(0, 8),
        },
      ],
      keywords: [],
    });
    this.activeTaskId = id;
    return this.getPublicState();
  }

  openTask(taskId: string) {
    if (!this.tasks.has(taskId)) throw new Error('未找到指定的脱敏任务');
    this.activeTaskId = taskId;
    return this.getPublicState();
  }

  updateSettings(patch: Record<string, unknown>) {
    const task = this.tasks.get(this.activeTaskId)!;
    if (typeof patch.output_dir === 'string') task.settings.output_dir = patch.output_dir.trim();
    if (typeof patch.extra_keywords === 'string') {
      task.settings.extra_keywords = patch.extra_keywords;
      task.keywords = patch.extra_keywords
        .split(/[,，、;\n]+/)
        .map(s => s.trim())
        .filter(Boolean);
    }
    if (typeof patch.desensitize_filenames === 'boolean') {
      task.settings.desensitize_filenames = patch.desensitize_filenames;
    }
    if (typeof patch.llm_enabled === 'boolean') {
      this.llmEnabled = patch.llm_enabled;
    }
    return this.getPublicState();
  }

  chat(textRaw: string) {
    const text = String(textRaw || '').trim();
    if (!text) throw new Error('请输入二次脱敏指令');
    const task = this.tasks.get(this.activeTaskId)!;
    const now = new Date().toTimeString().slice(0, 8);
    task.history.push({ role: 'user', text, time: now });
    const kwMatch = text.match(/[“"]([^”"]+)[”"]/);
    if (kwMatch && kwMatch[1] && !task.keywords.includes(kwMatch[1])) {
      task.keywords.push(kwMatch[1]);
    }
    const reply = kwMatch
      ? `已将敏感词「${kwMatch[1]}」加入当前脱敏规则词表（共 ${task.keywords.length} 项），导入文档执行脱敏时将自动抹除匹配区域与文档属性。`
      : `已记录脱敏指令：「${text}」。当前任务规则已更新，选择待脱敏文件后即可按该策略批量处理。`;
    task.history.push({ role: 'assistant', text: reply, time: now });
    return { ok: true, reply, state: this.getPublicState() };
  }
}
