/* 天气采集与大模型日报系统 —— 前端逻辑（原生 JS，无构建依赖） */
'use strict';

const state = {
  overview: null,
  series: null,
  activeCity: null,
  activeReport: null,
  collecting: false,
  pollTimer: null,
};

const $ = (sel) => document.querySelector(sel);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
};

/* ---------------------------------------------------------------- 工具 */
async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  let body = null;
  try { body = await res.json(); } catch (e) { body = null; }
  if (!res.ok || (body && body.ok === false)) {
    throw new Error((body && body.message) || `请求失败 (${res.status})`);
  }
  return body;
}

const num = (v, digits = 0) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return digits ? n.toFixed(digits) : String(Math.round(n));
};

const md = (d) => (d ? String(d).slice(5) : '—');

let toastTimer = null;
function toast(message, isError = false) {
  const node = $('#toast');
  node.textContent = message;
  node.className = `toast${isError ? ' err' : ''}`;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 4200);
}

function markdownToHtml(source) {
  const escape = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const inline = (s) => escape(s)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>');

  const out = [];
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };

  for (const raw of String(source || '').split('\n')) {
    const line = raw.replace(/\s+$/, '');
    if (!line.trim()) { closeList(); continue; }
    if (/^#\s+/.test(line)) { closeList(); out.push(`<h1>${inline(line.replace(/^#\s+/, ''))}</h1>`); }
    else if (/^##\s+/.test(line)) { closeList(); out.push(`<h2>${inline(line.replace(/^##\s+/, ''))}</h2>`); }
    else if (/^###\s+/.test(line)) { closeList(); out.push(`<h3>${inline(line.replace(/^###\s+/, ''))}</h3>`); }
    else if (/^>\s?/.test(line)) { closeList(); out.push(`<blockquote>${inline(line.replace(/^>\s?/, ''))}</blockquote>`); }
    else if (/^[-*]\s+/.test(line)) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push(`<li>${inline(line.replace(/^[-*]\s+/, ''))}</li>`);
    } else if (/^---+$/.test(line)) { closeList(); out.push('<hr>'); }
    else { closeList(); out.push(`<p>${inline(line)}</p>`); }
  }
  closeList();
  return out.join('\n');
}

/* ---------------------------------------------------------------- 健康状态 */
async function loadHealth() {
  try {
    const body = await api('/api/health');
    const h = body.data;
    $('#chip-db').textContent = `数据库 · ${h.engine === 'mysql' ? 'MySQL' : 'SQLite'}`;
    $('#chip-db').classList.add('on');
    $('#chip-llm').textContent = h.llm_configured ? `大模型 · ${h.llm_model}` : '大模型 · 模板模式';
    $('#chip-llm').classList.toggle('on', h.llm_configured);
    $('#chip-time').textContent = `服务时间 ${h.server_time.slice(5, 16)}`;
  } catch (err) {
    toast(err.message, true);
  }
}

/* ---------------------------------------------------------------- 概览 */
function renderStats(data) {
  const s = data.stats || {};
  const cards = [
    { label: '覆盖城市', value: s.cities ?? 0, unit: '个', sub: `配置城市 ${(data.cities || []).length} 个` },
    { label: '有效记录', value: s.valid ?? 0, unit: '条', sub: `累计 ${s.total ?? 0} 条，按城市×日期去重` },
    { label: '已隔离', value: s.isolated ?? 0, unit: '条', sub: '缺失/越界/倒挂记录不进入日报' },
    { label: '预报窗口', value: s.days_ahead ?? 0, unit: '天', sub: s.last_fetched_at ? `最近采集 ${String(s.last_fetched_at).slice(5, 16)}` : '尚未采集' },
  ];
  const box = $('#stats');
  box.innerHTML = '';
  for (const c of cards) {
    const card = el('div', 'stat');
    card.append(el('div', 'label', c.label));
    const value = el('div', 'value', null);
    value.textContent = String(c.value);
    if (c.unit) value.append(el('small', null, c.unit));
    card.append(value);
    card.append(el('div', 'sub', c.sub));
    box.append(card);
  }
}

function sparkline(days) {
  const width = 104, height = 34, pad = 3;
  const highs = days.map((d) => d.temp_high).filter((v) => v !== null && v !== undefined);
  const lows = days.map((d) => d.temp_low).filter((v) => v !== null && v !== undefined);
  const all = [...highs, ...lows];
  if (all.length < 2) return null;
  const min = Math.min(...all), max = Math.max(...all);
  const span = max - min || 1;
  const x = (i) => pad + (i * (width - pad * 2)) / Math.max(days.length - 1, 1);
  const y = (v) => height - pad - ((v - min) / span) * (height - pad * 2);

  const build = (key) => days
    .map((d, i) => (d[key] === null || d[key] === undefined ? null : `${x(i).toFixed(1)},${y(d[key]).toFixed(1)}`))
    .filter(Boolean)
    .join(' ');

  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'spark');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  for (const [key, color] of [['temp_high', '#e5484d'], ['temp_low', '#2f80ed']]) {
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
    line.setAttribute('points', build(key));
    line.setAttribute('fill', 'none');
    line.setAttribute('stroke', color);
    line.setAttribute('stroke-width', '1.8');
    line.setAttribute('stroke-linecap', 'round');
    line.setAttribute('stroke-linejoin', 'round');
    line.setAttribute('opacity', key === 'temp_high' ? '1' : '.75');
    svg.append(line);
  }
  return svg;
}

function renderCities() {
  const box = $('#city-grid');
  box.innerHTML = '';
  const seriesCities = (state.series && state.series.cities) || [];
  const today = (state.overview && state.overview.today) || '';

  if (!seriesCities.length) {
    box.append(el('div', 'empty-cell', '暂无数据，请点击「立即采集」'));
    return;
  }

  for (const city of seriesCities) {
    const days = city.days || [];
    const todayRow = days.find((d) => d.obs_date === today) || days[0] || {};
    const nextRow = days.find((d) => d.obs_date > (todayRow.obs_date || '')) || null;
    const isolated = todayRow.status === 'isolated';

    const card = el('div', `city-card${isolated ? ' isolated' : ''}`);
    card.dataset.city = city.city_code;
    card.title = `查看 ${city.city} 七天详情`;
    card.addEventListener('click', () => {
      selectCity(city.city_code, false);                       // 顺手切到该城市的趋势
      pickCity({ code: city.city_code, name: city.city });      // 并打开详情面板
    });

    const top = el('div', 'city-top');
    const nameWrap = el('div', null);
    nameWrap.append(el('span', 'city-name', city.city));
    if (todayRow.city_code) {
      const conf = (state.overview.cities || []).find((c) => c.code === todayRow.city_code);
      if (conf && conf.province && conf.province !== conf.name) {
        nameWrap.append(el('span', 'city-province', conf.province));
      }
    }
    top.append(nameWrap);
    top.append(el('span', 'city-weather', todayRow.weather_day || '—'));
    card.append(top);

    const temp = el('div', 'city-temp');
    const big = el('div', 'big', num(todayRow.temp_high));
    big.append(el('sup', null, '℃'));
    temp.append(big);
    temp.append(el('div', 'range', `最低 ${num(todayRow.temp_low)}℃ · 湿度 ${todayRow.humidity != null ? num(todayRow.humidity) + '%' : '—'}`));
    card.append(temp);

    const meta = el('div', 'city-meta');
    meta.append(el('span', null, `${todayRow.wind_dir || '风向—'} ${todayRow.wind_level || ''}`.trim()));
    meta.append(el('span', null, `AQI ${num(todayRow.aqi)}`));
    if (todayRow.temp_now != null) meta.append(el('span', null, `实况 ${num(todayRow.temp_now, 1)}℃`));
    card.append(meta);

    const foot = el('div', 'city-foot');
    const left = el('div', null);
    if (nextRow && nextRow.temp_high != null && todayRow.temp_high != null) {
      const diff = Math.round(nextRow.temp_high - todayRow.temp_high);
      const cls = diff > 0 ? 'up' : diff < 0 ? 'down' : 'flat';
      const text = diff === 0 ? '明日 持平' : `明日 ${diff > 0 ? '↑' : '↓'}${Math.abs(diff)}℃`;
      left.append(el('span', `delta ${cls}`, text));
    }
    if (todayRow.status === 'isolated') {
      left.append(el('span', 'badge isolated', '已隔离'));
    } else if (todayRow.issue) {
      left.append(el('span', 'badge warn', '告警'));
    } else {
      left.append(el('span', 'badge valid', '有效'));
    }
    foot.append(left);
    const spark = sparkline(days);
    if (spark) foot.append(spark);
    card.append(foot);

    if (todayRow.issue) card.append(el('div', 'card-issue', `⚠ ${todayRow.issue}`));
    box.append(card);
  }
}

/* ---------------------------------------------------------------- 图表 */
function renderTabs() {
  const box = $('#city-tabs');
  box.innerHTML = '';
  const cities = (state.series && state.series.cities) || [];
  if (!cities.length) return;
  if (!state.activeCity) state.activeCity = cities[0].city_code;
  for (const city of cities) {
    const btn = el('button', `city-tab${city.city_code === state.activeCity ? ' active' : ''}`, city.city);
    btn.addEventListener('click', () => selectCity(city.city_code, false));
    box.append(btn);
  }
}

function selectCity(code, scroll) {
  state.activeCity = code;
  renderTabs();
  renderChart();
  if (scroll) {
    const panel = $('#chart-wrap');
    if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
}

function renderChart() {
  const svg = $('#trend-chart');
  const cities = (state.series && state.series.cities) || [];
  const city = cities.find((c) => c.city_code === state.activeCity) || cities[0];
  svg.innerHTML = '';
  if (!city) {
    $('#chart-note').textContent = '暂无趋势数据';
    return;
  }

  const days = city.days.filter((d) => d.status === 'valid');
  if (days.length < 2) {
    $('#chart-note').textContent = '有效数据不足，无法绘制趋势';
    return;
  }

  const width = Math.max($('#chart-wrap').clientWidth || 860, 420);
  const height = 300;
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);

  const pad = { l: 42, r: 20, t: 26, b: 36 };
  const highs = days.map((d) => d.temp_high);
  const lows = days.map((d) => d.temp_low);
  const all = [...highs, ...lows].filter((v) => v != null);
  const rawMin = Math.min(...all), rawMax = Math.max(...all);

  // 选刻度步长：优先让刻度落在 1/2/2.5/5/10 这类整数上，且不超过 6 条网格线
  let step = 10;
  for (const candidate of [1, 2, 2.5, 5, 10, 20]) {
    const lo = Math.floor(rawMin / candidate) * candidate;
    const hi = Math.ceil(rawMax / candidate) * candidate;
    if ((hi - lo) / candidate <= 6) { step = candidate; break; }
  }
  const min = Math.floor(rawMin / step) * step;
  const max = Math.ceil(rawMax / step) * step;

  const x = (i) => pad.l + (i * (width - pad.l - pad.r)) / (days.length - 1);
  // 上下各留 10px 内边距，避免数据点与数值标签贴边
  const plotTop = pad.t + 10;
  const plotBottom = height - pad.b - 10;
  const y = (v) => plotTop + ((max - v) / ((max - min) || 1)) * (plotBottom - plotTop);

  const ns = 'http://www.w3.org/2000/svg';
  const make = (tag, attrs = {}) => {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };

  // 网格与 y 轴刻度
  const tickCount = Math.round((max - min) / step);
  for (let i = 0; i <= tickCount; i += 1) {
    const value = min + step * i;
    const gy = y(value);
    svg.append(make('line', {
      x1: pad.l, x2: width - pad.r, y1: gy, y2: gy,
      stroke: i === 0 ? '#e2e9f3' : '#eef2f8', 'stroke-width': 1,
    }));
    const label = make('text', {
      x: pad.l - 10, y: gy + 4, 'text-anchor': 'end',
      fill: '#93a1b5', 'font-size': '11',
    });
    label.textContent = `${Number(value.toFixed(1))}°`;
    svg.append(label);
  }

  // x 轴日期
  days.forEach((d, i) => {
    const label = make('text', {
      x: x(i), y: height - 14, 'text-anchor': 'middle',
      fill: '#93a1b5', 'font-size': '11',
    });
    label.textContent = md(d.obs_date);
    svg.append(label);
  });

  // 最高温与最低温之间的带状填充，直观表达昼夜温差
  const bandId = 'grad-band';
  const defs = make('defs');
  const gradient = make('linearGradient', { id: bandId, x1: 0, y1: 0, x2: 0, y2: 1 });
  gradient.append(make('stop', { offset: '0%', 'stop-color': '#e5484d', 'stop-opacity': '.16' }));
  gradient.append(make('stop', { offset: '100%', 'stop-color': '#2f80ed', 'stop-opacity': '.12' }));
  defs.append(gradient);
  svg.append(defs);

  const upper = days.map((d, i) => `${x(i)},${y(d.temp_high)}`).join(' ');
  const lower = days.map((d, i) => `${x(i)},${y(d.temp_low)}`).reverse().join(' ');
  svg.append(make('polygon', {
    points: `${upper} ${lower}`,
    fill: `url(#${bandId})`,
  }));

  const drawLine = (key, color) => {
    const points = days.map((d, i) => `${x(i)},${y(d[key])}`).join(' ');
    svg.append(make('polyline', {
      points, fill: 'none', stroke: color, 'stroke-width': 2.4,
      'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    }));
    days.forEach((d, i) => {
      svg.append(make('circle', {
        cx: x(i), cy: y(d[key]), r: 4, fill: '#fff', stroke: color, 'stroke-width': 2.2,
      }));
    });
  };
  drawLine('temp_high', '#e5484d');
  drawLine('temp_low', '#2f80ed');

  // 数值标签：首尾点靠内对齐，避免压到 Y 轴刻度
  days.forEach((d, i) => {
    const isFirst = i === 0;
    const isLast = i === days.length - 1;
    const t = make('text', {
      x: x(i) + (isFirst ? 6 : isLast ? -6 : 0),
      y: y(d.temp_high) - 12,
      'text-anchor': isFirst ? 'start' : isLast ? 'end' : 'middle',
      fill: '#c8393e', 'font-size': '11.5', 'font-weight': '600',
    });
    t.textContent = `${num(d.temp_high)}°`;
    svg.append(t);
  });

  // 悬浮提示
  const tip = $('#chart-tip');
  const move = (event) => {
    const rect = svg.getBoundingClientRect();
    const scale = width / rect.width;
    const px = (event.clientX - rect.left) * scale;
    let nearest = 0, best = Infinity;
    days.forEach((d, i) => {
      const dist = Math.abs(x(i) - px);
      if (dist < best) { best = dist; nearest = i; }
    });
    const d = days[nearest];
    tip.hidden = false;
    tip.style.left = `${x(nearest) / scale}px`;
    tip.style.top = `${y(d.temp_high) / scale}px`;
    tip.innerHTML = `${md(d.obs_date)} ${escapeHtml(d.weather_day || '')}<br>
      最高 <b>${num(d.temp_high)}℃</b> · 最低 <b>${num(d.temp_low)}℃</b><br>
      ${escapeHtml(d.wind_dir || '—')} ${escapeHtml(d.wind_level || '')}`;
  };
  svg.onmousemove = move;
  svg.onmouseleave = () => { tip.hidden = true; };

  const avgHigh = highs.reduce((a, b) => a + b, 0) / highs.length;
  const first = days[0], last = days[days.length - 1];
  const trendWord = last.temp_high > first.temp_high ? '整体升温' : last.temp_high < first.temp_high ? '整体降温' : '温度平稳';
  $('#chart-note').textContent =
    `${city.city} · 周均最高 ${avgHigh.toFixed(1)}℃ · ${md(first.obs_date)}→${md(last.obs_date)} ${trendWord}`
    + `${last.temp_high - first.temp_high >= 0 ? ' +' : ' '}${Math.round(last.temp_high - first.temp_high)}℃`;
}

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/* ---------------------------------------------------------------- 明细表 */
function renderFilters() {
  const select = $('#filter-city');
  const current = select.value;
  select.innerHTML = '<option value="">全部城市</option>';
  for (const city of (state.overview && state.overview.cities) || []) {
    const opt = document.createElement('option');
    opt.value = city.code;
    opt.textContent = city.name;
    select.append(opt);
  }
  select.value = current;
}

async function loadTable() {
  const city = $('#filter-city').value;
  const status = $('#filter-status').value;
  const params = new URLSearchParams({ limit: '800' });
  if (city) params.set('city', city);
  if (status) params.set('status', status);
  const body = await api(`/api/weather?${params.toString()}`);
  const rows = (body.data || []).slice().reverse();  // 最近的日期在前
  const tbody = $('#records-body');
  tbody.innerHTML = '';
  const today = (state.overview && state.overview.today) || '';

  if (!rows.length) {
    const tr = el('tr');
    const td = el('td', 'empty-cell', '没有匹配的记录');
    td.colSpan = 9;
    tr.append(td);
    tbody.append(tr);
    $('#table-hint').textContent = '0 条记录';
    return;
  }

  for (const row of rows) {
    const tr = el('tr', row.status === 'isolated' ? 'row-isolated' : '');
    const dateCell = el('td', null, md(row.obs_date));
    if (row.obs_date === today) dateCell.append(el('span', 'today-tag', '今天'));
    tr.append(dateCell);
    tr.append(el('td', null, row.city));
    tr.append(el('td', null, row.weather_day || '—'));

    const high = el('td', 'num');
    high.append(el('span', 'hi', `${num(row.temp_high)}°`));
    tr.append(high);
    const low = el('td', 'num');
    low.append(el('span', 'lo', `${num(row.temp_low)}°`));
    tr.append(low);

    tr.append(el('td', null, `${row.wind_dir || '—'} ${row.wind_level || ''}`.trim()));
    tr.append(el('td', 'num', row.humidity != null ? `${num(row.humidity)}%` : '—'));
    tr.append(el('td', 'num', num(row.aqi)));

    const statusCell = el('td');
    if (row.status === 'isolated') {
      statusCell.append(el('span', 'badge isolated', '已隔离'));
      if (row.issue) statusCell.title = row.issue;
    } else if (row.issue) {
      statusCell.append(el('span', 'badge warn', '告警'));
      statusCell.title = row.issue;
    } else {
      statusCell.append(el('span', 'badge valid', '有效'));
    }
    tr.append(statusCell);
    tbody.append(tr);
  }
  $('#table-hint').textContent = `${rows.length} 条记录 · 按日期倒序`;
}

/* ---------------------------------------------------------------- 采集日志 */
async function loadRuns() {
  const body = await api('/api/runs?limit=8');
  const rows = body.data || [];
  const list = $('#runs');
  list.innerHTML = '';
  if (!rows.length) {
    list.append(el('li', 'run', '暂无采集记录'));
    return;
  }
  const labels = { success: '成功', partial: '部分成功', failed: '失败', running: '进行中' };
  for (const run of rows) {
    const li = el('li', 'run');
    const top = el('div', 'run-top');
    top.append(el('span', 'run-time', String(run.started_at || '').slice(5, 16)));
    top.append(el('span', `status-pill ${run.status}`, labels[run.status] || run.status));
    li.append(top);
    const detail = run.status === 'running'
      ? '任务执行中…'
      : `城市 ${run.cities_ok}/${run.cities_total} · 新增 ${run.inserted} · 更新 ${run.updated} · 隔离 ${run.isolated}`;
    li.append(el('div', 'run-msg', detail));
    // 成功任务的汇总信息与上面重复，只有失败/部分成功时才补充错误详情
    if (run.message && run.status !== 'running' && run.status !== 'success') {
      li.append(el('div', 'run-msg', run.message));
    }
    list.append(li);
  }
}

async function loadSysinfo() {
  const box = $('#sysinfo');
  try {
    const body = await api('/api/health');
    const h = body.data;
    box.innerHTML = '';
    const dl = document.createElement('dl');
    const pairs = [
      ['数据库', h.engine === 'mysql' ? 'MySQL' : 'SQLite（文件库）'],
      ['日报生成', h.llm_configured ? h.llm_model : '规则模板（未配置 API Key）'],
      ['定时采集', h.scheduler.enabled ? `每天 ${h.scheduler.collect_at}` : '已关闭'],
      ['定时日报', h.scheduler.enabled ? `每天 ${h.scheduler.report_at}` : '已关闭'],
      ['服务时间', h.server_time],
    ];
    for (const [k, v] of pairs) {
      dl.append(el('dt', null, k));
      dl.append(el('dd', null, v));
    }
    box.append(dl);
  } catch (err) {
    box.textContent = '状态获取失败';
  }
}

/* ---------------------------------------------------------------- 日报 */
async function loadReports(preferDate) {
  const body = await api('/api/reports?limit=20');
  const rows = body.data || [];
  const list = $('#report-list');
  list.innerHTML = '';
  if (!rows.length) {
    list.append(el('div', 'empty-cell', '暂无日报'));
    $('#report-body').innerHTML = '<p class="empty">暂无日报，点击右上角「生成日报」。</p>';
    $('#report-generator').textContent = '';
    return;
  }
  const target = preferDate
    ? rows.find((r) => r.report_date === preferDate) || rows[0]
    : rows.find((r) => r.report_date === state.activeReport) || rows[0];

  for (const row of rows) {
    const item = el('button', `report-item${row.report_date === target.report_date ? ' active' : ''}`);
    item.append(el('div', 'd', row.report_date));
    item.append(el('div', 'm', row.generator || ''));
    item.addEventListener('click', () => loadReportDetail(row.report_date));
    list.append(item);
  }
  loadReportDetail(target.report_date);
}

async function loadReportDetail(reportDate) {
  const body = await api(`/api/reports/${reportDate}`);
  const row = body.data;
  state.activeReport = reportDate;
  $('#report-body').innerHTML = markdownToHtml(row.markdown);
  $('#report-generator').textContent = `${row.generator} · ${String(row.created_at || '').slice(5, 16)}`;
  document.querySelectorAll('.report-item').forEach((node) => {
    node.classList.toggle('active', node.querySelector('.d').textContent === reportDate);
  });
}

async function generateReport() {
  const btn = $('#btn-report');
  btn.disabled = true;
  btn.textContent = '生成中…';
  try {
    const body = await api('/api/reports', {
      method: 'POST',
      body: JSON.stringify({ force: true }),
    });
    const data = body.data;
    $('#report-body').innerHTML = markdownToHtml(data.markdown);
    $('#report-generator').textContent = `${data.generator} · 刚刚`;
    toast(`日报已生成（${data.generator}）`);
    await loadReports(data.date);
    if (data.llm_error) toast('大模型调用失败，已用模板兜底', true);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '生成日报';
  }
}

/* ---------------------------------------------------------------- 采集 */
function setProgress(stateData) {
  const wrap = $('#progress-wrap');
  if (!stateData) { wrap.hidden = true; return; }
  wrap.hidden = false;
  const total = stateData.total || 1;
  const pct = Math.min(100, Math.round(((stateData.progress || 0) / total) * 100));
  $('#progress-fill').style.width = `${pct}%`;
  $('#progress-text').textContent = `${stateData.message || '采集中'}（${stateData.progress || 0}/${total}）`;
}

async function pollCollect() {
  try {
    const body = await api('/api/collect/status');
    const s = body.data;
    setProgress(s);
    if (!s.running) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      state.collecting = false;
      $('#btn-collect').disabled = false;
      $('#btn-collect').textContent = '立即采集';
      await refreshAll();
      if (s.last_result) {
        toast(s.last_result.message || '采集完成', !s.last_result.ok);
        if (s.last_result.failures && s.last_result.failures.length) {
          toast(`失败城市：${s.last_result.failures.map((f) => f.city).join('、')}，已保留断点可续跑`, true);
        }
      }
    }
    const cp = s.checkpoint;
    const box = $('#checkpoint');
    if (cp && Object.keys(cp.done || {}).length && s.running) {
      box.hidden = false;
      box.textContent = `断点：已完成 ${Object.keys(cp.done).length} 城，失败待重试 ${Object.keys(cp.failed || {}).length} 城`;
    } else {
      box.hidden = true;
    }
  } catch (err) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function startCollect() {
  if (state.collecting) return;
  const btn = $('#btn-collect');
  btn.disabled = true;
  btn.textContent = '采集中…';
  try {
    await api('/api/collect', { method: 'POST', body: JSON.stringify({ resume: true }) });
    state.collecting = true;
    setProgress({ progress: 0, total: (state.overview?.cities || []).length || 8, message: '已提交，等待抓取' });
    state.pollTimer = setInterval(pollCollect, 1200);
    pollCollect();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = '立即采集';
    toast(err.message, true);
  }
}

/* ---------------------------------------------------------------- 汇总刷新 */
async function refreshAll() {
  const [overview, series] = await Promise.all([
    api('/api/overview'),
    api('/api/series?days=7'),
  ]);
  state.overview = overview.data;
  state.series = series.data;
  renderStats(state.overview);
  renderFilters();
  renderCities();
  renderTabs();
  renderChart();
  await Promise.all([loadTable(), loadRuns(), loadSysinfo()]);
  const shownCities = (state.series?.cities || []).length || state.overview.cities.length;
  $('#overview-hint').textContent =
    `${shownCities} 个城市 · 数据窗口 ${state.overview.dates[0] || '—'} 至 `
    + `${state.overview.dates[state.overview.dates.length - 1] || '—'}`;
}

/* ---------------------------------------------------------------- 启动 */
async function boot() {
  $('#btn-collect').addEventListener('click', startCollect);
  $('#btn-report').addEventListener('click', generateReport);
  $('#filter-city').addEventListener('change', loadTable);
  $('#filter-status').addEventListener('change', loadTable);
  window.addEventListener('resize', () => {
    clearTimeout(window.__resizeTimer);
    window.__resizeTimer = setTimeout(renderChart, 180);
  });

  initSearch();
  initChat();

  await loadHealth();
  try {
    await refreshAll();
    await loadReports();
  } catch (err) {
    toast(err.message, true);
  }

  // 对话默认带上当前趋势图选中的城市
  if (!chatState.city) {
    const first = (state.overview?.cities || [])[0];
    if (first) syncChatCity({ code: first.code, name: first.name });
  }

  // 支持 ?city=101310201&name=三亚 直达某个城市（链接可分享）
  const params = new URLSearchParams(location.search);
  const deepCode = params.get('city');
  if (deepCode) {
    pickCity({
      code: deepCode,
      name: params.get('name') || deepCode,
      province: params.get('province') || '',
    }, { scroll: false });
  }

  await loadChatHistory();
  await loadChatStatus();

  // ?q=杭州 预填搜索词并直接展开联想结果
  const presetQ = params.get('q');
  if (presetQ) {
    $('#city-search').value = presetQ;
    $('#search-clear').hidden = false;
    runSearch(presetQ);
  }

  // ?ask=明天要带伞吗 可以直接把问题发出去（便于演示与分享）
  const ask = params.get('ask');
  if (ask) {
    setTimeout(() => {
      $('#chat-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
      sendChat(ask);
    }, 400);
  }

  // 若后端正在采集（如页面刷新），自动接管进度
  try {
    const body = await api('/api/collect/status');
    if (body.data.running) {
      state.collecting = true;
      $('#btn-collect').disabled = true;
      $('#btn-collect').textContent = '采集中…';
      setProgress(body.data);
      state.pollTimer = setInterval(pollCollect, 1200);
    }
  } catch (e) { /* ignore */ }
}

/* ================================================================
   城市搜索：联想下拉 + 任意城市按需采集
   ================================================================ */
const searchState = { timer: null, items: [], index: -1, keyword: '' };
const detailState = { city: null, busy: false };

function initSearch() {
  const input = $('#city-search');
  const results = $('#search-results');
  const clearBtn = $('#search-clear');

  input.addEventListener('input', () => {
    const kw = input.value.trim();
    clearBtn.hidden = !kw;
    clearTimeout(searchState.timer);
    if (!kw) { hideSearchResults(); return; }
    searchState.timer = setTimeout(() => runSearch(kw), 220);
  });

  input.addEventListener('focus', () => {
    if (searchState.items.length && input.value.trim()) showSearchResults();
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { hideSearchResults(); input.blur(); return; }
    if (!searchState.items.length) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      searchState.index = (searchState.index + 1) % searchState.items.length;
      highlightResult();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      searchState.index = (searchState.index - 1 + searchState.items.length) % searchState.items.length;
      highlightResult();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const item = searchState.items[searchState.index >= 0 ? searchState.index : 0];
      if (item) pickCity(item);
    }
  });

  clearBtn.addEventListener('click', () => {
    input.value = '';
    clearBtn.hidden = true;
    hideSearchResults();
    input.focus();
  });

  document.addEventListener('click', (event) => {
    if (!$('#search').contains(event.target)) hideSearchResults();
  });

  $('#detail-close').addEventListener('click', () => {
    $('#city-detail').hidden = true;
    detailState.city = null;
  });
  $('#detail-refresh').addEventListener('click', () => {
    if (detailState.city) loadCityDetail(detailState.city.code, detailState.city.name, true);
  });
  $('#detail-ask').addEventListener('click', () => {
    if (detailState.city) {
      syncChatCity(detailState.city);
      $('#chat-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
      $('#chat-text').focus();
    }
  });
}

async function runSearch(keyword) {
  const results = $('#search-results');
  searchState.keyword = keyword;
  searchState.index = -1;
  results.hidden = false;
  results.innerHTML = '<li class="sr-loading">搜索中…</li>';
  try {
    const body = await api(`/api/cities/search?q=${encodeURIComponent(keyword)}&limit=8`);
    if (searchState.keyword !== keyword) return;   // 过期响应直接丢弃
    searchState.items = body.data || [];
    renderSearchResults();
  } catch (err) {
    results.innerHTML = `<li class="sr-empty">搜索失败：${escapeHtml(err.message)}</li>`;
  }
}

function renderSearchResults() {
  const results = $('#search-results');
  results.innerHTML = '';
  if (!searchState.items.length) {
    results.innerHTML = '<li class="sr-empty">没找到这个城市，换个名字试试</li>';
    return;
  }
  searchState.items.forEach((item, i) => {
    const li = el('li');
    li.dataset.index = String(i);
    const left = el('span');
    left.append(el('span', 'sr-name', item.name));
    if (item.province) left.append(el('span', 'sr-prov', item.province));
    li.append(left);
    if (item.has_data) li.append(el('span', 'sr-badge', '已有数据'));
    li.addEventListener('click', () => pickCity(item));
    results.append(li);
  });
  results.hidden = false;
}

function highlightResult() {
  const nodes = $('#search-results').querySelectorAll('li');
  nodes.forEach((node, i) => node.classList.toggle('active', i === searchState.index));
}

function hideSearchResults() {
  $('#search-results').hidden = true;
  searchState.index = -1;
}

function pickCity(item, options = {}) {
  hideSearchResults();
  $('#city-search').value = item.name;
  $('#search-clear').hidden = false;
  detailState.city = { code: item.code, name: item.name, province: item.province };
  $('#city-detail').hidden = false;
  if (options.scroll !== false) {
    $('#city-detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  loadCityDetail(item.code, item.name, false);
  syncChatCity({ code: item.code, name: item.name });
}

async function loadCityDetail(code, name, force) {
  const panel = $('#city-detail');
  const daysBox = $('#detail-days');
  const status = $('#detail-status');
  panel.hidden = false;
  $('#detail-title').textContent = name || code;
  $('#detail-hint').textContent = '加载中…';
  status.hidden = true;
  if (!daysBox.children.length) {
    daysBox.innerHTML = '<div class="day-card"><div class="dc-date">加载中…</div></div>';
  }

  try {
    const body = await api(`/api/city/${encodeURIComponent(code)}`);
    const data = body.data;
    if (!data.has_data && !force) {
      // 库里没有 → 自动采集（用户搜索后第一次访问就是这个路径）
      $('#detail-hint').textContent = '首次查询，正在采集该城市天气…';
      await collectCity(code, name);
      return;
    }
    renderCityDetail(data);
    if (force && !data.has_data) toast('该城市暂无数据', true);
  } catch (err) {
    $('#detail-hint').textContent = '加载失败';
    status.hidden = false;
    status.className = 'detail-status';
    status.textContent = err.message;
  }
}

async function collectCity(code, name) {
  const status = $('#detail-status');
  status.hidden = false;
  status.className = 'detail-status busy';
  status.textContent = `正在采集「${name}」的七天预报与实时观测，大约 3-8 秒…`;
  try {
    const body = await api(`/api/city/${encodeURIComponent(code)}/collect`, {
      method: 'POST',
      body: JSON.stringify({ name }),
    });
    status.textContent = body.data.message || '采集完成';
    status.className = 'detail-status';
    const refreshed = await api(`/api/city/${encodeURIComponent(code)}`);
    renderCityDetail(refreshed.data);
    toast(`${name} 天气已更新`);
    refreshAll();
  } catch (err) {
    status.className = 'detail-status';
    status.textContent = `采集失败：${err.message}`;
    toast(err.message, true);
  }
}

function renderCityDetail(data) {
  const days = data.days || [];
  $('#detail-title').textContent = data.city || data.city_code;
  const when = data.fetched_at ? data.fetched_at.slice(5, 16) : '—';
  $('#detail-hint').textContent = days.length
    ? `${days.length} 天预报 · 采集于 ${when}${data.stale ? ' · 数据可能已过时' : ''}`
    : '暂无数据';

  const box = $('#detail-days');
  box.innerHTML = '';
  if (!days.length) {
    box.innerHTML = '<div class="day-card"><div class="dc-date">暂无数据</div></div>';
    return;
  }
  days.forEach((d) => {
    const card = el('div', `day-card${d.obs_date === data.today ? ' today' : ''}`);
    const head = el('div', 'dc-date');
    head.append(el('span', null, d.obs_date === data.today ? '今天' : md(d.obs_date)));
    head.append(el('span', null, weekdayOf(d.obs_date)));
    card.append(head);

    const wea = [d.weather_day, d.weather_night].filter(Boolean).join(' / ') || '—';
    card.append(el('div', 'dc-wea', wea));

    const temp = el('div', 'dc-temp');
    temp.append(el('span', 'hi', `${num(d.temp_high)}°`));
    temp.append(document.createTextNode(' / '));
    temp.append(el('span', 'lo', `${num(d.temp_low)}°`));
    card.append(temp);

    const extra = [];
    if (d.wind_dir || d.wind_level) {
      extra.push(`风 ${[d.wind_dir, d.wind_level].filter(Boolean).join(' ')}`);
    }
    const metrics = [];
    if (d.humidity != null) metrics.push(`湿度 ${num(d.humidity)}%`);
    if (d.aqi != null) metrics.push(`AQI ${num(d.aqi)}`);
    if (extra.length) card.append(el('div', 'dc-extra', extra.join(' · ')));
    if (metrics.length) card.append(el('div', 'dc-extra', metrics.join(' · ')));

    if (d.status === 'isolated') {
      const warn = el('div', 'dc-extra', `⚠ ${d.issue || '数据异常'}`);
      warn.style.color = 'var(--warn)';
      card.append(warn);
    }
    box.append(card);
  });
}

function weekdayOf(dateStr) {
  const names = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const d = new Date(`${dateStr}T00:00:00`);
  return Number.isNaN(d.getTime()) ? '' : names[d.getDay()];
}

/* ================================================================
   AI 出行助手：流式对话
   ================================================================ */
const chatState = { session: null, city: null, busy: false, controller: null, pinned: false };

const SUGGESTIONS = [
  '今天适合出门吗？',
  '明天要带伞吗？',
  '穿什么衣服合适？',
  '这周哪天最适合出游？',
  '空气质量怎么样？',
  '风大不大？',
];

function newSessionId() {
  return `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function initChat() {
  // 一次访问 = 一个会话：id 只存在内存里，不落 localStorage。
  // 关掉页面（或刷新）就换新 id，上下文不会跨访问累积，token 消耗自然降下来。
  // ?session=xxx 仅用于演示/分享时固定会话，此时退出不清空。
  const fromUrl = new URLSearchParams(location.search).get('session');
  chatState.pinned = Boolean(fromUrl);
  chatState.session = fromUrl || newSessionId();
  // 清掉旧版本存在本地的会话 id，否则历史还会被老会话一直带出来
  try { localStorage.removeItem('weather-chat-session'); } catch (e) { /* ignore */ }

  renderSuggestions();

  const form = $('#chat-form');
  const input = $('#chat-text');
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    sendChat(input.value);
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendChat(input.value);
    }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 132)}px`;
  });

  $('#chat-clear').addEventListener('click', clearChat);
  $('#chat-panel').addEventListener('click', (event) => {
    const chip = event.target.closest('.suggest-chip');
    if (chip) sendChat(chip.dataset.q || chip.textContent);
  });

  renderChatContext();

  // 离开页面（关闭标签、跳转走、刷新）时顺手清掉服务端这份上下文
  window.addEventListener('pagehide', closeChatSession);
  window.addEventListener('pageshow', (event) => {
    // 从往返缓存（bfcache）按返回键回来：上次离开已清空上下文，重新开一个会话
    if (!event.persisted) return;
    chatState.session = newSessionId();
    chatState.busy = false;
    $('#chat-log').innerHTML = '';
    appendMsg('assistant', greetingText(), null, false);
  });
}

function closeChatSession() {
  // ?session=xxx 固定的演示会话不清，避免分享链接失效
  if (chatState.pinned) return;
  const payload = JSON.stringify({ session: chatState.session });
  try {
    // sendBeacon 能在页面卸载后把请求发出去；fetch 这时候多半会被浏览器掐掉
    if (navigator.sendBeacon) {
      const blob = new Blob([payload], { type: 'application/json' });
      if (navigator.sendBeacon('/api/chat/session/close', blob)) return;
    }
  } catch (e) { /* 退回到下面的 fetch */ }
  try {
    fetch('/api/chat/session/close', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: payload,
      keepalive: true,
    });
  } catch (e) { /* 清不掉也没关系，服务端会按 TTL 回收 */ }
}

function renderSuggestions() {
  const box = $('#chat-suggest');
  box.innerHTML = '';
  SUGGESTIONS.forEach((text) => {
    const chip = el('button', 'suggest-chip', text);
    chip.type = 'button';
    chip.dataset.q = text;
    box.append(chip);
  });
}

function syncChatCity(city) {
  chatState.city = city;
  renderChatContext();
}

function renderChatContext() {
  const box = $('#chat-context');
  box.innerHTML = '';
  const city = chatState.city;
  if (city) {
    const chip = el('span', 'ctx-city', `📍 ${city.name}`);
    box.append(chip);
    box.append(el('span', null, '回答基于该城市未来七天数据；关闭或刷新页面后对话上下文自动清空'));
  } else {
    box.append(el('span', null, '未选择城市，回答会基于默认城市；关闭页面后上下文同样会清空'));
  }
}

async function loadChatStatus() {
  try {
    const body = await api('/api/chat/status');
    const d = body.data;
    $('#chat-mode').textContent = d.llm_available ? `大模型 · ${d.model}` : '本地规则引擎';
    $('#chat-mode').classList.toggle('on', d.llm_available);
    const turns = d.context_turns ? `；只带最近 ${d.context_turns} 轮历史` : '';
    $('#chat-hint').textContent = (d.llm_available
      ? '已接入大模型：把七天预报、实况、趋势整理成上下文再回答'
      : '未配置 LLM_API_KEY，暂用本地规则引擎回答（结论同样基于真实数据）')
      + `${turns}，关闭页面即清空`;
  } catch (e) { /* ignore */ }
}

async function loadChatHistory() {
  try {
    const body = await api(`/api/chat/history?session=${encodeURIComponent(chatState.session)}`);
    const log = $('#chat-log');
    log.innerHTML = '';
    const items = body.data || [];
    if (!items.length) {
      appendMsg('assistant', greetingText(), null);
      return;
    }
    items.forEach((m) => appendMsg(m.role, m.content, m.generator, false));
    scrollChatToEnd();
  } catch (e) { /* ignore */ }
}

function greetingText() {
  const city = chatState.city ? chatState.city.name : '任意城市';
  return `你好，我是出行助手。问我 ${city} 未来几天的天气对出行的影响就行——`
    + `比如要不要带伞、穿什么衣服、哪天最适合出去玩。`;
}

function appendMsg(role, text, generator, animate) {
  const log = $('#chat-log');
  const wrap = el('div', `msg ${role}`);
  wrap.append(el('div', 'avatar', role === 'user' ? '我' : 'AI'));
  const bubble = el('div', 'bubble');
  bubble.innerHTML = markdownToHtml(text || '');
  wrap.append(bubble);
  log.append(wrap);
  if (generator) {
    const meta = el('div', 'meta', `来自 ${generator}`);
    meta.style.fontSize = '11px';
    meta.style.color = 'var(--muted)';
    meta.style.marginTop = '6px';
    wrap.querySelector('.bubble').append(meta);
  }
  if (animate !== false) scrollChatToEnd();
  return { wrap, bubble };
}

function scrollChatToEnd() {
  const log = $('#chat-log');
  log.scrollTop = log.scrollHeight;
}

async function sendChat(raw) {
  const text = (raw || '').trim();
  if (!text || chatState.busy) return;
  const input = $('#chat-text');
  input.value = '';
  input.style.height = 'auto';

  chatState.busy = true;
  $('#chat-send').disabled = true;
  appendMsg('user', text, null);

  const { bubble } = appendMsg('assistant', '', null, false);
  const cursor = el('span', 'cursor');
  bubble.append(cursor);

  let answer = '';
  let generator = '';
  let sawDone = false;
  chatState.controller = new AbortController();

  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session: chatState.session,
        city_code: chatState.city?.code || null,
        city_name: chatState.city?.name || null,
        message: text,
      }),
      signal: chatState.controller.signal,
    });
    if (!res.ok) {
      let msg = `请求失败 (${res.status})`;
      try { const b = await res.json(); msg = b.message || msg; } catch (e) { /* ignore */ }
      throw new Error(msg);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    const consume = () => {
      let idx;
      while ((idx = buffer.indexOf('\n\n')) !== -1) {
        const chunk = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        for (const line of chunk.split('\n')) {
          if (!line.startsWith('data:')) continue;
          const payload = line.slice(5).trim();
          if (!payload) continue;
          let obj;
          try { obj = JSON.parse(payload); } catch (e) { continue; }
          if (obj.delta) {
            answer += obj.delta;
            cursor.remove();
            bubble.innerHTML = markdownToHtml(answer);
            bubble.append(cursor);
            scrollChatToEnd();
          }
          if (obj.done) {
            sawDone = true;
            generator = obj.generator || generator;
            if (obj.city && chatState.city && obj.city !== chatState.city.name) {
              // 后端用的是另一个城市，同步一下，避免后面继续问错
              chatState.city = { code: chatState.city.code, name: obj.city };
            }
          }
        }
      }
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      consume();
    }
    buffer += decoder.decode();
    consume();
  } catch (err) {
    if (err.name === 'AbortError') {
      answer += '\n\n（已取消）';
    } else {
      answer = answer || `抱歉，出错了：${err.message}`;
      toast(err.message, true);
    }
  } finally {
    cursor.remove();
    bubble.innerHTML = markdownToHtml(answer);
    // 流没有正常收尾（网络中断 / 服务端异常）时明确告诉用户，别让半句话看起来像完整回答
    if (!sawDone && answer && !(chatState.controller && chatState.controller.signal.aborted)) {
      const warn = el('div', null, '（回答未传完，连接中断，可点重试）');
      warn.style.fontSize = '11.5px';
      warn.style.color = 'var(--warn)';
      warn.style.marginTop = '6px';
      bubble.append(warn);
    }
    if (generator) {
      const meta = el('div', null, `来自 ${generator}`);
      meta.style.fontSize = '11px';
      meta.style.color = 'var(--muted)';
      meta.style.marginTop = '6px';
      bubble.append(meta);
    }
    chatState.busy = false;
    chatState.controller = null;
    $('#chat-send').disabled = false;
    scrollChatToEnd();
  }
}

async function clearChat() {
  if (chatState.busy) return;
  try {
    await api(`/api/chat/history?session=${encodeURIComponent(chatState.session)}`, { method: 'DELETE' });
  } catch (e) { /* 清不掉也照样清空界面 */ }
  $('#chat-log').innerHTML = '';
  appendMsg('assistant', greetingText(), null, false);
}

document.addEventListener('DOMContentLoaded', boot);

