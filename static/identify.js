import {answerText, node} from './render.js';

const id = key => document.getElementById(key);
export const splitQuery = key => {
  const at = key.lastIndexOf(' ');
  return {name: key.slice(0, at), kind: key.slice(at + 1)};
};

const tags = report => Object.fromEntries(report.candidates.map(candidate =>
  [candidate.identity, `序列 ${candidate.serial} · ${candidate.identity.slice(0, 12)}`]));

const badge = (text, tone) => {
  const item = node('span', text, 'chip');
  if (tone) item.dataset.tone = tone;
  return item;
};

export function paintCandidates(images, apex) {
  const host = id('identify-candidates');
  const legend = host.querySelector('legend');
  const checked = new Set([...host.querySelectorAll('input:checked')].map(box => box.value));
  const items = images.filter(image => image.apex === apex).map(image => {
    const label = node('label');
    const box = node('input');
    box.type = 'checkbox';
    box.value = image.identity;
    box.checked = checked.has(image.identity);
    label.append(box, node('span', `序列 ${image.serial} · ${image.identity.slice(0, 12)}`, 'mono'));
    return label;
  });
  host.replaceChildren(...[legend, ...(items.length ? items : [node('p', '该起始区没有已封存映像。', 'muted')])]);
}

function branchView(report, names, tree, depth) {
  if (tree.candidates) {
    const names_ = tree.candidates.map(identity => names[identity]).join('；');
    const leaf = node('li');
    leaf.append(tree.candidates.length > 1
      ? node('span', `混在一起：${names_}`)
      : node('strong', `确定为 ${names_}`));
    return leaf;
  }
  const item = node('li');
  item.append(node('span', `第 ${depth} 问 ${tree.query}`, 'mono'));
  const list = node('ul', '', 'plan-tree');
  for (const branch of tree.branches) {
    const row = node('li');
    const sub = node('ul', '', 'plan-tree');
    sub.append(branchView(report, names, branch.node, depth + 1));
    row.append(node('span', `若 ${answerText(report.answers[branch.answer])}`), sub);
    list.append(row);
  }
  item.append(list);
  return item;
}

export function planView(report) {
  const names = tags(report);
  const view = node('div', '', 'stack');
  const {optimal, plan, fixed} = report;
  const lines = [];
  lines.push(optimal.max_remaining === 1
    ? `按上一条答复改下一问，分清全部 ${report.candidates.length} 个候选的最少查询为 ${optimal.depth} 次。`
    : `允许查询最坏仍剩 ${optimal.max_remaining} 个候选一组，部分候选靠这些查询永远无法分清。`);
  const verdict = plan.within_budget
    ? [`预算 ${report.budget} 次足够，最坏 ${plan.depth} 次分清。`, null]
    : [`预算 ${report.budget} 次不够，最坏仍剩 ${plan.max_remaining} 个候选混在一起。`, 'attention'];
  const head = node('p');
  head.append(node('span', lines[0]), ' ', badge(verdict[0], verdict[1]));
  view.append(head);
  if (fixed) {
    const stuck = fixed.best.max_remaining > 1
      ? `不看答复固定发 ${fixed.best.queries.length} 问（${fixed.best.queries.join('；')}），最坏仍剩 ${fixed.best.max_remaining} 个候选`
      : `不看答复固定发 ${fixed.best.queries.length} 问也能分清`;
    const enough = fixed.min_queries === null
      ? '固定发问无法分清全部候选' : `固定发问分清全部最少要 ${fixed.min_queries} 次`;
    view.append(node('p', `${stuck}；${enough}。`, 'muted'));
  }
  if (plan.groups.length) {
    const stuck = node('div', '', 'stack');
    stuck.append(node('p', '仍会混在一起的候选：'));
    for (const group of plan.groups)
      stuck.append(node('code', group.map(identity => names[identity]).join('；')));
    view.append(stuck);
  }
  view.append(node('h3', '方案分支'));
  const tree = node('ul', '', 'plan-tree');
  tree.append(branchView(report, names, plan.tree, 1));
  view.append(tree);
  return view;
}

function outcomeView(report, names, progress) {
  const box = node('div', '', 'outcome');
  if (progress.contradiction) {
    box.dataset.tone = 'error';
    const clash = progress.observed[progress.contradiction.index];
    box.append(badge(`第 ${progress.contradiction.index + 1} 条观察与所有候选矛盾`, 'error'),
      node('p', `${clash.query} 的答复「${answerText(clash.answer)}」不在任何候选的预测中。`),
      node('p', `矛盾前候选：${progress.contradiction.before.map(identity => names[identity]).join('；')}`, 'muted'));
    return box;
  }
  if (progress.remaining.length === 1) {
    box.append(badge('识别结果'),
      node('p', `现场区版本为 ${names[progress.remaining[0]]}`),
      node('p', `共用 ${progress.used} 次查询。`, 'muted'));
    return box;
  }
  box.dataset.tone = 'attention';
  box.append(badge('预算内无法继续区分', 'attention'),
    node('p', `仍混在一起的 ${progress.remaining.length} 个候选：`),
    node('code', progress.remaining.map(identity => names[identity]).join('；')));
  return box;
}

export function sessionView(report, handlers) {
  const names = tags(report);
  const progress = report.progress;
  const view = node('div', '', 'stack');
  view.append(node('p', `已发 ${progress.used} / ${report.budget} 问 · 剩余 ${progress.remaining.length} 个候选`, 'muted'));
  for (const [index, step] of progress.observed.entries()) {
    const row = node('p', '', 'observation');
    row.append(node('span', `${index + 1}. ${step.query}`, 'mono'), node('span', answerText(step.answer)));
    view.append(row);
  }
  if (progress.done) {
    view.append(outcomeView(report, names, progress));
  } else {
    const next = node('p');
    next.append(node('span', '下一问 '), node('strong', progress.next, 'mono'));
    view.append(next);
    const counts = new Map();
    for (const identity of progress.remaining) {
      const aid = report.signatures[identity][progress.next];
      counts.set(aid, (counts.get(aid) || 0) + 1);
    }
    const branches = node('div', '', 'branch-list');
    for (const [aid, count] of counts) {
      const pick = node('button', `${answerText(report.answers[aid])}（${count} 个候选）`);
      pick.type = 'button';
      pick.addEventListener('click', () => handlers.pick(report.answers[aid]));
      branches.append(pick);
    }
    const other = node('button', '现场答复不在其中');
    other.type = 'button';
    other.dataset.tone = 'error';
    other.addEventListener('click', handlers.other);
    branches.append(other);
    view.append(branches);
  }
  const controls = node('div', '', 'buttons');
  if (progress.used) {
    const undo = node('button', '撤销上一条');
    undo.type = 'button';
    undo.addEventListener('click', handlers.undo);
    controls.append(undo);
  }
  const restart = node('button', '重新开始');
  restart.type = 'button';
  restart.addEventListener('click', handlers.restart);
  controls.append(restart);
  view.append(controls);
  return view;
}
