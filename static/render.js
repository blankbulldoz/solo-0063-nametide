const labels = {
  answer:'有记录', alias:'别名', nodata:'名称存在，缺该类型', nxdomain:'名称不存在', referral:'引荐子区',
  outside:'区外', alias_loop:'别名成环', external_target:'目标区未装载', hop_limit:'超过跳数上限',
  before:'基准', after:'候选', same:'一致', evidence:'仅来源证据变化', dns:'DNS 答案变化', hit:'缓存命中', miss:'新取答案',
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
  if (['nxdomain', 'nodata', 'referral', 'dns'].includes(status)) item.dataset.tone = 'attention';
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

function keyValue(pairs) {
  const element = node('dl', '', 'kv');
  for (const [key, value] of pairs) {
    element.append(node('dt', key), node('dd', String(value)));
  }
  return element;
}

export function rehearsalView(report) {
  const view = node('div', '', 'stack');
  if (!report.feasible) {
    view.append(node('h3', '无合法排程', 'error-title'));
    for (const blocker of report.blockers) {
      const card = node('details', '', 'result-row');
      card.append(node('summary', blocker.scope || 'blocker'));
      card.append(keyValue(Object.entries(blocker).filter(([k]) => k !== 'scope')));
      view.append(card);
    }
    if (report.greedy?.breach) {
      view.append(node('h3', '逐站最早改指的贪心方案'),
        node('p', `${report.greedy.breach.code}：${report.greedy.breach.detail}`, 'muted'));
    }
    view.append(node('p', `搜索节点 ${report.stats.nodes} · 剪枝 ${report.stats.pruned}`, 'muted mono'));
    return view;
  }
  const obj = report.objectives;
  const head = node('header', '', 'timeline-header');
  head.append(node('strong', '可排'),
    node('span', `最晚父区改指 ${obj.last_repoint}s · 两代并存总时长 ${obj.coexistence_total}s`, 'muted mono'));
  view.append(head);
  view.append(node('h3', '最优性'));
  const proof = node('ul', '', 'proof');
  report.proof.stages.forEach(line => proof.append(node('li', line)));
  view.append(proof);

  view.append(node('h3', '选定时间线'));
  const rows = report.timeline.map(step =>
    [String(step.at), step.station, step.phase_text, step.apex, String(step.serial)]);
  view.append(table(['演练秒', '站点', '操作', '权威区', '序列'], rows));

  view.append(node('h3', '各站关键观察'));
  for (const [station, observations] of Object.entries(report.station_observations)) {
    const card = node('details', '', 'result-row');
    card.append(node('summary', station, 'mono'));
    card.append(table(['秒', '状态', 'TTL', '回答地址', '在该站仍在服'],
      observations.map(row => [String(row.at), row.status, String(row.ttl),
        row.addresses.join('、'), row.live.join('、')])));
    view.append(card);
  }
  if (report.greedy) {
    view.append(node('h3', '逐站最早改指的贪心方案'));
    if (report.greedy.feasible) view.append(node('p', '该输入下贪心恰好可行。', 'muted'));
    else view.append(node('p', `贪心违反跨站观察者条件：${report.greedy.breach.code} — ${report.greedy.breach.detail}`, 'muted'));
  }
  view.append(node('p',
    `搜索节点 ${report.stats.nodes} · 剪枝 ${report.stats.pruned} · 只读 ${report.read_only}`, 'muted mono'));
  return view;
}
