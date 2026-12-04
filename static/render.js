const labels = {
  answer:'有记录', alias:'别名', nodata:'名称存在，缺该类型', nxdomain:'名称不存在', referral:'引荐子区',
  outside:'区外', alias_loop:'别名成环', external_target:'目标区未装载', hop_limit:'超过跳数上限',
  before:'基准', after:'候选', same:'一致', evidence:'仅来源证据变化', dns:'DNS 答案变化', hit:'缓存命中', miss:'新取答案',
  converged:'已收敛', diverged:'未收敛',
};
const reasons = {
  exact:'精确名称', wildcard:'通配合成', missing_type:'现有名称缺记录类型', empty_nonterminal:'空非终端',
  no_synthesis_source:'最接近祖先下无通配来源', zone_cut:'委派边界', outside_zone:'当前区不覆盖此名称',
};

export function node(tag, text = '', className = '') {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  return item;
}

export function chip(status) {
  const item = node('span', labels[status] || status, 'chip');
  if (['nxdomain', 'nodata', 'referral', 'dns', 'diverged'].includes(status)) item.dataset.tone = 'attention';
  if (['alias_loop', 'hop_limit', 'outside'].includes(status)) item.dataset.tone = 'error';
  return item;
}

export function table(headers, rows) {
  const output = node('table');
  const head = output.createTHead().insertRow();
  headers.forEach(label => head.append(node('th', label)));
  const body = output.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) {
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    }
  }
  return output;
}

function rrset(record) {
  return `${record.owner} · ${record.kind} · ${record.values.join('、')} · TTL ${record.ttl} 秒`;
}

function hopCard(hop) {
  const card = node('article', '', 'hop');
  const head = node('header');
  head.append(node('h3', `${hop.question.name} ${hop.question.kind}`, 'mono'), chip(hop.status));
  card.append(head, node('p', `${hop.zone}  序列 ${hop.serial}  ·  ${reasons[hop.reason]}`));
  if (hop.closest) card.append(node('p', `最接近祖先 ${hop.closest}  ·  记录来源 ${hop.source ?? '无'}`, 'mono'));
  if (hop.record) card.append(node('code', rrset(hop.record)));
  if ('negative_ttl' in hop) card.append(node('p', `否定 TTL ${hop.negative_ttl} 秒`));
  if (hop.referral) {
    card.append(node('p', `委派到 ${hop.referral.cut}`), node('code', rrset(hop.referral.ns)));
    for (const record of hop.referral.glue) card.append(node('code', rrset(record)));
    if (!hop.referral.glue.length) card.append(node('p', '无随附地址线索'));
  }
  return card;
}

export function pathView(reply) {
  const view = node('div', '', 'stack');
  if (reply.hops) {
    const summary = node('header', '', 'timeline-header');
    summary.append(chip(reply.status), node('span', `目标 ${reply.target} · 有效 TTL ${reply.ttl} 秒`, 'muted mono'));
    view.append(summary, ...reply.hops.map(hopCard));
  } else view.append(hopCard(reply));
  return view;
}

export function matrixView(report) {
  const piece = node('div');
  for (const row of report.rows) {
    const item = node('details', '', 'result-row');
    const summary = node('summary', `${row.query.name} ${row.query.kind}  `);
    summary.append(chip(row.change));
    item.append(summary);
    const panes = node('div', '', 'two-panels');
    for (const side of ['before', 'after']) {
      const view = node('div', '', 'stack');
      view.append(node('h3', labels[side]), pathView(row[side]));
      panes.append(view);
    }
    item.append(panes);
    piece.append(item);
  }
  return piece;
}

export function timelineView(events, current, onSelect) {
  const list = node('div', '', 'stack');
  for (const station of [...new Set(events.map(event => event.station))]) {
    const group = node('div');
    group.append(node('h3', station, 'mono'));
    const byTime = events.filter(event => event.station === station);
    for (const event of byTime) {
      const row = node('div', '', 'timeline-row');
      const control = node('button', `${event.at}s`, 'mono');
      control.type = 'button';
      control.setAttribute('aria-label', `探测 ${station} 第 ${event.at} 秒的 ${event.apex}`);
      control.addEventListener('click', () => onSelect(event));
      row.dataset.selected = String(current?.station === station && current.at === event.at && current.apex === event.apex);
      row.append(control, node('span', event.apex, 'mono'), node('span', `序列 ${event.serial}`, 'muted mono'));
      group.append(row);
    }
    list.append(group);
  }
  return list;
}

export function cacheView(report) {
  const rows = report.events.map(event => {
    const lookup = node('details');
    const summary = node('summary', `${event.query.name} ${event.query.kind}`, 'mono');
    lookup.append(summary, pathView(event.response));
    return [String(event.at), event.station, lookup, chip(event.cache), event.source_station,
      String(event.expires_at), chip(event.response.status)];
  });
  return table(['演练秒', '请求站点', '查询与原始回答', '缓存', '取数站点', '截止秒', '终点状态'], rows);
}

function combinationView(report, combo, onReplay) {
  const card = node('article', '', 'hop');
  if (combo.unavailable) {
    card.append(node('p', combo.unavailable, 'muted'));
    return card;
  }
  const head = node('header');
  for (const answer of combo.answers) head.append(chip(answer.status));
  card.append(head);
  combo.answers.forEach((answer, index) => {
    const probe = report.probes[index];
    card.append(node('p', `${probe.name} ${probe.kind}`, 'mono'), node('code', JSON.stringify(answer)));
  });
  const witness = node('details');
  witness.append(node('summary', '见证事件 · 可丢回缓存回放复验'));
  for (const event of combo.witness.events) {
    witness.append(node('p', `${event.at} ${event.station} ${event.apex} ${event.query.name} ${event.query.kind}`, 'mono'));
  }
  const send = node('button', '送入缓存回放复验');
  send.type = 'button';
  send.addEventListener('click', () => onReplay(combo.witness.events));
  witness.append(send);
  card.append(witness);
  return card;
}

export function convergeView(report, onReplay) {
  const view = node('div', '', 'stack');
  const work = report.work;
  view.append(node('p', `窗口 ${work.window_seconds} 秒 · 变化点 ${work.critical_seconds} 个 · 实际求值 ${work.evaluated_seconds} 秒 · 历史峰值 ${work.histories} 种 · 状态扩展 ${work.state_expansions} 次`, 'muted'));
  for (const interval of report.intervals) {
    const item = node('details', '', 'result-row');
    item.open = !interval.converged;
    const summary = node('summary', `${interval.start} – ${interval.end} 秒 · ${interval.combinations.length} 种答案组合 `);
    summary.append(chip(interval.converged ? 'converged' : 'diverged'));
    item.append(summary);
    const each = interval.per_probe.map(slot =>
      `${slot.probe.name} ${slot.probe.kind} ∈ {${slot.answers.map(answer => labels[answer.status] || answer.status).join('、')}}`);
    item.append(node('p', `逐探针可能：${each.join('；')}`, 'muted'));
    for (const combo of interval.combinations) item.append(combinationView(report, combo, onReplay));
    view.append(item);
  }
  return view;
}
