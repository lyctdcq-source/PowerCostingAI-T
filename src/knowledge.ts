import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export const CUSTOM_RULES = '自定义规则';
export const STANDARD = '规范文件';

export interface KnowledgeEntry {
  id: string;
  title: string;
  content: string;
  source: string;
  location: string;
  category: string;
  approved: number;
  active: number;
  version: number;
  updated: string;
  kind: string;
  standard: string;
  clause: string;
  edition: string;
}

export interface KnowledgeRevision {
  version: number;
  updated: string;
  entry: KnowledgeEntry;
}

function nowText(): string {
  return new Date().toISOString().replace('T', ' ').slice(0, 19);
}

export function extractTokens(text: string): string[] {
  const lower = String(text || '').toLowerCase();
  const out: string[] = [];
  const asciiMatches = lower.match(/[a-z0-9]+(?:[./-][a-z0-9]+)*/g);
  if (asciiMatches) out.push(...asciiMatches);
  const cjkSegments = lower.match(/[\u4e00-\u9fff]+/g);
  if (cjkSegments) {
    for (const seg of cjkSegments) {
      if (seg.length === 1) {
        out.push(seg);
      } else {
        for (let i = 0; i < seg.length - 1; i++) {
          out.push(seg.slice(i, i + 2));
        }
      }
    }
  }
  return out;
}

export function citation(e: Partial<KnowledgeEntry>): string {
  if (e.kind === STANDARD) {
    const clause = String(e.clause || '');
    const label = /^(表|附录|前言|引言)/.test(clause)
      ? clause
      : clause.startsWith('条文说明 ')
        ? `条文说明第${clause.slice(5)}条`
        : `第${clause}条`;
    return `${e.standard || ''}《${e.source || ''}》${label}${e.edition ? `（${e.edition}版）` : ''}`;
  }
  return `${e.source || ''}${e.location ? ` / ${e.location}` : ''}`;
}

const RESEARCH_RULES: Array<[string, string, string]> = [
  ['物资主体与规格优先', '匹配必须先判断物资主体、电压等级、型号、芯数、截面、铠装、材质及新旧工程对象。附件不得冒充主材；数量相同不能证明物资同一。', '物资同一性'],
  ['数量核对四档口径', '一致：主体同一且单位相同或明确可精确换算，数量差异不超过1%。基本一致：主体一致，单位或包装写法有差异但换算后一致，或属于一对多包含关系。部分一致：主体一致但数量差异超过1%或无法可靠换算。不一致：主体不同或单侧无对应。', '数量核对'],
  ['铜母排长度重量换算', '方案示例：TMY-50×5，截面积250mm²，按铜密度8900kg/m³计算，250×8900÷1000000=2.225kg/m。每次换算输出完整算式。实际截面与材质须核实；经验估算参数只作说明，不参与配对打分。', '计量换算'],
  ['包装及成套关系', '网线305m/箱时，1箱=305m；蓄电池104只=1组只是方案举例，必须有具体成套组成依据。成套物资按每串件数×串数进行拆项补配，不可跨工程套用数量。', '成套包装'],
  ['价格口径与出处', '信息价必须保留文件、发布机构、期次、区域、税口径、交货口径、单位、页码及条目。口径无法对齐时禁止直接比较。相近规格与推算价格只作参考，不视为完全对应正式价格。', '信息价'],
  ['价格偏差默认分级', '偏差率=(造价单价－信息价)÷信息价×100%。绝对偏差≤2%一致，2%～5%基本一致，5%～10%偏差，超过10%显著偏差。阈值可经业务确认调整。', '价格核对'],
  ['架空线路图纸交叉校核', '各耐张段长度之和等于线路总长；地形比例合计100%；各塔型基数之和等于总基数；单基塔重×基数核对总塔材量；基础数量与杆塔基数及塔腿数核对；接地装置套数与杆塔基数核对。冲突字段须人工确认并溯源到图纸。', '图纸校核'],
  ['价格库审核发布规则', '新期次价格应完成映射、环比和同比变动分析、异常预警、人工审核后再发布版本。推算价必须显式标注。版本发布后服务价格核对，并支持回退和出处追踪。', '价格库'],
];

export class KnowledgeStore {
  private entries = new Map<string, KnowledgeEntry>();
  private index = new Map<string, Map<string, number>>();
  private revisions = new Map<string, KnowledgeRevision[]>();

  constructor(rootDir: string) {
    this.seed(rootDir);
  }

  seed(rootDir: string): number {
    let count = 0;
    for (const [title, content, category] of RESEARCH_RULES) {
      const id = 'research-' + crypto.createHash('sha256').update(title).digest('hex').slice(0, 8);
      if (this.entries.has(id)) continue;
      this.save({
        id,
        title,
        content,
        source: CUSTOM_RULES,
        location: '',
        category,
        approved: 0,
        active: 1,
        kind: CUSTOM_RULES,
      });
      count++;
    }
    const builtinPath = path.join(rootDir, 'domain_knowledge', 'kb_custom_rules.json');
    if (fs.existsSync(builtinPath)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(builtinPath, 'utf-8')) as {
          location?: string;
          entries?: Array<{ title: string; content: string; category: string }>;
        };
        for (const item of parsed.entries || []) {
          const id = 'kb-' + crypto.createHash('sha256').update(item.title).digest('hex').slice(0, 10);
          if (this.entries.has(id)) continue;
          this.save({
            id,
            title: item.title,
            content: item.content,
            source: CUSTOM_RULES,
            location: parsed.location || '电力造价领域知识库',
            category: item.category || '电力物资',
            approved: 0,
            active: 1,
            kind: CUSTOM_RULES,
          });
          count++;
        }
      } catch {
        // Ignore malformed optional builtin rules file
      }
    }
    return count;
  }

  get(id: string): KnowledgeEntry | null {
    const item = this.entries.get(id);
    return item ? { ...item } : null;
  }

  list(): KnowledgeEntry[] {
    return Array.from(this.entries.values())
      .map(e => ({ ...e }))
      .sort((a, b) => b.updated.localeCompare(a.updated) || a.title.localeCompare(b.title, 'zh-CN'));
  }

  save(input: Partial<KnowledgeEntry> & Record<string, unknown>): KnowledgeEntry {
    const title = String(input.title || '').trim();
    const content = String(input.content || '').trim();
    const source = String(input.source || '').trim();
    if (!title || !content || !source) {
      throw new Error('知识标题、正文和来源必填');
    }
    if (content.length > 24000) {
      throw new Error('单条知识超过24000字，请拆分');
    }
    const kind = String(input.kind || CUSTOM_RULES);
    if (kind !== CUSTOM_RULES && kind !== STANDARD) {
      throw new Error('知识类型须为自定义规则或规范文件');
    }
    const standard = kind === STANDARD ? String(input.standard || '').trim() : '';
    const clause = kind === STANDARD ? String(input.clause || '').trim() : '';
    const edition = kind === STANDARD ? String(input.edition || '').trim() : '';
    if (kind === STANDARD && (!standard || !clause)) {
      throw new Error('规范文件须填写标准号和条款号');
    }
    const id = String(input.id || crypto.randomBytes(6).toString('hex'));
    const old = this.entries.get(id);
    const updated = nowText();
    if (old) {
      const list = this.revisions.get(id) || [];
      list.push({ version: old.version, updated, entry: { ...old } });
      this.revisions.set(id, list);
    }
    const entry: KnowledgeEntry = {
      id,
      title,
      content,
      source,
      location: String(input.location || ''),
      category: String(input.category || '电力物资'),
      approved: input.approved ? 1 : 0,
      active: input.active === undefined ? 1 : input.active ? 1 : 0,
      version: old ? old.version + 1 : 1,
      updated,
      kind,
      standard,
      clause,
      edition,
    };
    this.entries.set(id, entry);

    const freq = new Map<string, number>();
    const combined = [entry.standard, entry.clause, entry.title, entry.category, entry.content].join(' ');
    for (const tok of extractTokens(combined)) {
      freq.set(tok, (freq.get(tok) || 0) + 1);
    }
    this.index.set(id, freq);
    return { ...entry };
  }

  search(query: string, limit = 8, kind?: string | null): KnowledgeEntry[] {
    const qTokens = extractTokens(query);
    if (!qTokens.length) return [];
    const qCounts = new Map<string, number>();
    for (const tok of qTokens) {
      qCounts.set(tok, (qCounts.get(tok) || 0) + 1);
    }
    const topWords = Array.from(qCounts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 100);

    const scored: Array<{ entry: KnowledgeEntry; score: number }> = [];
    for (const [id, entry] of this.entries.entries()) {
      if (!entry.active) continue;
      if (kind && entry.kind !== kind) continue;
      const docFreq = this.index.get(id);
      if (!docFreq) continue;
      let score = 0;
      for (const [word, qWeight] of topWords) {
        const tf = docFreq.get(word) || 0;
        if (tf > 0) {
          score += qWeight * (1 + Math.log1p(tf));
        }
      }
      if (entry.title.toLowerCase().includes(String(query || '').trim().toLowerCase())) {
        score += 5;
      }
      if (score > 0) {
        scored.push({ entry: { ...entry }, score });
      }
    }
    return scored
      .sort((a, b) => b.score - a.score || b.entry.approved - a.entry.approved)
      .slice(0, Math.max(1, limit))
      .map(s => s.entry);
  }

  history(id: string): KnowledgeRevision[] {
    return (this.revisions.get(id) || [])
      .slice()
      .sort((a, b) => b.version - a.version)
      .map(r => ({ ...r, entry: { ...r.entry } }));
  }
}
