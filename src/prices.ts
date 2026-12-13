import crypto from 'node:crypto';

export interface PriceItem {
  code: string;
  name: string;
  spec: string;
  unit: string;
  price: number;
  previous: number;
  tax: string;
  tax_rate: number;
  basis: string;
  delivery: string;
  region: string;
  period: string;
  source: string;
  publisher: string;
  row: number;
  page: string;
  block: number;
  block_id: string;
  block_label: string;
  block_title: string;
  category: string;
  approved: boolean;
  inferred?: boolean;
}

export interface PriceBlock {
  id: number;
  block_id: string;
  title: string;
  suggestion: string;
  file: string;
  sheet: string;
  period: string;
  region: string;
  tax: string;
  tax_rate: number;
  delivery: string;
  count: number;
  rows: number;
  first_row: number;
  last_row: number;
  approved: number;
  label: string;
  label_auto: boolean;
}

export interface PriceVersion {
  id: number;
  version_key: string;
  time: string;
  period: string;
  rows: PriceItem[];
}

export interface PriceComparisonRow {
  source_id: string;
  name: string;
  spec: string;
  unit: string;
  estimate_price: number;
  ref_code: string;
  ref_name: string;
  ref_spec: string;
  ref_unit: string;
  ref_price: number;
  diff_pct: number;
  delta: number | null;
  band: '一致' | '基本一致' | '偏差' | '显著偏差' | '无对应条目';
  direction: '' | '偏高' | '偏低';
  status: string;
  grade: 'A' | 'B' | 'C' | '';
  cost_price: number;
  cost_tax: string;
  ref_value: number | null;
  audited: number | null;
  adjust: number | null;
  reason: string;
  group: string;
  source: string;
  item: {
    source_id: string;
    name: string;
    spec: string;
    unit: string;
    price: number;
    supply: string;
    group: string;
    price_basis: string;
  };
  reference: PriceItem | null;
  candidates: PriceItem[];
}

function nowText(): string {
  return new Date().toISOString().replace('T', ' ').slice(0, 19);
}

export function isPriceAnomaly(current: number, previous: number, thresholdPct = 15): boolean {
  if (!Number.isFinite(current) || !Number.isFinite(previous) || previous <= 0) return false;
  const pct = Math.abs(((current - previous) / previous) * 100);
  return pct > thresholdPct;
}

export function classifyPriceDeviation(
  diffPct: number,
  threshold = 10,
  group = '一般材料',
): '一致' | '基本一致' | '偏差' | '显著偏差' {
  const abs = Math.abs(diffPct);
  const tight = group === '大宗金属材料' ? 1.5 : 2.0;
  const mid = group === '大宗金属材料' ? 4.0 : 5.0;
  const high = Math.max(mid + 1, threshold);
  if (abs <= tight) return '一致';
  if (abs <= mid) return '基本一致';
  if (abs <= high) return '偏差';
  return '显著偏差';
}

const SEED_PRICES: PriceItem[] = [
  {
    code: 'YN-2026Q3-001',
    name: '电力电缆',
    spec: 'ZR-YJV22-0.6/1kV-2×10',
    unit: 'km',
    price: 51200,
    previous: 49800,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 18,
    page: 'P18',
    block: 1,
    block_id: '1',
    block_label: '主配网电缆·10kV及以下',
    block_title: '电力电缆及控制电缆',
    category: '大宗金属材料',
    approved: true,
  },
  {
    code: 'YN-2026Q3-002',
    name: '电力电缆',
    spec: 'ZR-YJV22-0.6/1kV-4×4',
    unit: 'km',
    price: 25600,
    previous: 25100,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 19,
    page: 'P19',
    block: 1,
    block_id: '1',
    block_label: '主配网电缆·10kV及以下',
    block_title: '电力电缆及控制电缆',
    category: '大宗金属材料',
    approved: true,
  },
  {
    code: 'YN-2026Q3-004',
    name: '硬铜母排',
    spec: 'TMY-50×5',
    unit: 't',
    price: 78600,
    previous: 76200,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 24,
    page: 'P24',
    block: 1,
    block_id: '1',
    block_label: '主配网电缆·10kV及以下',
    block_title: '电力电缆及控制电缆',
    category: '大宗金属材料',
    approved: true,
  },
  {
    code: 'YN-2026Q3-003',
    name: '热镀锌钢管',
    spec: 'φ40×3.5',
    unit: 't',
    price: 6250,
    previous: 5280,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 42,
    page: 'P42',
    block: 2,
    block_id: '2',
    block_label: '主网通用金属管材',
    block_title: '管材及金属构件',
    category: '大宗金属材料',
    approved: true,
  },
  {
    code: 'YN-2026Q3-005',
    name: '主变保护屏（110kV/35kV成套）',
    spec: '2260×800×600mm 含主后一体保护及打印机',
    unit: '面',
    price: 118000,
    previous: 119500,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '电网工程主要设备基准价汇编（2026年版）',
    publisher: '电力工程造价与定额管理总站',
    row: 86,
    page: 'P86',
    block: 3,
    block_id: '3',
    block_label: '主网二次设备·35kV及以上',
    block_title: '二次继电保护及自动化设备',
    category: '设备',
    approved: true,
  },
  {
    code: 'YN-2026Q3-006',
    name: '时钟同步系统',
    spec: 'GPS+北斗双模主从时钟成套',
    unit: '套',
    price: 65000,
    previous: 66000,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '电网工程主要设备基准价汇编（2026年版）',
    publisher: '电力工程造价与定额管理总站',
    row: 91,
    page: 'P91',
    block: 3,
    block_id: '3',
    block_label: '主网二次设备·35kV及以上',
    block_title: '二次继电保护及自动化设备',
    category: '设备',
    approved: true,
  },
  {
    code: 'YN-2026Q3-007',
    name: '钢芯铝绞线',
    spec: 'JL/G1A-240/30',
    unit: 't',
    price: 22400,
    previous: 21800,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 6,
    page: 'P06',
    block: 4,
    block_id: '4',
    block_label: '主网架空线路材料',
    block_title: '架空线路导地线及铁塔材',
    category: '大宗金属材料',
    approved: true,
  },
  {
    code: 'YN-2026Q3-008',
    name: '角钢塔材（热镀锌）',
    spec: 'Q235B/Q355B 综合单价',
    unit: 't',
    price: 8950,
    previous: 8820,
    tax: '增值税含税',
    tax_rate: 13,
    basis: '到站交货价',
    delivery: '到站交货价',
    region: '云南省',
    period: '2026年第3期',
    source: '云南电网输变电工程装置性材料信息价（2026年第3期）',
    publisher: '电力工程造价与定额管理总站',
    row: 34,
    page: 'P34',
    block: 4,
    block_id: '4',
    block_label: '主网架空线路材料',
    block_title: '架空线路导地线及铁塔材',
    category: '大宗金属材料',
    approved: false,
  },
];

export class PriceStore {
  prices: PriceItem[] = [];
  blocks: PriceBlock[] = [];
  duplicates: Array<Record<string, unknown>> = [];
  rejected: Array<Record<string, unknown>> = [];
  versions: PriceVersion[] = [];
  threshold = 15;

  constructor() {
    this.prices = SEED_PRICES.map(p => ({ ...p }));
    this.rebuildBlocks();
    this.versions.push({
      id: 1,
      version_key: 'v1-2026Q3',
      time: '2026-09-15 10:00:00',
      period: '2026年第3期',
      rows: this.prices.filter(p => p.approved).map(p => ({ ...p })),
    });
  }

  rebuildBlocks(): void {
    const grouped = new Map<number, PriceBlock>();
    for (const p of this.prices) {
      const id = Number(p.block) || 1;
      const rowNum = Number(p.row) || 1;
      const existing = grouped.get(id);
      if (existing) {
        existing.rows += 1;
        existing.count += 1;
        existing.first_row = Math.min(existing.first_row, rowNum);
        existing.last_row = Math.max(existing.last_row, rowNum);
        if (p.approved) existing.approved += 1;
      } else {
        grouped.set(id, {
          id,
          block_id: String(id),
          title: p.block_title || '默认分块',
          suggestion: p.block_title || p.category || '',
          file: p.source || '内置信息价库',
          sheet: p.block_title || '主表',
          period: p.period || '2026年第3期',
          region: p.region || '云南省',
          tax: p.tax || '增值税含税',
          tax_rate: Number(p.tax_rate) || 13,
          delivery: p.delivery || '到站交货价',
          count: 1,
          rows: 1,
          first_row: rowNum,
          last_row: rowNum,
          approved: p.approved ? 1 : 0,
          label: p.block_label || p.category || '一般材料',
          label_auto: false,
        });
      }
    }
    this.blocks = Array.from(grouped.values()).sort((a, b) => a.id - b.id);
  }

  search(params: { q?: string; query?: string; block_id?: string | number; only_anomaly?: boolean; page?: number; page_size?: number } = {}): {
    rows: PriceItem[];
    items: PriceItem[];
    total: number;
    page: number;
    page_size: number;
  } {
    const q = String(params.q ?? params.query ?? '').trim().toLowerCase();
    const blockId = String(params.block_id ?? '').trim();
    const onlyAnomaly = Boolean(params.only_anomaly);
    const filtered = this.prices.filter(p => {
      if (blockId && String(p.block) !== blockId && p.block_id !== blockId) return false;
      if (onlyAnomaly && !isPriceAnomaly(p.price, p.previous, this.threshold)) return false;
      if (!q) return true;
      return [p.code, p.name, p.spec, p.region, p.period, p.source, p.block_title, p.block_label]
        .some(field => String(field || '').toLowerCase().includes(q));
    });
    const pageSize = Math.min(200, Math.max(10, Number(params.page_size) || 50));
    const page = Math.max(1, Number(params.page) || 1);
    const start = (page - 1) * pageSize;
    const rows = filtered.slice(start, start + pageSize).map(p => ({ ...p }));
    return {
      rows,
      items: rows,
      total: filtered.length,
      page,
      page_size: pageSize,
    };
  }

  importItems(rawItems: Array<Partial<PriceItem> & Record<string, unknown>>, period = '2026年第4期'): {
    imported: number;
    duplicates: number;
    rejected: number;
  } {
    if (!Array.isArray(rawItems) || !rawItems.length) {
      throw new Error('导入价格列表不能为空');
    }
    const seenKeys = new Set(this.prices.map(p => `${p.name}|${p.spec}|${p.unit}|${p.period}`));
    let imported = 0;
    let dupCount = 0;
    let rejCount = 0;
    const nextBlock = (this.blocks.at(-1)?.id || 4) + 1;
    for (const [idx, raw] of rawItems.entries()) {
      const name = String(raw.name || '').trim();
      const price = Number(raw.price);
      const unit = String(raw.unit || '').trim();
      if (!name || !unit || !Number.isFinite(price) || price <= 0) {
        this.rejected.unshift({ item: raw, reason: '缺少物资名称、单位或有效单价' });
        rejCount++;
        continue;
      }
      const spec = String(raw.spec || '').trim();
      const itemPeriod = String(raw.period || period).trim();
      const dedupeKey = `${name}|${spec}|${unit}|${itemPeriod}`;
      if (seenKeys.has(dedupeKey)) {
        this.duplicates.unshift({ key: dedupeKey, name, spec, unit, price, period: itemPeriod });
        dupCount++;
        continue;
      }
      seenKeys.add(dedupeKey);
      const code = String(raw.code || `IMP-${crypto.randomBytes(3).toString('hex').toUpperCase()}`);
      const blockNum = Number(raw.block) || nextBlock;
      const rowNum = Number(raw.row) || idx + 1;
      const label = String(raw.block_label || raw.category || '导入信息价分块');
      this.prices.unshift({
        code,
        name,
        spec,
        unit,
        price,
        previous: Number(raw.previous) || price,
        tax: String(raw.tax || '增值税含税'),
        tax_rate: Number(raw.tax_rate) || 13,
        basis: String(raw.basis || raw.delivery || '到站交货价'),
        delivery: String(raw.delivery || '到站交货价'),
        region: String(raw.region || '云南省'),
        period: itemPeriod,
        source: String(raw.source || '人工导入信息价'),
        publisher: String(raw.publisher || '造价管理部门'),
        row: rowNum,
        page: String(raw.page || `P${rowNum}`),
        block: blockNum,
        block_id: String(blockNum),
        block_label: label,
        block_title: String(raw.block_title || '导入价格分块'),
        category: String(raw.category || '一般材料'),
        approved: Boolean(raw.approved),
        inferred: Boolean(raw.inferred),
      });
      imported++;
    }
    this.rebuildBlocks();
    return { imported, duplicates: dupCount, rejected: rejCount };
  }

  approve(code: string, approved = true): PriceItem {
    const item = this.prices.find(p => p.code === code);
    if (!item) throw new Error('未找到对应的价格条目');
    item.approved = approved;
    this.rebuildBlocks();
    return { ...item };
  }

  approveBlock(blockId: string | number, approved = true): number {
    const target = String(blockId ?? '').trim();
    let count = 0;
    for (const p of this.prices) {
      if (!target || String(p.block) === target || p.block_id === target) {
        p.approved = approved;
        count++;
      }
    }
    this.rebuildBlocks();
    return count;
  }

  labelBlock(blockId: string | number, label: string): void {
    const target = String(blockId ?? '').trim();
    for (const p of this.prices) {
      if (String(p.block) === target || p.block_id === target) {
        p.block_label = label;
      }
    }
    this.rebuildBlocks();
  }

  labelBlocks(labels: Record<string, string>): void {
    for (const [blockId, label] of Object.entries(labels || {})) {
      if (label && String(label).trim()) {
        this.labelBlock(blockId, String(label).trim());
      }
    }
  }

  publish(period = ''): PriceVersion {
    const approvedRows = this.prices.filter(p => p.approved).map(p => ({ ...p }));
    if (!approvedRows.length) {
      throw new Error('请先审核通过至少一条信息价再发布版本');
    }
    const nextId = (this.versions.at(-1)?.id || 0) + 1;
    const ver: PriceVersion = {
      id: nextId,
      version_key: `v${nextId}-${crypto.randomBytes(2).toString('hex')}`,
      time: nowText(),
      period: period || approvedRows[0].period || '最新期次',
      rows: approvedRows,
    };
    this.versions.push(ver);
    return ver;
  }

  rollback(versionId: string | number): PriceVersion {
    const key = String(versionId ?? '').trim();
    const ver = this.versions.find(v => String(v.id) === key || v.version_key === key);
    if (!ver) throw new Error('未找到指定的历史版本');
    this.prices = ver.rows.map(r => ({ ...r, approved: true }));
    this.rebuildBlocks();
    return ver;
  }

  compareSources(sources: Array<Record<string, unknown>>): PriceComparisonRow[] {
    const published = this.versions.length
      ? this.versions[this.versions.length - 1].rows
      : this.prices.filter(p => p.approved);

    return sources
      .filter(s => Number(s.Estimation_Price || s.设备费单价 || s.装置性材料单价 || s.price || 0) > 0)
      .map(s => {
        const name = String(s.Estimation_Name || s.项目名称及规格 || s.name || '').trim();
        const spec = String(s.型号及规范 || s.spec || '').trim();
        const unit = String(s.Estimation_Unit || s.单位 || s.unit || '').trim();
        const estPrice = Number(s.Estimation_Price || s.设备费单价 || s.装置性材料单价 || s.price || 0);
        const qty = Number(s.Estimation_Quantity || s.数量 || 1) || 1;
        const supply = String(s.Supply_Type || s.编制依据 || '').replace(/[（）()]/g, '').trim();
        const groupPath = Array.isArray(s.层级路径) && s.层级路径.length
          ? String(s.层级路径[s.层级路径.length - 1])
          : String(s.层级 || '安装单位工程');
        const sourceId = String(s.序号 || s.id || '');
        const combined = `${name} ${spec}`.toLowerCase();

        const match = published.find(p => {
          if (combined.includes('2×10') || combined.includes('双芯 10')) return p.spec.includes('2×10');
          if (combined.includes('4×4') || combined.includes('四芯 4')) return p.spec.includes('4×4');
          if (combined.includes('钢管') && combined.includes('40')) return p.name.includes('钢管');
          if (combined.includes('保护屏')) return p.name.includes('保护屏');
          if (combined.includes('时钟同步')) return p.name.includes('时钟同步');
          return combined.includes(p.name.toLowerCase());
        });

        const itemMeta = {
          source_id: sourceId,
          name,
          spec,
          unit,
          price: estPrice,
          supply,
          group: groupPath,
          price_basis: '表三甲单价（13%增值税含税）',
        };

        if (!match) {
          return {
            source_id: sourceId,
            name,
            spec,
            unit,
            estimate_price: estPrice,
            ref_code: '',
            ref_name: '',
            ref_spec: '',
            ref_unit: '',
            ref_price: 0,
            diff_pct: 0,
            delta: null,
            band: '无对应条目',
            direction: '',
            status: '无对应条目',
            grade: '',
            cost_price: estPrice,
            cost_tax: '含税',
            ref_value: null,
            audited: null,
            adjust: null,
            reason: '当前信息价库未收录同规格条目，建议转入询价清单或联网比价复核。',
            group: groupPath,
            source: '',
            item: itemMeta,
            reference: null,
            candidates: [],
          };
        }

        const diffPct = Math.round((((estPrice - match.price) / match.price) * 100) * 100) / 100;
        const band = classifyPriceDeviation(diffPct, 10, match.category);
        const direction: '' | '偏高' | '偏低' =
          band === '一致' ? '' : diffPct > 0 ? '偏高' : diffPct < 0 ? '偏低' : '';
        const needsAdjust = band === '偏差' || band === '显著偏差';
        const audited = needsAdjust ? match.price : estPrice;
        const adjust = needsAdjust ? Math.round((match.price - estPrice) * qty) : 0;
        const reason = `信息价基准「${match.source} 第${match.row}行」${match.price} 元/${match.unit}，造价单价 ${estPrice} 元/${unit}，偏差 ${diffPct > 0 ? '+' : ''}${diffPct.toFixed(2)}%，按${match.category}分档判定为「${band}${direction ? '·' + direction : ''}」。`;

        return {
          source_id: sourceId,
          name,
          spec,
          unit,
          estimate_price: estPrice,
          ref_code: match.code,
          ref_name: match.name,
          ref_spec: match.spec,
          ref_unit: match.unit,
          ref_price: match.price,
          diff_pct: diffPct,
          delta: diffPct,
          band,
          direction,
          status: '已比较',
          grade: 'A',
          cost_price: estPrice,
          cost_tax: '含税',
          ref_value: match.price,
          audited,
          adjust,
          reason,
          group: match.category,
          source: `${match.source} ${match.page}`,
          item: itemMeta,
          reference: { ...match },
          candidates: [{ ...match }],
        };
      });
  }
}
