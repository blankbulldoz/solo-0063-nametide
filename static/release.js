import {node, table} from './render.js';

export function option(value, label = value) {
  const item = node('option', label);
  item.value = value;
  return item;
}

export function assignOptions(select, options) {
  const previous = select.value;
  select.replaceChildren(...options);
  if ([...select.options].some(item => item.value === previous)) select.value = previous;
}

export function imageOptions(images) {
  return [...images].sort((a, b) => a.apex.localeCompare(b.apex) || a.serial - b.serial).map(image =>
    option(image.identity, `${image.apex} · 序列 ${image.serial} · ${image.identity.slice(0, 7)}`));
}

export function inventoryView(images, onLoad) {
  return table(['权威区', '序列', '版本指纹', '区映像'], images.map(image => {
    const action = node('button', '载入映像');
    action.type = 'button';
    action.addEventListener('click', () => onLoad(image.identity));
    return [node('code', image.apex), image.serial, node('code', image.identity.slice(0, 12)), action];
  }));
}

export function appendReleaseItem(target, bench) {
  const row = node('div', '', 'fields release-item');
  const station = node('select');
  station.append(...bench.stations.map(name => option(name)));
  const image = node('select');
  image.append(...imageOptions(bench.images));
  const at = node('input');
  Object.assign(at, {type:'number', min:'0', max:'2147483647', required:true, value:'200'});
  for (const [label, input, name] of [['站点',station,'station'],['区版本',image,'identity'],['演练秒',at,'at']]) {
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

export function readReleaseItems(container) {
  return [...container.children].map(row => ({
    station:row.querySelector('[name=station]').value, identity:row.querySelector('[name=identity]').value,
    at:Number(row.querySelector('[name=at]').value),
  }));
}
