import {api, asJSON, parseRows, pretty} from './api.js';
import {cacheView, matrixView, node, pathView} from './render.js';
import {appendReleaseItem, readReleaseItems} from './release.js';
import {adjustmentView, appendAdjustItem, readAdjustItems} from './adjust.js';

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
  submit('verify-form', async data => {
    const report = await api('verify',asJSON(data.capsule));
    id('verify-results').replaceChildren(node('p', `摘要及重算一致 · ${report.digest.slice(0,12)}`), matrixView(report.result));
  });
  submit('release-form', async () => {
    const result = await api(benchRoute('releases'), {expected:state.bench.generation,releases:readReleaseItems(id('release-items'))});
    await refresh(state.bench.name);
    notify(`整批发布已写入 · 工作区代次 ${result.generation}`);
  });
  submit('image-form', async data => {
    const result = await api(benchRoute('images'),asJSON(data.image));
    await refresh(state.bench.name);
    notify(`已封存 ${result.apex} 序列 ${result.serial} · ${result.identity.slice(0,12)}`);
  });
  id('add-adjust').addEventListener('click', () => appendAdjustItem(id('adjust-items'),state.bench));
  id('preview-adjust').addEventListener('click', () => run(async () => {
    const panel = id('adjust-panel');
    const data = {...Object.fromEntries(new FormData(panel)), changes:readAdjustItems(id('adjust-items'))};
    const report = await api(benchRoute('preview'), {
      expected:Number(data.expected), at:Number(data.at), changes:data.changes});
    id('adjust-results').replaceChildren(adjustmentView(report, async () => {
      const result = await api(benchRoute('adjust'), {
        expected:report.generation, at:Number(panel.elements.at.value), changes:data.changes});
      await refresh(state.bench.name);
      notify(`调整整组已落地 · 工作区代次 ${result.generation}`);
    }));
    if (report.executable) notify('预览可执行；确认将按该代次重新核对整组。');
    else notify('预览显示整组不可执行，请先改用合法替换。', 'error');
  }));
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
