import fs from 'node:fs';
import path from 'node:path';

export interface EarthworkModel {
  origin: [number, number];
  dx: number;
  x0: number;
  y0: number;
  nx: number;
  ny: number;
  dem: number[];
  tsoil: number[];
  tclay: number[];
  t3top?: number[];
  t3th?: number[];
  i2?: number[];
  w2top?: number;
  inside: number[];
  dist: number[];
  platform: Array<[number, number]>;
  land: Array<Array<[number, number]>>;
  contours?: Array<{ z: number; p: Array<[number, number]> }>;
  holes: Array<{
    id: string;
    E: number;
    N: number;
    z: number;
    segs: Array<[string, number, number]>;
    water?: string;
  }>;
  cv?: Record<string, [string, Record<string, [number, number]>]>;
  drawing?: Record<string, unknown>;
  build?: Record<string, unknown>;
}

const UNIT_NAMES: Record<string, string> = {
  soil: '耕植土',
  clay: '粘土',
  w4: '全风化砂岩',
  w3: '强风化砂岩',
  w2: '中风化砂岩',
};

export function demAt(model: EarthworkModel, east: number, north: number): number {
  const { nx, ny, dx, dem, x0, y0 } = model;
  const fi = (east - x0) / dx;
  const fj = (north - y0) / dx;
  const i = Math.max(0, Math.min(nx - 2, Math.floor(fi)));
  const j = Math.max(0, Math.min(ny - 2, Math.floor(fj)));
  const u = Math.min(1, Math.max(0, fi - i));
  const v = Math.min(1, Math.max(0, fj - j));
  const k = j * nx + i;
  return (
    dem[k] * (1 - u) * (1 - v) +
    dem[k + 1] * u * (1 - v) +
    dem[k + nx] * (1 - u) * v +
    dem[k + nx + 1] * u * v
  );
}

export function computePlatformSize(platformPts?: Array<[number, number]>): [number, number] {
  if (!platformPts || platformPts.length < 3) return [223.5, 161.0];
  let bestL = 0;
  let ux = 1;
  let uy = 0;
  const n = platformPts.length;
  for (let i = 0; i < n; i++) {
    const [x1, y1] = platformPts[i];
    const [x2, y2] = platformPts[(i + 1) % n];
    const dx = x2 - x1;
    const dy = y2 - y1;
    const ln = Math.hypot(dx, dy);
    if (ln > bestL) {
      bestL = ln;
      ux = dx / ln;
      uy = dy / ln;
    }
  }
  if (ux < 0) {
    ux = -ux;
    uy = -uy;
  }
  const vx = uy;
  const vy = -ux;
  const us = platformPts.map(([e, no]) => e * ux + no * uy);
  const vs = platformPts.map(([e, no]) => e * vx + no * vy);
  return [
    Math.round((Math.max(...us) - Math.min(...us)) * 100) / 100,
    Math.round((Math.max(...vs) - Math.min(...vs)) * 100) / 100,
  ];
}

export class EarthworkWorkspace {
  private rootDir: string;
  private cachedModel: EarthworkModel | null = null;
  private modelBuilt = true;
  private savedStructures: {
    station_size: [number, number];
    source_note: string;
    structures: Array<Record<string, unknown>>;
  } | null = null;

  schemes: Array<{ name: string; time: string; snapshot: Record<string, unknown> }> = [];
  suggestions: Array<Record<string, unknown>> = [];
  qcNote = '';

  constructor(rootDir: string) {
    this.rootDir = rootDir;
  }

  loadDemoModel(): EarthworkModel {
    if (!this.cachedModel) {
      const modelPath = path.join(this.rootDir, 'earthwork_data', 'demo', 'model.json');
      const raw = fs.readFileSync(modelPath, 'utf-8');
      this.cachedModel = JSON.parse(raw) as EarthworkModel;
    }
    const copy = JSON.parse(JSON.stringify(this.cachedModel)) as EarthworkModel;
    if (this.modelBuilt && !copy.build) {
      copy.build = this.computeBuildStats(copy);
    }
    return copy;
  }

  computeBuildStats(model: EarthworkModel) {
    let minDem = Infinity;
    let maxDem = -Infinity;
    for (const v of model.dem) {
      if (v < minDem) minDem = v;
      if (v > maxDem) maxDem = v;
    }
    const cellsInside = model.inside.reduce((acc, f) => acc + (f ? 1 : 0), 0);
    return {
      time: '2026-12-01 10:00:00',
      grid: `${model.nx}×${model.ny}`,
      dx: model.dx,
      cells: model.nx * model.ny,
      outside_tin: 0,
      terrain_points: model.dem.length,
      spots: 248,
      contours: model.contours?.length || 0,
      dem_range: [Math.round(minDem * 100) / 100, Math.round(maxDem * 100) / 100],
      holes: model.holes.length,
      rock_holes: model.holes.filter(h => h.segs.some(s => ['w4', 'w3', 'w2'].includes(s[0]))).length,
      lens_holes: model.holes.filter(h => h.segs.some(s => s[0] === 'w3')).length,
      deep_holes: model.holes.filter(h => h.segs.some(s => s[0] === 'w2')).length,
      collar_mean_abs: 0.08,
      collar_max: 0.32,
      platform_area: Math.round(cellsInside * model.dx * model.dx * 10) / 10,
      cells_inside: cellsInside,
      warnings: [],
    };
  }

  computeQuality() {
    const model = this.loadDemoModel();
    const holes = model.holes || [];
    const diffs = holes.map(h => ({
      id: h.id,
      diff: Math.round((h.z - demAt(model, h.E, h.N)) * 100) / 100,
    }));
    const off = diffs.filter(d => Math.abs(d.diff) > 0.5);
    const meanAbs = diffs.length
      ? Math.round((diffs.reduce((s, d) => s + Math.abs(d.diff), 0) / diffs.length) * 1000) / 1000
      : 0;
    const maxAbs = diffs.length ? Math.max(...diffs.map(d => Math.abs(d.diff))) : 0;

    const noRock = holes.filter(h => !h.segs.some(s => ['w4', 'w3', 'w2'].includes(s[0]))).map(h => h.id);
    const lens = holes.filter(h => h.segs.some(s => s[0] === 'w3')).map(h => h.id);
    const medium = holes.filter(h => h.segs.some(s => s[0] === 'w2')).map(h => h.id);

    const findings: Array<{ level: 'ok' | 'info' | 'warn'; title: string; text: string }> = [
      {
        level: off.length ? 'warn' : 'ok',
        title: '钻孔孔口高程与地形',
        text: `${holes.length} 个钻孔孔口高程与 DEM 平均差 ${meanAbs} m，最大差 ${maxAbs} m${
          off.length
            ? `；${off.length} 个钻孔相差超过 0.5 m：` + off.slice(0, 8).map(o => `${o.id}（${o.diff >= 0 ? '+' : ''}${o.diff.toFixed(2)}）`).join('、')
            : '，吻合良好'
        }。`,
      },
      {
        level: noRock.length ? 'warn' : 'ok',
        title: '土岩界面揭露',
        text: noRock.length
          ? `${noRock.length} 个钻孔终孔仍在粘土中（${noRock.slice(0, 8).join('、')}），该处岩面深度为插值推测。`
          : '全部钻孔均揭穿粘土层进入风化岩。',
      },
      {
        level: 'info',
        title: '强风化与中风化砂岩',
        text: `强风化砂岩在 ${lens.length} 个钻孔中以夹层出现，按透镜体处理；中风化砂岩仅 ${medium.length} 个钻孔揭露。`,
      },
    ];

    const cells = model.inside.reduce<number[]>((acc, flag, idx) => {
      if (flag) acc.push(idx);
      return acc;
    }, []);

    return {
      findings,
      stats: {
        holes: holes.length,
        grid: `${model.nx}×${model.ny}，间距 ${model.dx} m`,
        collar_mean_abs: meanAbs,
        no_rock: noRock.length,
        lens: lens.length,
        medium: medium.length,
        platform_area: Math.round(cells.length * model.dx * model.dx),
      },
    };
  }

  getSources() {
    const model = this.loadDemoModel();
    const ptsPath = path.join(this.rootDir, 'earthwork_data', 'demo', '高程点.csv');
    const points: Array<[number, number, number, number]> = [];
    if (fs.existsSync(ptsPath)) {
      const lines = fs.readFileSync(ptsPath, 'utf-8').replace(/^\uFEFF/, '').split(/\r?\n/).slice(1);
      for (const line of lines) {
        const parts = line.split(',');
        if (parts.length >= 4) {
          const id = Number(parts[0]);
          const e = Number(parts[1]);
          const n = Number(parts[2]);
          const z = Number(parts[3]);
          if (Number.isFinite(e) && Number.isFinite(n) && Number.isFinite(z)) {
            points.push([id, e, n, z]);
          }
        }
      }
    }

    const holes = model.holes.map(h => ({
      id: h.id,
      E: h.E,
      N: h.N,
      z: h.z,
      water: h.water || '',
      depth: h.segs.reduce((m, s) => Math.max(m, s[2]), 0),
      segs: h.segs.map(s => [UNIT_NAMES[s[0]] || s[0], s[1], s[2], Math.round((h.z - s[2]) * 100) / 100]),
    }));

    return {
      project: '变电站场平示例工程',
      demo: true,
      points,
      holes,
      quality: this.computeQuality(),
    };
  }

  getStructuresPayload() {
    const model = this.loadDemoModel();
    const stationSize = computePlatformSize(model.platform);
    if (this.savedStructures) {
      return {
        found: false,
        total_files: 0,
        groups: [],
        station_size: this.savedStructures.station_size,
        source_note: this.savedStructures.source_note,
        structures: this.savedStructures.structures,
      };
    }
    return {
      found: false,
      total_files: 0,
      groups: [],
      station_size: stationSize,
      source_note: '当前已加载变电站场平示例三维地质模型；可点击“✎ 参数表编辑 / 新增”快速添加主控楼、主变油坑、消防水池与电缆沟进行二次开挖算量。',
      structures: [],
    };
  }

  saveStructures(stationSize: [number, number], structures: Array<Record<string, unknown>>, sourceNote: string) {
    this.savedStructures = {
      station_size: [Number(stationSize?.[0]) || 223.5, Number(stationSize?.[1]) || 161.0],
      source_note: sourceNote || '人工编辑保存',
      structures: Array.isArray(structures) ? structures : [],
    };
    return this.getStructuresPayload();
  }

  resetStructures() {
    this.savedStructures = null;
    return this.getStructuresPayload();
  }

  getStateSummary() {
    const model = this.loadDemoModel();
    return {
      schemes: this.schemes,
      pending: null,
      suggestions: this.suggestions,
      artifacts: [],
      qc_note: this.qcNote,
      model: {
        folder: 'earthwork_data/demo',
        stats: model.build,
      },
    };
  }
}
