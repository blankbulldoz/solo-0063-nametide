import {node} from './render.js';

const REASON_TEXT = {
  bootstrap_cycle: 'NS 地址相互等待，引导成环',
  endpoint_mismatch: '取得的地址不匹配当秒实际端点',
  unresolved_ns: 'NS 名没有可沿权威路径取得的地址',
  no_referral: '父区此时没有该委派切点',
  no_endpoint_data: '该秒缺少子区端点时段数据',
  parent_missing: '所选站点此时未服务父区',
};

const STEP_TITLE = {
  seed: '父区起点（观察者已有地址）',
  referral: '沿父区权威取得引荐',
  referral_missing: '父区缺少委派切点',
  cache_ns: '旧引荐 NS 缓存',
  cache_address: '旧引荐地址缓存',
  endpoint_match: '子区端点匹配',
  address_query: '沿已建立权威路径查询 NS 地址',
  cycle: '检测到引导环',
  hop_limit: '引导跳数超限',
  no_endpoint_segment: '没有活动端点时段',
};

function codeLine(text) {
  return node('code', text, 'mono boot-code');
}

function rrLine(record) {
  return `${record.owner}  ${record.kind}  TTL ${record.ttl}  →  ${record.values.join('、')}`;
}

function stateText(state) {
  return {valid: '有效', expired: '已到期', not_yet: '尚未到取数时刻'}[state] || state;
}

function stepView(step) {
  const card = node('div', '', 'boot-step');
  card.append(node('div', STEP_TITLE[step.kind] || step.kind, 'boot-step-title'));
  if (step.kind === 'seed') {
    const addresses = step.addresses.map(item => typeof item === 'string'
      ? item : `${item.name ? item.name + ' ' : ''}${item.ip}`).join('、');
    card.append(codeLine(`${step.zone}  ${addresses}（来源：${step.source === 'request' ? '请求指定' : '父区顶点 glue'}）`));
  } else if (step.kind === 'referral') {
    card.append(node('p', `父区 ${step.zone} 序列 ${step.serial} · 委派切点 ${step.cut}`, 'muted'));
    card.append(codeLine(rrLine(step.ns)));
    if (step.glue.length) for (const glue of step.glue) card.append(codeLine(`glue ${rrLine(glue)}`));
    else card.append(node('p', '引荐未随附域内地址线索（跨切 NS 需另沿权威路径解析）', 'muted'));
  } else if (step.kind === 'referral_missing') {
    card.append(codeLine(`父区 ${step.zone} 在该版本中没有切点 ${step.cut}`));
  } else if (step.kind === 'cache_ns') {
    card.append(codeLine(`NS ${step.names.join('、')} · TTL ${step.ttl} · 取数于 ${step.fetched_at}s · 截止 ${step.expires_at}s · ${stateText(step.state)}`));
    card.dataset.tone = step.state === 'valid' ? 'ok' : 'bad';
  } else if (step.kind === 'cache_address') {
    card.append(codeLine(`${step.name} → ${step.ip} · TTL ${step.ttl} · 截止 ${step.expires_at}s · ${stateText(step.state)}`));
    card.dataset.tone = step.state === 'valid' ? 'ok' : 'bad';
  } else if (step.kind === 'endpoint_match') {
    const segment = step.segment ? `（端点时段 [${step.segment[0]}, ${step.segment[1]})）` : '（无活动时段）';
    card.append(codeLine(`${step.zone}  ${step.name} → ${step.ip}  ${step.ok ? '✓ 命中当秒实际服务端点' : '✗ 与当秒端点不符'} ${segment}`));
    card.dataset.tone = step.ok ? 'ok' : 'bad';
  } else if (step.kind === 'address_query') {
    card.append(codeLine(`查询 ${step.name}（所有者区 ${step.owner}，经已打通端点 ${step.via ?? '?'}）→ ${step.answers.join('、') || '无地址答案'} · 答案来源 ${step.source}`));
    card.dataset.tone = step.answers.length ? 'ok' : 'bad';
  } else if (step.kind === 'cycle') {
    card.append(codeLine(`环路径：${step.path.join(' → ')}`));
    card.append(codeLine(`相互等待的 NS 名：${step.via.join(' → ')}`));
    card.dataset.tone = 'cycle';
  } else if (step.kind === 'no_endpoint_segment') {
    card.append(codeLine(`区 ${step.zone} 在 ${step.station} 当秒没有端点时段数据`));
    card.dataset.tone = 'bad';
  } else {
    card.append(codeLine(JSON.stringify(step)));
  }
  return card;
}

function outcomeView(personaLabel, outcome) {
  if (!outcome) return node('p', '未提供旧引荐记录，不评估持有路径。', 'muted');
  const wrap = node('details', '', 'boot-evidence');
  const summary = node('summary');
  const badge = node('span', outcome.reachable ? '可走' : '走不通', `chip ${outcome.reachable ? 'chip-ok' : ''}`);
  if (!outcome.reachable) badge.dataset.tone = 'error';
  summary.append(node('strong', personaLabel), badge);
  if (!outcome.reachable && outcome.reason_text) summary.append(node('span', outcome.reason_text, 'muted'));
  if (outcome.reachable && outcome.matched) {
    summary.append(node('span', `命中 ${outcome.matched.name} → ${outcome.matched.ip}（${outcome.matched.source}）`, 'muted mono'));
  }
  if (outcome.mode === 'fresh_fallback') summary.append(node('span', '旧缓存到期，已退回新引荐', 'muted'));
  wrap.append(summary);
  const body = node('div', '', 'boot-steps');
  for (const step of outcome.steps) body.append(stepView(step));
  wrap.append(body);
  return wrap;
}

function stripRow(label, segments, personaKey, span) {
  const row = node('div', '', 'boot-strip-row');
  row.append(node('span', label, 'boot-strip-label'));
  const track = node('div', '', 'boot-segments');
  for (const segment of segments) {
    const outcome = segment[personaKey];
    const ok = outcome?.reachable;
    const bar = node('div', '', `boot-seg ${ok ? 'ok' : 'bad'}`);
    const width = Math.max(0.6, ((segment.to - segment.from) / span) * 100);
    bar.style.width = `${width}%`;
    bar.textContent = width > 6 ? `${segment.from}–${segment.to}` : '';
    bar.title = `[${segment.from}, ${segment.to}) ${ok ? '可走' : '走不通'}${outcome?.reason_text ? ' · ' + outcome.reason_text : ''}`;
    track.append(bar);
  }
  row.append(track);
  return row;
}

function segmentTable(report) {
  const table = node('table', '', 'boot-table');
  const head = table.createTHead().insertRow();
  for (const label of ['时间段（半开秒）', '冷启动 · 新引荐', '持有旧引荐', '证据链']) head.append(node('th', label));
  const body = table.createTBody();
  for (const segment of report.segments) {
    const tr = body.insertRow();
    tr.insertCell().append(node('code', `[${segment.from}, ${segment.to})`));
    for (const key of ['cold', 'old']) {
      const cell = tr.insertCell();
      const outcome = segment[key];
      if (!outcome) {
        cell.append(node('span', '未评估', 'chip chip-muted'));
        continue;
      }
      const chip = node('span', outcome.reachable ? '可走' : '走不通', 'chip');
      if (!outcome.reachable) chip.dataset.tone = 'error';
      else chip.classList.add('chip-ok');
      cell.append(chip);
      if (outcome.reason_text) cell.append(node('div', outcome.reason_text, 'boot-reason muted'));
      if (outcome && !outcome.reachable && outcome.cycle) {
        cell.append(node('div', `环：${outcome.cycle.path.join(' → ')}`, 'boot-reason mono'));
      }
    }
    const evidence = tr.insertCell();
    evidence.append(outcomeView('冷启动证据', segment.cold));
    evidence.append(outcomeView('旧引荐证据', segment.old));
  }
  return table;
}

export function bootstrapView(report) {
  const view = node('div', '', 'stack');
  const summary = node('header', '', 'boot-summary');
  summary.append(node('h3', `${report.parent} 的委派 ${report.delegation} · ${report.station} · [${report.start}, ${report.end})`));
  summary.append(node('p', `跨度 ${report.span.toLocaleString()} 秒；边界 ${report.boundaries.length} 个；`
    + `事件求值 ${report.evaluated_intervals} 次，合并为 ${report.segments.length} 个结果时段（未逐秒重查）。`, 'muted'));
  const ranges = node('div', '', 'boot-ranges');
  for (const [label, key] of [['冷启动可达区间', 'cold'], ['旧引荐可达区间', 'old']]) {
    const line = node('p');
    line.append(node('strong', `${label}：`));
    const rangesValue = report.reachable_ranges[key] || [];
    line.append(rangesValue.length
      ? node('code', rangesValue.map(([a, b]) => `[${a}, ${b})`).join('  '), 'mono')
      : node('span', '无', 'muted'));
    ranges.append(line);
  }
  summary.append(ranges);
  view.append(summary);

  const strip = node('div', '', 'panel boot-strip');
  strip.append(stripRow('冷启动', report.segments, 'cold', report.span || 1));
  if (report.has_old_referral) strip.append(stripRow('旧引荐', report.segments, 'old', report.span || 1));
  const legend = node('div', '', 'boot-legend');
  legend.append(node('span', '● 可走', 'boot-legend-ok'), node('span', '● 走不通', 'boot-legend-bad'),
    node('span', '条宽按演练跨度比例', 'muted'));
  strip.append(legend);
  view.append(strip);
  view.append(segmentTable(report));
  return view;
}

export function fillBootstrapForm(form, sample) {
  form.elements.parent.value = sample.parent;
  form.elements.delegation.value = sample.delegation;
  form.elements.station.value = sample.station;
  form.elements.start.value = sample.start;
  form.elements.end.value = sample.end;
  if (form.elements.parent_address) form.elements.parent_address.value = sample.parent_address || '';
  form.elements.endpoints.value = JSON.stringify(sample.endpoints, null, 2);
  form.elements.old_referral.value = sample.old_referral ? JSON.stringify(sample.old_referral, null, 2) : '';
}
