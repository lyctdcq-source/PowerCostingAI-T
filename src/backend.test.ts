import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { UserStore, parseCookieToken, buildSessionCookie } from './auth.ts';
import { KnowledgeStore, extractTokens, citation, STANDARD } from './knowledge.ts';
import { PriceStore, isPriceAnomaly, classifyPriceDeviation } from './prices.ts';
import { SkillsManager, executeCustomSkillCode } from './skills.ts';
import { loadTiziSkillsCatalog, TiziWorkspace } from './tizi.ts';
import { EarthworkWorkspace } from './earthwork.ts';
import { PlatformController } from './review.ts';

const ROOT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('UserStore authenticates default admin PBKDF2 hash and manages sessions', () => {
  const store = new UserStore();
  assert.throws(() => store.login('admin', 'wrong-pass'), /用户名或密码不正确/);

  const { token, user } = store.login('admin', 'admin123!@#', true);
  assert.ok(token.length >= 32);
  assert.equal(user.username, 'admin');
  assert.equal(user.admin, true);
  assert.equal(user.role_name, '管理员');

  const cookieHeader = buildSessionCookie(token, true, true);
  assert.match(cookieHeader, /SameSite=None; Secure/);
  const parsed = parseCookieToken(cookieHeader.split(';')[0]);
  assert.equal(parsed, token);
  assert.equal(store.current(parsed)?.username, 'admin');

  store.logout(token);
  assert.equal(store.current(token), null);
});

test('KnowledgeStore seeds built-in domain rules and supports Chinese bigram search & versioning', () => {
  const kb = new KnowledgeStore(ROOT_DIR);
  const all = kb.list();
  assert.ok(all.length >= 8, `Expected at least 8 seeded rules, got ${all.length}`);

  const toks = extractTokens('TMY-50×5铜母排');
  assert.ok(toks.includes('tmy-50'));
  assert.ok(toks.includes('铜母'));
  assert.ok(toks.includes('母排'));

  const hits = kb.search('铜母排 8900', 5);
  assert.ok(hits.length >= 1);
  assert.equal(hits[0].title, '铜母排长度重量换算');

  const savedV1 = kb.save({
    id: 'std-test-1',
    title: '架空输电线路设计规范导地线间距',
    content: '110kV~500kV 导地线间距校验条文',
    source: '110kV~750kV架空输电线路设计规范',
    kind: STANDARD,
    standard: 'GB 50545-2010',
    clause: '7.0.2',
    edition: '2010',
  });
  assert.equal(savedV1.version, 1);
  assert.equal(citation(savedV1), 'GB 50545-2010《110kV~750kV架空输电线路设计规范》第7.0.2条（2010版）');

  const savedV2 = kb.save({
    ...savedV1,
    content: '110kV~500kV 导地线间距校验条文（修订版）',
    approved: 1,
  });
  assert.equal(savedV2.version, 2);
  assert.equal(kb.history('std-test-1').length, 1);
});

test('PriceStore detects anomalies, classifies deviations, imports, and publishes versions', () => {
  assert.equal(isPriceAnomaly(6250, 5280, 15), true);
  assert.equal(isPriceAnomaly(51200, 49800, 15), false);
  assert.equal(classifyPriceDeviation(1.2, 10, '大宗金属材料'), '一致');
  assert.equal(classifyPriceDeviation(3.5, 10, '大宗金属材料'), '基本一致');
  assert.equal(classifyPriceDeviation(14.0, 10, '一般材料'), '显著偏差');

  const store = new PriceStore();
  assert.ok(store.blocks.every(b => typeof b.id === 'number' && b.count >= 1 && b.first_row <= b.last_row));
  const res = store.importItems([
    { name: '复合绝缘子', spec: 'FXBW-35/70', unit: '支', price: 245, previous: 240, approved: true },
  ]);
  assert.equal(res.imported, 1);
  const ver = store.publish('2026年第4期');
  assert.equal(ver.period, '2026年第4期');
  assert.ok(ver.rows.length >= 2);
});

test('SkillsManager loads 15 pipeline skills, 9 rule skills, and tests custom skills', () => {
  const sm = new SkillsManager(ROOT_DIR);
  assert.equal(sm.listPipelineSkills().length, 15);
  assert.equal(sm.listRuleSkills().length, 9);

  const customList = sm.listCustomSkills();
  assert.ok(customList.some(s => s.id === 'material_cost_total'));
  const testRes = sm.testCustomSkill('material_cost_total');
  assert.equal(testRes.ok, true);

  const calc = executeCustomSkillCode(
    sm.getCustomSkill('material_cost_total').code,
    { items: [{ quantity: 3, price: 12.5 }, { quantity: 2, price: 5 }] },
  );
  assert.equal(calc.total, 47.5);
});

test('Tizi SKILL.md catalog and Earthwork demo model load real repository assets', () => {
  const catalog = loadTiziSkillsCatalog(ROOT_DIR, 'power-line-tizi-audit');
  assert.equal(catalog.ok, true);
  assert.ok(catalog.count >= 10);
  assert.ok(catalog.detail?.body.includes('CHK-01'));

  const tz = new TiziWorkspace(ROOT_DIR);
  const rel = tz.getRelationsConfig();
  assert.equal(rel.ok, true);
  assert.ok(Array.isArray(rel.builtin_mappings) && rel.builtin_mappings.length > 0);

  const ew = new EarthworkWorkspace(ROOT_DIR);
  const sources = ew.getSources();
  assert.ok(sources.holes.length >= 10);
  assert.ok(sources.quality.findings.length >= 3);

  const ctrl = new PlatformController(ROOT_DIR, '0.8.0');
  ctrl.loadFolder('35kV鲁纳输变电工程（内置样例）');
  const sess = ctrl.advanceReview();
  assert.equal(sess.stage, 3);
  assert.equal(sess.rows.length, 6);
  assert.equal(sess.rows[0].target_id, '101');
  assert.equal(sess.rows[0].source_id, '1');
  assert.equal(sess.price_results.length, 5);
  assert.ok(sess.price_results.every(r => typeof r.delta === 'number' && r.reference && r.item));
});
