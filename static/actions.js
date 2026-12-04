import {api, asJSON, parseRows, pretty} from './api.js';
import {cacheView, convergeView, matrixView, node, pathView} from './render.js';
import {appendReleaseItem, readReleaseItems} from './release.js';

const id = key => document.getElementById(key);
const fields = form => Object.fromEntries(new FormData(form));
const location = data => ({station:data.station, apex:data.apex, at:Number(data.at)});
const query = (name, kind) => ({name, kind});

export function registerActions(state, run, refresh, show, notify, paintTimelines) {
  const benchRoute = tail => `benches/${state.bench.name}/${tail}`;
  function submit(key, action) {
    const form = id(key);
    form.addEventListener('submit', event => {
      event.preventDefault();
      run(() => action(fields(form), event.submitter), event.submitter);
    });
  }

  submit('probe-form', async data => {
    const selected = location(data);
    const report = await api(benchRoute('observe'), {...selected, mode:data.mode, query:query(data.name,data.kind)});
    state.current = selected;
    id('probe-results').replaceChildren(pathView(report.response));
    paintTimelines();
  });
  submit('compare-form', async (data, button) => {
    const payload = {...location(data), candidate:data.candidate,
      queries:parseRows(data.queries,2).map(([name, kind]) => query(name,kind))};
    if (button?.name === 'seal') {
      const receipt = await api(benchRoute('handoffs'), payload);
      id('verify-form').elements.capsule.value = pretty(receipt);
      id('verify-results').replaceChildren(node('p', '交接件已载入，可以独立核验。', 'muted'));
      show('handoff');
      notify(`已封存交接件 ${receipt.digest.slice(0,12)}`);
    } else {
      const result = await api(benchRoute('compare'), payload);
      id('matrix-results').replaceChildren(matrixView(result));
    }
  });
  submit('cache-form', async data => {
    const events = parseRows(data.events,5).map(([at,station,apex,name,kind]) =>
      ({...location({at,station,apex}),query:query(name,kind)}));
    id('cache-results').replaceChildren(cacheView(await api(benchRoute('replay'), {events})));
  });
  submit('converge-form', async data => {
    const probes = parseRows(data.queries,2).map(([name, kind]) => query(name,kind));
    const report = await api(benchRoute('converge'), {
      station:data.station, apex:data.apex,
      window:{start:Number(data.start), end:Number(data.end)},
      slots:parseRows(data.slots,1).map(([at]) => Number(at)),
      warmup:{stations:data.stations.trim().split(/\s+/),
        probes:parseRows(data.warmups,2).map(([name, kind]) => query(name,kind))},
      probes,
    });
    id('converge-results').replaceChildren(convergeView(report, events => {
      id('cache-form').elements.events.value = events.map(event =>
        `${event.at} ${event.station} ${event.apex} ${event.query.name} ${event.query.kind}`).join('\n');
      show('cache');
      notify('见证事件已填入缓存回放，可直接回放复验。');
    }));
  });
  submit('verify-form', async data => {
    const report = await api('verify',asJSON(data.capsule));
    id('verify-results').replaceChildren(node('p', `摘要及重算一致 · ${report.digest.slice(0,12)}`), matrixView(report.result));
  });
  submit('image-form', async data => {
    const result = await api(benchRoute('images'),asJSON(data.image));
    await refresh(state.bench.name);
    notify(`已封存 ${result.apex} 序列 ${result.serial} · ${result.identity.slice(0,12)}`);
  });
  submit('release-form', async () => {
    const result = await api(benchRoute('releases'), {expected:state.bench.generation,releases:readReleaseItems(id('release-items'))});
    await refresh(state.bench.name);
    notify(`整批发布已写入 · 工作区代次 ${result.generation}`);
  });
  submit('import-form', async data => {
    const result = await api('benches',asJSON(data.document));
    await refresh(result.name);
    notify(`已安装演练 ${result.name}`);
  });
  id('load-import').addEventListener('click', () => run(async () => {
    const document = await api('example');
    document.name = 'tideline-copy';
    document.title = '潮线演练副本';
    id('import-form').elements.document.value = pretty(document);
  }));
  id('add-release').addEventListener('click', () => appendReleaseItem(id('release-items'),state.bench));
  id('download').addEventListener('click', () => run(() => {
    const receipt = asJSON(id('verify-form').elements.capsule.value);
    if (!receipt?.digest || !receipt?.capsule) throw new Error('请先载入一个交接件');
    const url = URL.createObjectURL(new Blob([pretty(receipt)], {type:'application/json'}));
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'nametide-handoff.json';
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url),1000);
  }));
}
