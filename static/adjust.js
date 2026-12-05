import {imageOptions} from './release.js';
import {node, option, table} from './render.js';

function briefRow(name, item) {
  return item ? `${name} · ${item.at}s 序列 ${item.serial}` : `${name} · 无`;
}

function adjacency(item) {
  const pair = item.adjacency;
  if (!pair) return '端点缺口，替换后仅一侧相邻';
  if (pair.relation === 'forward') return '相邻两项序列仍前进';
  return `相邻 ${pair.before.at}s 与 ${pair.after.at}s 变为${pair.relation === 'ambiguous' ? '半圈差，顺序未定义' : '后退'}`;
}

export function appendAdjustItem(target, bench) {
  const row = node('div', '', 'fields adjust-item');
  const op = node('select');
  op.name = 'op';
  op.append(option('revoke', '撤销'), option('replace', '替换'));
  const station = node('select');
  station.name = 'station';
  station.append(...bench.stations.map(name => option(name)));
  const apex = node('select');
  apex.name = 'apex';
  for (const image of bench.releases) if (![...apex.options].some(item => item.value === image.apex)) {
    apex.append(option(image.apex, image.apex));
  }
  const at = node('input');
  Object.assign(at, {type: 'number', name: 'at', min: '0', max: '2147483647', required: true, value: '140'});
  const image = node('select');
  image.name = 'identity';
  image.append(...imageOptions(bench.images));
  image.disabled = true;
  op.addEventListener('change', () => { image.disabled = op.value !== 'replace'; });
  const fields = [['操作', op, op.name], ['站点', station, station.name], ['权威区', apex, apex.name],
                  ['演练秒', at, at.name], ['替换为', image, image.name]];
  for (const [label, input, name] of fields) {
    const field = node('label', label);
    input.name = name;
    field.append(input);
    row.append(field);
  }
  const remove = node('button', '移除');
  remove.type = 'button';
  remove.addEventListener('click', () => { if (target.children.length > 1) row.remove(); });
  row.append(remove);
  target.append(row);
}

export function readAdjustItems(container) {
  return [...container.children].map(row => {
    const item = {op: row.querySelector('[name=op]').value, station: row.querySelector('[name=station]').value,
                  apex: row.querySelector('[name=apex]').value, at: Number(row.querySelector('[name=at]').value)};
    if (item.op === 'replace') item.identity = row.querySelector('[name=identity]').value;
    return item;
  });
}

export function adjustmentView(report, onConfirm) {
  const box = node('div', '', 'stack');
  const revision = node('p', '', 'muted');
  revision.textContent = `预览代次 ${report.generation}  ·  演练秒 ${report.at}s  ·  `
    + `${report.changes.length} 项调整，${report.retained.length} 条其他已约定发布保留`;
  box.append(revision);

  if (!report.executable) {
    const list = node('div', '', 'issues');
    for (const issue of report.issues) list.append(node('p', issue.message, 'issue'));
    box.append(node('p', '整组不可执行，确认将被拒绝；请改用合法替换或调整相邻项。', 'issue'), list);
  }

  const changeRows = report.changes.map(change => {
    const pair = change.adjacency;
    const detail = node('div', '', 'stack');
    detail.append(node('p', `前驱 ${briefRow('', change.predecessor).replace(/^ · /, '')}`, 'mono'),
      node('p', `后继 ${briefRow('', change.successor).replace(/^ · /, '')}`, 'mono'),
      node('p', adjacency(change), 'muted'));
    if (change.op === 'replace') detail.append(node('p', `替换为序列 ${change.serial}`, 'muted mono'));
    const futures = change.future.filter(item => item.at > report.at && item.at !== change.at);
    if (futures.length) detail.append(node('p', `未来已约定：${futures.map(item => `${item.at}s 序列 ${item.serial}`).join('，')}`, 'muted'));
    const status = node('span', change.status === 'ok' ? '可执行' : '不可执行', 'chip');
    status.dataset.tone = change.status === 'ok' ? 'ok' : 'error';
    return [node('code', change.station), node('code', change.apex), change.op === 'revoke' ? '撤销' : '替换',
            String(change.at), status, detail];
  });
  box.append(table(['站点', '权威区', '操作', '演练秒', '状态', '前驱 / 后继 / 未来约定'], changeRows));

  const stationRows = report.stations.map(station => {
    const pairs = station.after.map((item, index) => `${item.at}s/${item.serial}`).join(' → ');
    return [node('code', station.station), node('code', station.apex), pairs || '（空）'];
  });
  box.append(node('h3', '调整后各站序列'), table(['站点', '权威区', '生效秒 / 序列'], stationRows));

  const button = node('button', `确认整组（代次 ${report.generation}）`, 'primary');
  button.type = 'button';
  button.addEventListener('click', () => onConfirm(button));
  box.append(button);
  return box;
}
