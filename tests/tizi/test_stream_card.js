// 无网络、无浏览器依赖；测试真实 EventSource 订阅及回放、进度卡文案。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Stream {
  listeners = {};
  addEventListener(key, fn) { this.listeners[key] = fn; }
  send(event) { this.listeners[event.kind]({ data: JSON.stringify(event) }); }
  close() {}
}
const host = { querySelector() {}, querySelectorAll() { return []; }, innerHTML: '' };
const freshStreamState = () => ({
  runId: '', lastSeq: 0, status: 'idle', elapsedMs: 0, steps: [], sheets: {}, activities: [], userToggledStages: {},
});
const T = {
  streamState: freshStreamState(), freshStreamState, escHtml: String, streamHostEl: host, sessionId: 'A',
  statusData: { tizi: { status: 'running' } }, tiziSummary: () => T.statusData.tizi, workbookSummary: () => ({}),
  schedulePoll() {}, isRunning: () => true, hasRows: () => false, hasFormalExports: () => false,
  loadStatus: async () => {}, renderWorkBuddyTraceItems: items => items.map(i => i.title).join(''),
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/tizi/stream-card.js'), 'utf8'), {
  window: { __TIZI__: T }, view: 'drawing', requestAnimationFrame: fn => { fn(); return 0; },
  EventSource: Stream, $: () => null, setInterval: () => 1, clearInterval() {}, console,
});
const events = [
  { kind: 'run_start' },
  { kind: 'node_start', node: 'n1_ingest' },
  { kind: 'stage_start', stage: 'discover' },
  { kind: 'activity', stage: 'discover', title: '活动不重复' },
  { kind: 'ticker', stage: 'discover', completed: 12, total: 30, unit: '页' },
  { kind: 'stage_done', stage: 'discover', summary: '找到 30 页' },
  { kind: 'node_done', node: 'n1_ingest', summary: '找到 30 页' },
  { kind: 'vlm_patch_applied', sheet: '基础库', row_idx: 0, applied: 1 },
  { kind: 'hitl_interrupt', p0_count: 2 },
  { kind: 'run_done', harness_status: 'paused_hitl', interrupt: { p0_count: 2 }, elapsed_ms: 49000 },
].map((e, i) => ({ ...e, run_id: 'run-01', seq: i + 1 }));
T.connectTiziStream();
const stream = T.streamES;
for (const ev of events) {
  stream.send(ev);
  stream.send(ev);
  if (ev.kind === 'ticker') {
    assert.match(host.innerHTML, /已处理 12\/30 页/);
    assert.doesNotMatch(host.innerHTML, /96%/);
  }
}
assert.equal(T.streamState.status, 'paused_hitl');
assert.equal(T.streamState.steps.filter(s => s.id === 'discover').length, 1);
assert.equal(T.streamState.activities.length, 1);
assert.equal(host.innerHTML.split('活动不重复').length, 2);
assert.match(host.innerHTML, /P0 阻断 2 项/);
assert.doesNotMatch(host.innerHTML, /已生成正式版/);
assert.equal(T.streamState.elapsedMs, 49000);
T.hydrateStreamFromTrace({ run_id: 'run-01', running: true, last_seq: 5, events: events.slice(0, 5) });
assert.equal(T.streamState.status, 'paused_hitl');
T.streamState = freshStreamState();
T.statusData = { tizi: { status: 'paused_hitl' }, hitl_review: { p0_count: 2 } };
T.hydrateStreamFromTrace({ run_id: 'run-01', status: 'paused_hitl', last_seq: 10, events: events.slice(-2),
  stage_progress: { run_id: 'run-01', covered_seq: 10, events } });
assert.equal(T.streamState.activities.length, 1);
assert.equal(T.streamState.traceCollapsed, false);
T.sessionId = 'B';
T.streamState = freshStreamState();
T.connectTiziStream();
stream.send(events[0]);
assert.equal(T.streamState.runId, '');
T.streamES.send(events[0]);
T.streamES.send(events[4]);
assert.equal(T.streamState.gap, true);
T.hydrateStreamFromTrace({ run_id: 'run-01', running: true, last_seq: 5, events: events.slice(0, 5) });
assert.equal(T.streamState.activities.length, 1);
T.streamES.onerror();
assert.equal(T.streamState.status, 'running');
assert.match(host.innerHTML, /连接中断，正在恢复状态/);
