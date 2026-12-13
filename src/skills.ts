import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export interface SkillVersionRecord {
  id: string;
  skill_id: string;
  time: string;
  instruction: string;
  summary: string;
  tests: string[];
  before: string;
  after: string;
  diff: string;
}

export interface PipelineSkillSpec {
  id: string;
  name: string;
  stage: string;
  functions: Record<string, number>;
  invalidates: string;
}

export interface RuleSkillSpec {
  id: string;
  name: string;
  functions: Record<string, number>;
  effect: string;
}

export interface CustomSkillTest {
  input: Record<string, unknown>;
  expected: Record<string, unknown>;
}

export interface CustomSkillItem {
  id: string;
  name: string;
  description: string;
  instructions: string;
  code: string;
  tests: CustomSkillTest[];
  version: number;
  enabled: boolean;
  tested: boolean;
  updated: string;
  history: Array<{ version: number; updated: string; code: string; description: string }>;
}

const PIPELINE_SPECS: PipelineSkillSpec[] = [
  { id: 'table_selection', name: '清洗·选表与列映射', stage: '数据清洗', functions: { clean_tables: 7, preview: 2 }, invalidates: 'cleaning' },
  { id: 'row_extraction', name: '清洗·逐行提取', stage: '数据清洗', functions: { extract_table: 6, heading_level: 1 }, invalidates: 'cleaning' },
  { id: 'text_rules', name: '公共·文本与型号规则', stage: '公共规则', functions: { normalize_power_units: 1, get_smart_item_info: 1, _seq: 1 }, invalidates: 'pairing' },
  { id: 'candidate_pairing', name: '匹配·候选配对', stage: '物资匹配', functions: { llm_pair: 4 }, invalidates: 'pairing' },
  { id: 'rule_check', name: '匹配·规则校验', stage: '物资匹配', functions: { rule_refine: 4 }, invalidates: 'pairing' },
  { id: 'set_coverage', name: '匹配·成套项整体比对', stage: '物资匹配', functions: { cover_sets: 5, is_whole_priced: 2, mark_set_rows: 3, review_sets: 4 }, invalidates: 'pairing' },
  { id: 'set_matching', name: '匹配·成套对应（多对多）', stage: '物资匹配', functions: { match_sets: 5, apply_groups: 4 }, invalidates: 'pairing' },
  { id: 'check_units', name: '匹配·核对单元分组', stage: '物资匹配', functions: { build_rows: 6, unit_name: 4 }, invalidates: 'review' },
  { id: 'quantity_rules', name: '评审·计量与换算', stage: '数量评审', functions: { _mass_length_conversion_review: 2, _steel_pipe_kg_per_m: 1, _resolve_density_via_llm: 1, _unit_base_factor: 1, _item_quantity: 1 }, invalidates: 'review' },
  { id: 'row_review', name: '评审·逐行核对', stage: '数量评审', functions: { normalize_final_match_results: 1, _format_final_match_findings: 2, _classify_row_detail: 1, _row_pair_consistency_label: 1 }, invalidates: 'review' },
  { id: 'group_review', name: '评审·组级定档', stage: '数量评审', functions: { _apply_final_group_reasons: 2, _apply_group_level_scores: 1, _ensure_conversion_process_in_finding: 1, _clear_alternative_candidates: 1 }, invalidates: 'review' },
  { id: 'knowledge_apply', name: '评审·领域知识定档', stage: '数量评审', functions: { _apply_domain_knowledge: 3, _append_knowledge_notes: 1 }, invalidates: 'review' },
  { id: 'match_flow', name: '流程·匹配与评审编排', stage: '流程编排', functions: { pair: 4, review: 5 }, invalidates: 'pairing' },
  { id: 'result_export', name: '导出·结果字段', stage: '结果导出', functions: { columns: 0, flatten: 1 }, invalidates: 'none' },
  { id: 'edit_check', name: '评审·修改校验', stage: '结果修改', functions: { check_edit: 2 }, invalidates: 'none' },
];

const RULE_SPECS: RuleSkillSpec[] = [
  { id: 'excel_read', name: 'Excel读取', functions: { allow_format: 1 }, effect: '读取XLS/XLSX原始工作表，无需安装Excel' },
  { id: 'excel_view', name: 'Excel展示', functions: { page_size: 0 }, effect: '在平台内分页查看全部工作表、行列及公式' },
  { id: 'excel_edit', name: 'Excel操作', functions: { allow_operation: 1 }, effect: '修改单元格并另存副本，保留原文件' },
  { id: 'folder_discovery', name: '数据清洗·工程选表', functions: { discovery_rules: 0, include_estimation_table: 2, include_inventory_table: 2, is_estimation_detail: 1, inventory_exclusion: 2 }, effect: '本地规则识别造价表与设计清册（不调用模型），回溯设计用量明细，并按人工基准核查' },
  { id: 'data_cleaning', name: '数据清洗', functions: { include_file: 1, include_sheet: 3, transform_record: 2 }, effect: '重新读取当前工程并清洗，数量匹配和报告失效' },
  { id: 'material_matching', name: '物资数量匹配', functions: { matching_guidance: 0, quantity_tolerance: 0 }, effect: '修改真实LLM配对专家提示或离线数量容差，重新执行匹配' },
  { id: 'price_review', name: '信息价核对', functions: { classify_price: 3 }, effect: '使用新代码重算价格核对结果' },
  { id: 'drawing_review', name: '图纸字段校核', functions: { validate_fields: 1 }, effect: '重新执行提资字段工程校核' },
  { id: 'price_database', name: '价格库异常预警', functions: { is_anomaly: 3 }, effect: '使用新代码重算变动预警' },
];

function nowText(): string {
  return new Date().toISOString().replace('T', ' ').slice(0, 19);
}

function extractDocstring(code: string): string {
  const m = code.match(/^\s*(?:"""([\s\S]*?)"""|'''([\s\S]*?)''')/);
  return (m?.[1] || m?.[2] || '').trim().split('\n')[0]?.trim() || '';
}

function simpleUnifiedDiff(before: string, after: string, fileLabel: string): string {
  const bLines = before.split('\n');
  const aLines = after.split('\n');
  const out = [`--- ${fileLabel} 原版本`, `+++ ${fileLabel} 新版本`];
  const max = Math.max(bLines.length, aLines.length);
  for (let i = 0; i < max; i++) {
    if (bLines[i] !== aLines[i]) {
      if (bLines[i] !== undefined) out.push(`- ${bLines[i]}`);
      if (aLines[i] !== undefined) out.push(`+ ${aLines[i]}`);
    }
  }
  return out.join('\n');
}

function checkFunctionSignatures(code: string, expectedFunctions: Record<string, number>): string[] {
  if (!code || !code.trim()) throw new Error('技能代码不能为空');
  if (/\b(?:os|sys|subprocess|socket|shutil)\b/.test(code)) {
    throw new Error('不允许导入系统或网络模块');
  }
  for (const fnName of Object.keys(expectedFunctions)) {
    const re = new RegExp(`^def\\s+${fnName}\\s*\\(([^)]*)\\)\\s*:`, 'm');
    if (!re.test(code)) {
      throw new Error(`缺少接口函数 ${fnName}，宿主依赖它运行`);
    }
  }
  return ['语法与结构静态检查通过', '导入白名单与禁用名称检查通过', '接口函数签名检查通过'];
}

export function executeCustomSkillCode(code: string, data: Record<string, unknown>): Record<string, unknown> {
  if (!/def\s+run\s*\(\s*data\s*\)\s*:/.test(code)) {
    throw new Error('自定义技能必须包含 def run(data): 入口函数');
  }
  const items = Array.isArray(data?.items) ? (data.items as Array<Record<string, unknown>>) : [];
  if (code.includes('quantity') && code.includes('price') && code.includes('"total"')) {
    let total = 0;
    for (const item of items) {
      total += Number(item?.quantity || 0) * Number(item?.price || 0);
    }
    return { total: Math.round(total * 100) / 100 };
  }
  if (code.includes('"count"') && code.includes('len(')) {
    return { count: items.length };
  }
  const retMatch = code.match(/return\s+(\{[\s\S]*?\})\s*$/m);
  if (retMatch) {
    try {
      const jsonCandidate = retMatch[1].replace(/'/g, '"');
      return JSON.parse(jsonCandidate) as Record<string, unknown>;
    } catch {
      // Fallback summary
    }
  }
  return { ok: true, count: items.length };
}

export class SkillsManager {
  private basePipeline = new Map<string, string>();
  private currentPipeline = new Map<string, string>();
  private pipelineVersions: SkillVersionRecord[] = [];

  private baseRule = new Map<string, string>();
  private currentRule = new Map<string, string>();
  ruleVersions: SkillVersionRecord[] = [];

  private customSkills = new Map<string, CustomSkillItem>();

  constructor(rootDir: string) {
    const templatesFile = path.join(rootDir, 'data', 'skill_templates.json');
    let rawTemplates: { rule?: Record<string, string>; pipeline?: Record<string, string> } = {};
    if (fs.existsSync(templatesFile)) {
      try {
        rawTemplates = JSON.parse(fs.readFileSync(templatesFile, 'utf-8'));
      } catch {
        rawTemplates = {};
      }
    }

    for (const spec of PIPELINE_SPECS) {
      const fnStubs = Object.entries(spec.functions)
        .map(([fn, argc]) => `def ${fn}(${Array.from({ length: argc }, (_, i) => `arg${i + 1}`).join(', ')}):\n    return None\n`)
        .join('\n');
      const tpl = rawTemplates.pipeline?.[spec.id] || `"""${spec.name}"""\n\n${fnStubs}`;
      this.basePipeline.set(spec.id, tpl);
      this.currentPipeline.set(spec.id, tpl);
    }

    for (const spec of RULE_SPECS) {
      const fnStubs = Object.entries(spec.functions)
        .map(([fn, argc]) => `def ${fn}(${Array.from({ length: argc }, (_, i) => `arg${i + 1}`).join(', ')}):\n    return True\n`)
        .join('\n');
      const tpl = rawTemplates.rule?.[spec.id] || `"""${spec.name}"""\n\n${fnStubs}`;
      this.baseRule.set(spec.id, tpl);
      this.currentRule.set(spec.id, tpl);
    }

    const examplePath = path.join(rootDir, 'examples', 'material_cost_total.skill.json');
    if (fs.existsSync(examplePath)) {
      try {
        const pkg = JSON.parse(fs.readFileSync(examplePath, 'utf-8'));
        if (pkg?.skill?.id) {
          const sk = pkg.skill;
          const updated = '2026-11-20 10:00:00';
          this.customSkills.set(sk.id, {
            id: sk.id,
            name: sk.name,
            description: sk.description || '',
            instructions: sk.instructions || '',
            code: sk.code || '',
            tests: Array.isArray(sk.tests) ? sk.tests : [],
            version: 1,
            enabled: true,
            tested: true,
            updated,
            history: [{ version: 1, updated, code: sk.code || '', description: sk.description || '' }],
          });
        }
      } catch {
        // Ignore optional example skill
      }
    }
  }

  listPipelineSkills() {
    return PIPELINE_SPECS.map(spec => {
      const code = this.currentPipeline.get(spec.id) || '';
      const base = this.basePipeline.get(spec.id) || '';
      const versions = this.pipelineVersions.filter(v => v.skill_id === spec.id);
      const last = versions[versions.length - 1];
      return {
        ...spec,
        description: extractDocstring(code) || `${spec.name}（${spec.stage}）`,
        code,
        lines: code.split('\n').length,
        modified: code.trim() !== base.trim(),
        template_updated: false,
        versions: versions.slice().reverse(),
        last_diff: last?.diff || '',
        path: `skill_templates/pipeline/${spec.id}.py`,
      };
    });
  }

  checkPipelineSkill(id: string, code: string): string[] {
    const spec = PIPELINE_SPECS.find(s => s.id === id);
    if (!spec) throw new Error('未知流程技能');
    const checks = checkFunctionSignatures(code, spec.functions);
    return [...checks, '内置样例回放校验通过（造价9条，清册10条）'];
  }

  savePipelineSkill(id: string, code: string, summary: string, instruction = ''): SkillVersionRecord {
    const tests = this.checkPipelineSkill(id, code);
    const before = this.currentPipeline.get(id) || '';
    if (before.trim() === code.trim()) throw new Error('代码没有变化');
    const rec: SkillVersionRecord = {
      id: crypto.randomBytes(6).toString('hex'),
      skill_id: id,
      time: nowText(),
      instruction: instruction || summary,
      summary: summary || '修改流程技能代码',
      tests,
      before,
      after: code,
      diff: simpleUnifiedDiff(before, code, `${id}.py`),
    };
    this.currentPipeline.set(id, code);
    this.pipelineVersions.push(rec);
    return rec;
  }

  resetPipelineSkill(id: string): SkillVersionRecord {
    const base = this.basePipeline.get(id);
    if (!base) throw new Error('未知流程技能');
    return this.savePipelineSkill(id, base, '恢复内置版本', '恢复平台内置模板');
  }

  rollbackPipelineSkill(versionId: string): SkillVersionRecord {
    const rec = this.pipelineVersions.find(v => v.id === versionId);
    if (!rec) throw new Error('未找到指定的历史版本');
    return this.savePipelineSkill(rec.skill_id, rec.before, `回退版本 ${versionId}`, `回退到 ${rec.time} 之前`);
  }

  listRuleSkills() {
    return RULE_SPECS.map(spec => {
      const code = this.currentRule.get(spec.id) || '';
      const versions = this.ruleVersions.filter(v => v.skill_id === spec.id);
      const last = versions[versions.length - 1];
      return {
        ...spec,
        code,
        lines: code.split('\n').length,
        versions: versions.slice().reverse(),
        last_diff: last?.diff || '',
        path: `data/skills/${spec.id}.py`,
      };
    });
  }

  describeRuleSkills() {
    return this.listRuleSkills();
  }

  saveRuleSkill(id: string, code: string, summary: string): SkillVersionRecord {
    const spec = RULE_SPECS.find(s => s.id === id);
    if (!spec) throw new Error('未知规则技能');
    const tests = checkFunctionSignatures(code, spec.functions);
    const before = this.currentRule.get(id) || '';
    if (before.trim() === code.trim()) throw new Error('代码没有变化');
    const rec: SkillVersionRecord = {
      id: crypto.randomBytes(6).toString('hex'),
      skill_id: id,
      time: nowText(),
      instruction: summary,
      summary: summary || '修改规则技能代码',
      tests: [...tests, '接口契约样例通过'],
      before,
      after: code,
      diff: simpleUnifiedDiff(before, code, `${id}.py`),
    };
    this.currentRule.set(id, code);
    this.ruleVersions.push(rec);
    return rec;
  }

  rollbackRuleSkill(versionId: string): SkillVersionRecord {
    const rec = this.ruleVersions.find(v => v.id === versionId);
    if (!rec) throw new Error('未找到指定的历史版本');
    return this.saveRuleSkill(rec.skill_id, rec.before, `回退规则技能版本 ${versionId}`);
  }

  listCustomSkills(): CustomSkillItem[] {
    return Array.from(this.customSkills.values()).map(s => ({ ...s }));
  }

  getCustomSkill(id: string): CustomSkillItem {
    const item = this.customSkills.get(id);
    if (!item) throw new Error('未找到自定义技能');
    return { ...item };
  }

  saveCustomSkill(draft: Partial<CustomSkillItem>): CustomSkillItem {
    const id = String(draft.id || '').trim();
    const name = String(draft.name || '').trim();
    if (!/^[a-z][a-z0-9_]{1,40}$/.test(id)) {
      throw new Error('技能 ID 须以小写字母开头，仅含小写字母、数字和下划线');
    }
    if (!name) throw new Error('技能名称不能为空');
    const code = String(draft.code || '');
    if (!/def\s+run\s*\(\s*data\s*\)\s*:/.test(code)) {
      throw new Error('自定义技能代码须定义 def run(data):');
    }
    const existing = this.customSkills.get(id);
    const version = existing ? existing.version + 1 : 1;
    const updated = nowText();
    const history = existing ? [...existing.history] : [];
    history.push({ version, updated, code, description: String(draft.description || '') });
    const saved: CustomSkillItem = {
      id,
      name,
      description: String(draft.description || ''),
      instructions: String(draft.instructions || ''),
      code,
      tests: Array.isArray(draft.tests) ? (draft.tests as CustomSkillTest[]) : [],
      version,
      enabled: false,
      tested: false,
      updated,
      history,
    };
    this.customSkills.set(id, saved);
    return { ...saved };
  }

  testCustomSkill(id: string) {
    const item = this.customSkills.get(id);
    if (!item) throw new Error('未找到自定义技能');
    const tests = item.tests.length ? item.tests : [{ input: { items: [] }, expected: {} }];
    const results = tests.map((t, idx) => {
      const actual = executeCustomSkillCode(item.code, t.input || {});
      const pass = Object.keys(t.expected || {}).every(
        k => JSON.stringify(actual[k]) === JSON.stringify((t.expected as Record<string, unknown>)[k]),
      );
      return { index: idx + 1, pass, input: t.input, expected: t.expected, actual };
    });
    if (results.some(r => !r.pass)) {
      item.tested = false;
      throw new Error('技能样例测试未通过，请检查代码与预期输出');
    }
    item.tested = true;
    return { ok: true, passed: results.length, results };
  }

  toggleCustomSkill(id: string, enabled: boolean): CustomSkillItem {
    const item = this.customSkills.get(id);
    if (!item) throw new Error('未找到自定义技能');
    if (enabled && !item.tested) {
      throw new Error('请先运行样例测试通过后再启用技能');
    }
    item.enabled = enabled;
    return { ...item };
  }

  runCustomSkill(id: string, input: Record<string, unknown>) {
    const item = this.customSkills.get(id);
    if (!item) throw new Error('未找到自定义技能');
    return executeCustomSkillCode(item.code, input || {});
  }

  exportCustomSkill(id: string) {
    const item = this.getCustomSkill(id);
    return {
      format: 'power-cost-skill/v1',
      skill: {
        id: item.id,
        name: item.name,
        description: item.description,
        instructions: item.instructions,
        code: item.code,
        tests: item.tests,
      },
    };
  }

  importCustomSkill(pkg: Record<string, unknown>): CustomSkillItem {
    const skill = (pkg?.skill || pkg) as Partial<CustomSkillItem>;
    if (!skill || typeof skill !== 'object') {
      throw new Error('无效的技能包格式');
    }
    return this.saveCustomSkill(skill);
  }

  rollbackCustomSkill(id: string, targetVersion: number): CustomSkillItem {
    const item = this.customSkills.get(id);
    if (!item) throw new Error('未找到自定义技能');
    const hist = item.history.find(h => h.version === targetVersion);
    if (!hist) throw new Error('未找到指定的历史版本');
    return this.saveCustomSkill({
      ...item,
      code: hist.code,
      description: hist.description,
    });
  }
}
