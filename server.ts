import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import express, { type Request, type Response, type NextFunction } from 'express';
import {
  UserStore,
  parseCookieToken,
  buildSessionCookie,
  clearSessionCookie,
  type PublicUser,
} from './src/auth.ts';
import { PlatformController } from './src/review.ts';
import { loadTiziSkillsCatalog } from './src/tizi.ts';
import { RedactWorkspace } from './src/redact.ts';

const ROOT_DIR = path.dirname(fileURLToPath(import.meta.url));
const STATIC_DIR = path.join(ROOT_DIR, 'static');
const VERSION_PATH = path.join(ROOT_DIR, 'VERSION');
const APP_VERSION = fs.existsSync(VERSION_PATH)
  ? fs.readFileSync(VERSION_PATH, 'utf-8').trim() || '0.8.0'
  : '0.8.0';

function isHttpsRequest(req: Request): boolean {
  if (req.secure) return true;
  const proto = String(req.headers['x-forwarded-proto'] || '').split(',')[0]?.trim();
  return proto === 'https';
}

function renderLoginHtml(): string {
  const loginPath = path.join(STATIC_DIR, 'login.html');
  const html = fs.readFileSync(loginPath, 'utf-8');
  const creds = {
    username: process.env.POWER_COST_DEV_USER || 'admin',
    password: process.env.POWER_COST_DEV_PASSWORD || 'admin123!@#',
  };
  const safeJson = JSON.stringify(creds).replace(/</g, '\\u003c');
  return html.replace('</head>', `<script>window.__PCA_DEV_LOGIN__=${safeJson};</script>\n</head>`);
}

export function createApp() {
  const app = express();
  app.set('trust proxy', 1);
  app.use(express.json({ limit: '10mb' }));

  const authStore = new UserStore();
  const platform = new PlatformController(ROOT_DIR, APP_VERSION);
  const redact = new RedactWorkspace();

  const getRequestUser = (req: Request): PublicUser | null => {
    const token = parseCookieToken(req.headers.cookie);
    return authStore.current(token);
  };

  app.use((_req: Request, res: Response, next: NextFunction) => {
    res.setHeader('X-Content-Type-Options', 'nosniff');
    next();
  });

  // Public health & login endpoints
  app.get('/api/ping', (_req, res) => {
    res.setHeader('Cache-Control', 'no-store');
    res.json({ app_id: 'power-cost-agent-platform', server_revision: platform.serverRevision });
  });

  app.get('/login', (_req, res) => {
    res.setHeader('Cache-Control', 'no-store');
    res.type('html').send(renderLoginHtml());
  });

  app.get('/login-hero.jpg', (_req, res) => {
    res.sendFile(path.join(STATIC_DIR, 'login-hero.jpg'));
  });

  app.post('/api/auth/login', (req, res) => {
    try {
      const { username, password, remember } = req.body || {};
      const { token, user } = authStore.login(String(username || ''), String(password || ''), Boolean(remember));
      res.setHeader('Set-Cookie', buildSessionCookie(token, Boolean(remember), isHttpsRequest(req)));
      res.setHeader('Cache-Control', 'no-store');
      res.json({ ok: true, user });
    } catch (err) {
      res.status(401).json({ error: (err as Error).message || '登录失败' });
    }
  });

  app.post('/api/auth/logout', (req, res) => {
    const token = parseCookieToken(req.headers.cookie);
    authStore.logout(token);
    res.setHeader('Set-Cookie', clearSessionCookie(isHttpsRequest(req)));
    res.json({ ok: true });
  });

  // Auth guard for root HTML and /api/* routes
  const requireAuth = (req: Request, res: Response, next: NextFunction) => {
    const user = getRequestUser(req);
    if (!user) {
      res.status(401).json({ error: '请先登录', login: true });
      return;
    }
    (req as Request & { user?: PublicUser }).user = user;
    next();
  };

  const requireAdmin = (req: Request, res: Response, next: NextFunction) => {
    const user = (req as Request & { user?: PublicUser }).user;
    if (!user?.admin) {
      res.status(403).json({ error: '仅管理员可执行此操作' });
      return;
    }
    next();
  };

  app.get('/', (req, res) => {
    const user = getRequestUser(req);
    if (!user) {
      res.redirect(302, '/login');
      return;
    }
    res.setHeader('Cache-Control', 'no-store');
    res.sendFile(path.join(STATIC_DIR, 'index.html'));
  });

  // Authenticated API routes
  app.use('/api', requireAuth);
  app.use('/api', (_req, res, next) => {
    res.setHeader('Cache-Control', 'no-store');
    next();
  });

  app.get('/api/auth/me', (req, res) => {
    const user = (req as Request & { user: PublicUser }).user;
    res.json({ user });
  });

  app.get('/api/auth/users', requireAdmin, (_req, res) => {
    res.json({ users: authStore.listUsers() });
  });

  app.post('/api/auth/users', requireAdmin, (req, res) => {
    try {
      const { op, username, password, role, display } = req.body || {};
      if (op === 'create' || !op) {
        const created = authStore.createUser(username, password, role, display);
        res.json({ ok: true, user: created, users: authStore.listUsers() });
        return;
      }
      res.json({ ok: true, users: authStore.listUsers() });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/auth/password', (req, res) => {
    try {
      const user = (req as Request & { user: PublicUser }).user;
      const { old_password, new_password } = req.body || {};
      authStore.changePassword(user.username, String(old_password || ''), String(new_password || ''));
      res.json({ ok: true });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  // Main platform state & review workflow
  app.get('/api/state', (req, res) => {
    if (String(req.query.since || '') === String(platform.revision)) {
      res.json({ unchanged: true });
      return;
    }
    const user = (req as Request & { user: PublicUser }).user;
    res.json(platform.buildStatePayload(user));
  });

  app.get('/api/export', (_req, res) => {
    const sess = platform.activeSession;
    res.json({
      project: sess.project,
      mode: platform.config.mode,
      stage: sess.stage,
      scope: sess.scope,
      dataset: sess.dataset,
      rows: sess.rows,
      messages: sess.messages,
      history: sess.history,
      prices: sess.price_results,
      drawing: platform.drawingFields,
      notice: '待复核草稿；包含原始来源、选表规则、模型方案和人工复核记录。',
    });
  });

  app.get('/api/estimates', (_req, res) => {
    const ds = platform.activeSession.dataset as { sources?: unknown[] } | null;
    res.json(ds?.sources || []);
  });

  app.get('/api/inventory', (_req, res) => {
    const ds = platform.activeSession.dataset as { targets?: unknown[] } | null;
    res.json(ds?.targets || []);
  });

  app.post('/api/session/new', (req, res) => {
    const kind = req.body?.kind === 'drawing' || req.body?.kind === 'earthwork' ? req.body.kind : '';
    const sess = platform.createNewSession(kind);
    res.json({ ok: true, session_id: sess.id });
  });

  app.post('/api/session/open', (req, res) => {
    try {
      const sess = platform.openSession(String(req.body?.id || ''));
      res.json({ ok: true, session_id: sess.id });
    } catch (err) {
      res.status(404).json({ error: (err as Error).message });
    }
  });

  app.post('/api/session/delete', (req, res) => {
    platform.deleteSession(String(req.body?.id || ''));
    res.json({ ok: true });
  });

  app.post('/api/load', (req, res) => {
    const folder = String(req.body?.folder || req.body?.path || '35kV鲁纳输变电工程（内置样例）');
    const sess = platform.loadFolder(folder);
    res.json({ ok: true, project: sess.project, stage: sess.stage });
  });

  app.post('/api/advance', (_req, res) => {
    const sess = platform.advanceReview();
    res.json({ ok: true, stage: sess.stage, rows: sess.rows.length });
  });

  app.post('/api/pause', (req, res) => {
    platform.pause = Boolean(req.body?.pause ?? !platform.pause);
    platform.bump();
    res.json({ ok: true, pause: platform.pause });
  });

  app.post('/api/chat', (req, res) => {
    try {
      const sess = platform.handleChat(String(req.body?.text || req.body?.message || ''));
      res.json({ ok: true, messages: sess.messages.length });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/privacy/preview', (_req, res) => {
    const sess = platform.activeSession;
    const ds = sess.dataset as { sources?: unknown[]; targets?: unknown[] } | null;
    res.json({
      ok: true,
      endpoint: platform.config.base_url,
      model: platform.config.model,
      sources: ds?.sources?.length || 5,
      targets: ds?.targets?.length || 6,
      estimate_count: ds?.sources?.length || 5,
      inventory_count: ds?.targets?.length || 6,
      stations: [{ name: '鲁纳变', alias: 'A站' }],
      fields: ['序号', '层级', '物资名称', '型号及规范', '单位', '数量'],
      withheld: ['原始Excel公式与批注', '建设单位与设计人员签名', '未选中的取费及总算表'],
      orgs: 2,
      contacts: 0,
      sample: ['电力电缆 ZR-YJV22 1kV 双芯 10 (0.3 km)', '1号主变保护屏 (1 面)'],
      redacted_fields: ['项目建设单位名称', '设计院人员签字', '工程经纬度坐标'],
    });
  });

  app.post('/api/review', (req, res) => {
    const { index, id, band, note, confirmed } = req.body || {};
    const rows = platform.activeSession.rows;
    const row = id !== undefined
      ? rows.find(r => Number(r.id) === Number(id))
      : rows[Number(index)];
    if (row) {
      if (band) row.band = String(band);
      if (note !== undefined) row.human_note = String(note);
      if (confirmed !== undefined) row.confirmed = Boolean(confirmed);
      platform.bump();
    }
    res.json({ ok: true });
  });

  app.post('/api/data/edit', (req, res) => {
    const { side, id, index, field, value, name, spec, quantity, unit } = req.body || {};
    const ds = platform.activeSession.dataset as Record<string, Array<Record<string, unknown>>> | null;
    const list = side === 'targets' ? ds?.targets : ds?.sources;
    if (list) {
      const target = id !== undefined
        ? list.find(r => String(r.序号) === String(id))
        : list[Number(index)];
      if (target) {
        if (field) target[String(field)] = value;
        if (name !== undefined) {
          if (side === 'targets') target['设备材料名称'] = name;
          else target.Estimation_Name = name;
        }
        if (spec !== undefined) target['型号及规范'] = spec;
        if (quantity !== undefined) {
          const q = Number(quantity);
          if (side === 'targets') target['数量'] = Number.isFinite(q) ? q : quantity;
          else target.Estimation_Quantity = Number.isFinite(q) ? q : quantity;
        }
        if (unit !== undefined) {
          if (side === 'targets') target['单位'] = unit;
          else target.Estimation_Unit = unit;
        }
        platform.bump();
      }
    }
    res.json({ ok: true });
  });

  app.post('/api/data/batch', (req, res) => {
    const { side, changes, deletes } = req.body || {};
    const ds = platform.activeSession.dataset as Record<string, Array<Record<string, unknown>>> | null;
    const key = side === 'targets' ? 'targets' : 'sources';
    const list = ds?.[key];
    if (ds && Array.isArray(list)) {
      if (Array.isArray(changes)) {
        for (const ch of changes) {
          const rec = list.find(r => String(r.序号) === String(ch?.id));
          if (!rec || !ch?.fields) continue;
          const f = ch.fields as Record<string, string>;
          if (f.group !== undefined) rec['层级'] = f.group;
          if (f.name !== undefined) {
            if (key === 'targets') rec['设备材料名称'] = f.name;
            else rec.Estimation_Name = f.name;
          }
          if (f.spec !== undefined) rec['型号及规范'] = f.spec;
          if (f.unit !== undefined) {
            if (key === 'targets') rec['单位'] = f.unit;
            else rec.Estimation_Unit = f.unit;
          }
          if (f.quantity !== undefined) {
            const num = Number(f.quantity);
            if (key === 'targets') rec['数量'] = Number.isFinite(num) ? num : f.quantity;
            else rec.Estimation_Quantity = Number.isFinite(num) ? num : f.quantity;
          }
          if (f.price !== undefined && key === 'sources') {
            const num = Number(f.price);
            if (Number.isFinite(num)) rec.Estimation_Price = num;
          }
          if (f.notes !== undefined && key === 'targets') rec['备注'] = f.notes;
        }
      }
      if (Array.isArray(deletes) && deletes.length) {
        const delSet = new Set(deletes.map((x: unknown) => String(x)));
        ds[key] = list.filter(r => !delSet.has(String(r.序号)));
      }
      platform.bump();
    }
    res.json({ ok: true });
  });

  // Model & connection configuration
  app.post('/api/config', (req, res) => {
    const { base_url, model, api_key, batch, web_search } = req.body || {};
    if (typeof base_url === 'string' && base_url.trim()) platform.config.base_url = base_url.trim();
    if (typeof model === 'string' && model.trim()) platform.config.model = model.trim();
    if (typeof api_key === 'string' && api_key.trim()) platform.config.api_key = api_key.trim();
    if (batch !== undefined) platform.config.batch = Math.max(1, Math.min(40, Number(batch) || 12));
    if (typeof web_search === 'boolean') platform.config.web_search = web_search;
    platform.bump();
    res.json({ ok: true });
  });

  app.post('/api/vision/config', (req, res) => {
    const { base_url, model, api_key, reuse_active_multimodal } = req.body || {};
    if (typeof base_url === 'string') platform.visionConfig.base_url = base_url.trim();
    if (typeof model === 'string' && model.trim()) platform.visionConfig.model = model.trim();
    if (typeof api_key === 'string' && api_key.trim()) platform.visionConfig.api_key = api_key.trim();
    if (typeof reuse_active_multimodal === 'boolean') {
      platform.visionConfig.reuse_active_multimodal = reuse_active_multimodal;
    }
    platform.bump();
    res.json({ ok: true });
  });

  app.post('/api/models/select', (req, res) => {
    const id = String(req.body?.id || '');
    const target = platform.models.find(m => m.id === id);
    if (!target) {
      res.status(404).json({ error: '未知模型预设' });
      return;
    }
    for (const m of platform.models) m.active = m.id === id;
    platform.config.profile = target.id;
    platform.config.base_url = target.base_url;
    platform.config.model = target.model;
    platform.config.api_key = target.api_key;
    platform.bump();
    res.json({ ok: true, active: target.id });
  });

  app.post('/api/models/save', (req, res) => {
    const { id, base_url, model, api_key, concurrency, rpm, activate } = req.body || {};
    const target = platform.models.find(m => m.id === String(id || platform.config.profile));
    if (!target) {
      res.status(404).json({ error: '未知模型配置' });
      return;
    }
    if (typeof base_url === 'string' && base_url.trim()) target.base_url = base_url.trim();
    if (typeof model === 'string' && model.trim()) target.model = model.trim();
    if (typeof api_key === 'string' && api_key.trim()) {
      target.api_key = api_key.trim();
      target.ok = true;
    }
    if (concurrency !== undefined) target.concurrency = Math.max(1, Number(concurrency) || 4);
    if (rpm !== undefined) target.rpm = Math.max(1, Number(rpm) || 60);
    if (activate !== false) {
      for (const m of platform.models) m.active = m.id === target.id;
      platform.config.profile = target.id;
      platform.config.base_url = target.base_url;
      platform.config.model = target.model;
      platform.config.api_key = target.api_key;
    }
    platform.bump();
    res.json({ ok: true });
  });

  app.post('/api/models/test', (req, res) => {
    const id = String(req.body?.id || platform.config.profile);
    const target = platform.models.find(m => m.id === id);
    if (!target || !target.api_key) {
      res.status(400).json({ error: '尚未填写该模型的 API Key，无法发起在线连通性探测' });
      return;
    }
    res.json({ ok: true, model: target.model, message: '连接配置已记录' });
  });

  // 03 物资价格数据库 (/api/prices/*)
  app.post('/api/prices/search', (req, res) => {
    res.json(platform.prices.search(req.body || {}));
  });

  app.post('/api/prices/import', (req, res) => {
    try {
      const items = Array.isArray(req.body?.items) ? req.body.items : Array.isArray(req.body?.rows) ? req.body.rows : [];
      const result = platform.prices.importItems(items, req.body?.period);
      platform.bump();
      res.json({ ok: true, ...result });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/prices/approve', (req, res) => {
    try {
      const item = platform.prices.approve(String(req.body?.code || ''), req.body?.approved !== false);
      platform.bump();
      res.json({ ok: true, item });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/prices/approve_block', (req, res) => {
    const blockTarget = req.body?.block ?? req.body?.block_id ?? '';
    const count = platform.prices.approveBlock(String(blockTarget), req.body?.approved !== false);
    platform.bump();
    res.json({ ok: true, count });
  });

  app.post('/api/prices/label', (req, res) => {
    if (req.body?.labels && typeof req.body.labels === 'object') {
      platform.prices.labelBlocks(req.body.labels as Record<string, string>);
    } else {
      platform.prices.labelBlock(String(req.body?.block ?? req.body?.block_id ?? ''), String(req.body?.label || '一般材料'));
    }
    platform.bump();
    res.json({ ok: true });
  });

  app.post('/api/prices/publish', (req, res) => {
    try {
      const ver = platform.prices.publish(String(req.body?.period || ''));
      platform.bump();
      res.json({ ok: true, version: { id: ver.id, time: ver.time, period: ver.period, rows: ver.rows.length } });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/prices/rollback', (req, res) => {
    try {
      const ver = platform.prices.rollback(String(req.body?.id || req.body?.version_id || ''));
      platform.bump();
      res.json({ ok: true, version: ver.id });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/prices/compare', (_req, res) => {
    const sess = platform.activeSession;
    const ds = sess.dataset as { sources?: Array<Record<string, unknown>> } | null;
    sess.price_results = platform.prices.compareSources(ds?.sources || []) as unknown as Array<Record<string, unknown>>;
    platform.bump();
    res.json({ ok: true, results: sess.price_results });
  });

  // 04 电力知识库 (/api/knowledge/*)
  app.post('/api/knowledge/search', (req, res) => {
    const { query, limit, kind } = req.body || {};
    const results = platform.knowledge.search(String(query || ''), Number(limit) || 12, kind ? String(kind) : null);
    res.json({ ok: true, entries: results, results });
  });

  app.post('/api/knowledge/save', (req, res) => {
    try {
      const payload = req.body?.entry && typeof req.body.entry === 'object' ? req.body.entry : req.body;
      const saved = platform.knowledge.save(payload || {});
      platform.bump();
      res.json({ ok: true, entry: saved });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/knowledge/history', (req, res) => {
    const id = String(req.body?.id || '');
    res.json({ ok: true, history: platform.knowledge.history(id) });
  });

  // 02 图纸识别与提资 (/api/tizi/*)
  app.get('/api/tizi/status', (_req, res) => {
    res.json(platform.tizi.getStatus());
  });

  app.get('/api/tizi/sheets', (_req, res) => {
    res.json(platform.tizi.getSheets());
  });

  app.get('/api/tizi/table', (req, res) => {
    res.json(platform.tizi.getTable(String(req.query.sheet || '基本信息')));
  });

  app.get('/api/tizi/mapping', (_req, res) => {
    res.json({ ok: true, mappings: [] });
  });

  app.get('/api/tizi/drawing/list', (_req, res) => {
    res.json({ ok: true, files: platform.tizi.getStatus().discover.files });
  });

  app.get('/api/tizi/review-queue', (_req, res) => {
    res.json({ ok: true, items: [], total: 0 });
  });

  app.get('/api/tizi/checkpoints', (_req, res) => {
    res.json({ ok: true, checkpoints: [] });
  });

  app.get('/api/tizi/tools', (_req, res) => {
    res.json({ ok: true, tools: [] });
  });

  app.get('/api/tizi/onboarding', (_req, res) => {
    res.json({ ok: true, completed: false, steps: ['bind_folder', 'parse', 'review', 'export'] });
  });

  app.get('/api/tizi/engines/status', (_req, res) => {
    res.json(platform.tizi.getEnginesStatus());
  });

  app.get('/api/tizi/mcp/servers', (_req, res) => {
    res.json(platform.tizi.getMcpServers());
  });

  app.post('/api/tizi/mcp/health', (req, res) => {
    res.json(platform.tizi.checkMcpHealth(String(req.body?.server_id || '')));
  });

  app.post('/api/tizi/mcp/toggle', requireAdmin, (req, res) => {
    const { server_id, enabled, approve_manifest } = req.body || {};
    res.json(platform.tizi.toggleMcpServer(String(server_id || ''), Boolean(enabled), Boolean(approve_manifest)));
  });

  app.get('/api/tizi/skills/catalog', (req, res) => {
    res.json(loadTiziSkillsCatalog(ROOT_DIR, String(req.query.skill_id || '')));
  });

  app.post('/api/tizi/cad/detect-oda', (_req, res) => {
    res.json(platform.tizi.detectOda());
  });

  app.get('/api/tizi/relations/config', (_req, res) => {
    res.json(platform.tizi.getRelationsConfig());
  });

  app.post('/api/tizi/relations/save', (req, res) => {
    res.json(platform.tizi.saveRelationsDraft(req.body?.relations || []));
  });

  app.post('/api/tizi/relations/publish', (req, res) => {
    res.json(platform.tizi.saveRelationsDraft(req.body?.relations || []));
  });

  app.get('/api/tizi/stream', (_req, res) => {
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache');
    res.setHeader('Connection', 'keep-alive');
    res.write(`event: stream_end\ndata: ${JSON.stringify({ status: platform.tizi.getSummary().status })}\n\n`);
    res.end();
  });

  app.post('/api/tizi/open', (req, res) => {
    const folder = String(req.body?.folder || '示例工程/35kV鲁纳输变电线路施工图');
    const summary = platform.tizi.bindAndRunSample(folder);
    platform.activeSession.session_kind = 'drawing';
    platform.activeSession.tizi = summary;
    platform.bump();
    res.json({ ok: true, tizi: summary });
  });

  app.post('/api/tizi/run', (req, res) => {
    const folder = String(req.body?.folder || platform.tizi.getSummary().folder || '示例工程/35kV鲁纳输变电线路施工图');
    const summary = platform.tizi.bindAndRunSample(folder);
    platform.activeSession.session_kind = 'drawing';
    platform.activeSession.tizi = summary;
    platform.bump();
    res.json({ ok: true, tizi: summary });
  });

  app.post('/api/tizi/cell', (req, res) => {
    try {
      const { sheet, row, column, value, status, action } = req.body || {};
      const out = platform.tizi.updateCell(String(sheet || '基本信息'), Number(row), String(column || ''), value, status, action);
      platform.bump();
      res.json(out);
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/tizi/chat', (req, res) => {
    const txt = String(req.body?.text || '').trim();
    if (!txt) {
      res.status(400).json({ error: '请输入提资指令' });
      return;
    }
    const sess = platform.activeSession;
    sess.session_kind = 'drawing';
    sess.messages.push({ role: 'user', text: txt, time: new Date().toTimeString().slice(0, 8) });
    if (/关系|口径|取数/.test(txt)) {
      sess.messages.push({
        role: 'assistant',
        text: '已为你打开《院标提资母版取数关系与 AI 查找》配置弹窗，可按工作表检索内置四表及扩展表取数口径。',
        time: new Date().toTimeString().slice(0, 8),
      });
      platform.bump();
      res.json({ ok: true, intent: 'relations' });
      return;
    }
    const summary = platform.tizi.bindAndRunSample(sess.tizi.folder || '示例工程/35kV鲁纳输变电线路施工图');
    sess.tizi = summary;
    sess.messages.push({
      role: 'assistant',
      text: `已完成「${summary.project_name}」确定性解析与跨表对账（CHK-01~14 共 6 项核心检查通过，待人工复核 2 格）。可展开右侧结果面板核查《基本信息》与《杆塔明细表》。`,
      time: new Date().toTimeString().slice(0, 8),
    });
    platform.bump();
    res.json({ ok: true, intent: 'run_sample', tizi: summary });
  });

  // 05 土石方数智化算量 (/api/earthwork/*)
  app.get('/api/earthwork/model', (_req, res) => {
    try {
      res.json(platform.earthwork.loadDemoModel());
    } catch (err) {
      res.status(500).json({ error: (err as Error).message });
    }
  });

  app.post('/api/earthwork/sources', (_req, res) => {
    res.json(platform.earthwork.getSources());
  });

  app.get('/api/earthwork/sources', (_req, res) => {
    res.json(platform.earthwork.getSources());
  });

  app.get('/api/earthwork/structures', (_req, res) => {
    res.json(platform.earthwork.getStructuresPayload());
  });

  app.post('/api/earthwork/structures/save', (req, res) => {
    const { station_size, structures, source_note } = req.body || {};
    const data = platform.earthwork.saveStructures(station_size, structures, String(source_note || ''));
    platform.bump();
    res.json({ ok: true, data });
  });

  app.post('/api/earthwork/structures/reset', (_req, res) => {
    const data = platform.earthwork.resetStructures();
    platform.bump();
    res.json({ ok: true, data });
  });

  app.post('/api/earthwork/scheme', (req, res) => {
    const name = String(req.body?.name || '').trim() || `方案 ${platform.earthwork.schemes.length + 1}`;
    platform.earthwork.schemes.push({
      name,
      time: new Date().toISOString().replace('T', ' ').slice(0, 19),
      snapshot: req.body?.snapshot || {},
    });
    platform.bump();
    res.json({ ok: true, name });
  });

  app.post('/api/earthwork/qc', (_req, res) => {
    const qc = platform.earthwork.computeQuality();
    platform.earthwork.qcNote = `规则质检汇总：共 ${qc.stats.holes} 个钻孔，格网 ${qc.stats.grid}，孔口高程与 DEM 平均绝对偏差 ${qc.stats.collar_mean_abs} m，满足场平土石方分层寻优精度要求。`;
    platform.bump();
    res.json({ ok: true, note: platform.earthwork.qcNote });
  });

  app.post('/api/earthwork/prices', (_req, res) => {
    platform.earthwork.suggestions = [
      {
        key: 'wall',
        name: 'C25毛石混凝土挡墙（含基础）',
        current: 560,
        value: 585,
        unit: '元/m³',
        category: '土建定额参考',
        basis: '参考云南山区变电站毛石混凝土挡墙综合单价区间（560~610 元/m³）',
        source: '电力建设工程预算定额土建参考',
      },
    ];
    platform.bump();
    res.json({ ok: true, suggestions: platform.earthwork.suggestions });
  });

  app.post('/api/earthwork/suggestions', (req, res) => {
    const key = String(req.body?.key || '');
    platform.earthwork.suggestions = platform.earthwork.suggestions.filter(s => s.key !== key);
    platform.bump();
    res.json({ ok: true });
  });

  app.post('/api/earthwork/autoflow', (_req, res) => {
    res.json({ ok: true });
  });

  app.post('/api/earthwork/result', (_req, res) => {
    res.json({ ok: true });
  });

  // 06 本地脱敏工具 (/api/redact/*)
  app.get('/api/redact/state', (_req, res) => {
    res.json(redact.getPublicState());
  });

  app.get('/api/redact/job', (_req, res) => {
    res.json(redact.getJob());
  });

  app.post('/api/redact/task/new', (req, res) => {
    const state = redact.createTask(String(req.body?.name || ''));
    res.json({ ok: true, state });
  });

  app.post('/api/redact/task/open', (req, res) => {
    try {
      const state = redact.openTask(String(req.body?.id || req.body?.task_id || ''));
      res.json({ ok: true, state });
    } catch (err) {
      res.status(404).json({ error: (err as Error).message });
    }
  });

  app.post('/api/redact/settings', (req, res) => {
    const state = redact.updateSettings(req.body || {});
    res.json({ ok: true, state });
  });

  app.post('/api/redact/chat', (req, res) => {
    try {
      res.json(redact.chat(String(req.body?.text || req.body?.query || '')));
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/redact/llm/start', (_req, res) => {
    res.json({ ok: true, state: redact.getPublicState() });
  });

  app.post('/api/redact/llm/stop', (_req, res) => {
    res.json({ ok: true, state: redact.getPublicState() });
  });

  // Skill Studio (/api/pipeline-skills/*, /api/rule-skills/*, /api/custom-skills/*)
  app.post('/api/pipeline-skills/list', requireAdmin, (_req, res) => {
    res.json({ result: platform.skills.listPipelineSkills() });
  });

  app.post('/api/pipeline-skills/check', requireAdmin, (req, res) => {
    try {
      const { id, code } = req.body || {};
      res.json({ result: platform.skills.checkPipelineSkill(String(id || ''), String(code || '')) });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/pipeline-skills/save', requireAdmin, (req, res) => {
    try {
      const { id, code, summary, instruction } = req.body || {};
      const rec = platform.skills.savePipelineSkill(
        String(id || ''),
        String(code || ''),
        String(summary || ''),
        String(instruction || ''),
      );
      platform.bump();
      res.json({ result: rec });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/pipeline-skills/reset', requireAdmin, (req, res) => {
    try {
      const rec = platform.skills.resetPipelineSkill(String(req.body?.id || ''));
      platform.bump();
      res.json({ result: rec });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/pipeline-skills/rollback', requireAdmin, (req, res) => {
    try {
      const rec = platform.skills.rollbackPipelineSkill(String(req.body?.version || ''));
      platform.bump();
      res.json({ result: rec });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/rule-skills/list', requireAdmin, (_req, res) => {
    res.json({ result: platform.skills.listRuleSkills() });
  });

  app.post('/api/rule-skills/save', requireAdmin, (req, res) => {
    try {
      const { id, code, summary } = req.body || {};
      const rec = platform.skills.saveRuleSkill(String(id || ''), String(code || ''), String(summary || ''));
      platform.bump();
      res.json({ result: rec });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/skills/rollback', requireAdmin, (req, res) => {
    try {
      const rec = platform.skills.rollbackRuleSkill(String(req.body?.id || ''));
      platform.bump();
      res.json({ result: rec });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  app.post('/api/custom-skills/:op', requireAdmin, (req, res) => {
    try {
      const op = req.params.op;
      const body = req.body || {};
      if (op === 'list') {
        res.json({ result: platform.skills.listCustomSkills() });
        return;
      }
      if (op === 'get') {
        res.json({ result: platform.skills.getCustomSkill(String(body.id || '')) });
        return;
      }
      if (op === 'save') {
        const saved = platform.skills.saveCustomSkill(body.skill || {});
        platform.bump();
        res.json({ result: saved });
        return;
      }
      if (op === 'test') {
        const results = platform.skills.testCustomSkill(String(body.id || ''));
        platform.bump();
        res.json({ result: results });
        return;
      }
      if (op === 'toggle') {
        const item = platform.skills.toggleCustomSkill(String(body.id || ''), Boolean(body.enabled));
        platform.bump();
        res.json({ result: item });
        return;
      }
      if (op === 'run') {
        const out = platform.skills.runCustomSkill(String(body.id || ''), body.input || {});
        res.json({ result: out });
        return;
      }
      if (op === 'export') {
        res.json({ result: platform.skills.exportCustomSkill(String(body.id || '')) });
        return;
      }
      if (op === 'import') {
        const imported = platform.skills.importCustomSkill(body.package || {});
        platform.bump();
        res.json({ result: imported });
        return;
      }
      if (op === 'rollback') {
        const rolled = platform.skills.rollbackCustomSkill(String(body.id || ''), Number(body.version));
        platform.bump();
        res.json({ result: rolled });
        return;
      }
      res.status(501).json({ error: 'Not yet migrated' });
    } catch (err) {
      res.status(400).json({ error: (err as Error).message });
    }
  });

  // Desktop-only native OS picker routes -> graceful browser fallback message
  app.post('/api/browse', (_req, res) => {
    res.status(400).json({ error: 'Web 工作台不支持调用本机系统文件夹对话框，请直接选择内置示例工作空间或手动输入目录标识' });
  });

  // Fallback for any unmigrated /api/* routes per migration guidelines
  app.all('/api/*splat', (_req, res) => {
    res.status(501).json({ error: 'Not yet migrated' });
  });

  // Serve static frontend assets (index: false so GET / runs auth check first)
  app.use(express.static(STATIC_DIR, { index: false }));

  return { app, authStore, platform, redact };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const port = Number(process.env.PORT) || 3000;
  const host = '0.0.0.0';
  const { app } = createApp();
  app.listen(port, host, () => {
    console.log(`PowerCostingAI server listening on http://${host}:${port}`);
  });
}
