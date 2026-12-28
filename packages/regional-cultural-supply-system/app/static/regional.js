'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let meta = null;
let tab = 'matching';

const TABS = [
  ['matching', '可解释配对与情景测算'],
  ['demands', '场馆点位与需求登记'],
  ['catalog', '上游供给目录与版本'],
  ['tracking', '投放漏斗与问题复测'],
];

async function req(url, body, method = body === undefined ? 'GET' : 'POST') {
  const opt = { method, credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(url, opt);
  const d = await r.json().catch(() => ({ error: '接口响应异常' }));
  if (!r.ok || d.error) throw Error(d.error || '操作失败');
  return d;
}

function note(msg) {
  const el = $('s2Notice');
  el.textContent = msg;
  el.hidden = !msg;
}

function renderNav() {
  $('s2Nav').innerHTML = TABS.map(([k, lbl]) =>
    `<button type="button" class="${k === tab ? 'active' : ''}" data-tab="${k}">${esc(lbl)}</button>`
  ).join('');
}

async function renderMatching() {
  const data = await req('/api/matching');
  const sim = data.simulation || {};
  const rows = data.results || [];
  const base = sim.baseline || {};
  const scA = sim.scenario_add_captions || {};
  const scB = sim.scenario_upgrade_terminal || {};
  const scC = sim.scenario_combined || {};

  $('s2Main').innerHTML =
    '<div class="headrow"><div><h1>区域供需可解释配对与情景测算</h1>' +
    '<p>逐项校验用途授权、有效时段、无障碍字幕与终端编码；全部不合时如实输出零匹配缺口，不强推不合规资源。</p></div>' +
    '<div class="actions"><a href="/api/report/export?fmt=csv"><button type="button" class="btn">导出缺口对账 CSV</button></a>' +
    '<a href="/api/report/export?fmt=json"><button type="button" class="btn primary">导出完整诊断 JSON</button></a></div></div>' +
    `<div class="kpi-grid">` +
    `<div class="kpi"><small>登记需求总数</small><b>${sim.total_demands || 0}</b></div>` +
    `<div class="kpi"><small>当前合规可满足</small><b>${base.met_count || 0}</b></div>` +
    `<div class="kpi"><small>零匹配缺口需求</small><b>${base.unmet_count || 0}</b></div>` +
    `<div class="kpi"><small>基线供给覆盖率</small><b>${esc(base.coverage_rate || 'NA')}</b></div>` +
    `</div>` +
    `<div class="panel"><h2>改进情景反事实测算（测算值，非实际投放）</h2><p style="margin:0 0 12px;color:var(--muted)">${esc(sim.disclaimer || '')}</p>` +
    `<div class="sim-grid">` +
    `<div class="sim-card"><strong>${esc(scA.label)}</strong><p>可满足 <b>${scA.met_count}</b> 项（净增 <b>+${scA.incremental_gain}</b> 项，覆盖率 ${esc(scA.coverage_rate)}）</p></div>` +
    `<div class="sim-card"><strong>${esc(scB.label)}</strong><p>可满足 <b>${scB.met_count}</b> 项（净增 <b>+${scB.incremental_gain}</b> 项，覆盖率 ${esc(scB.coverage_rate)}）</p></div>` +
    `<div class="sim-card"><strong>${esc(scC.label)}</strong><p>可满足 <b>${scC.met_count}</b> 项（净增 <b>+${scC.incremental_gain}</b> 项，覆盖率 ${esc(scC.coverage_rate)}）</p></div>` +
    `</div></div>` +
    `<div class="panel"><h2>逐需求配对结果与排除理由追踪</h2><table><thead><tr><th>需求单 / 场馆</th><th>配对结论</th><th>合规候选（保留并列理由）</th><th>排除明细与缺口诊断</th></tr></thead><tbody>` +
    (!rows.length
      ? '<tr><td colspan="4">暂无需求单，请先在“场馆点位与需求登记”中录入。</td></tr>'
      : rows.map(m =>
        `<tr><td><strong>${esc(m.demand_title)}</strong><br><small>${esc(m.demand_id)} · ${esc(m.venue_name)}</small></td>` +
        `<td>${m.zero_match ? '<span class="tag danger">零匹配缺口</span>' : `<span class="tag ok">命中 ${m.matched_count} 项</span>`}</td>` +
        `<td>${m.matched_candidates.length ? m.matched_candidates.map(c => `<div><b>${esc(c.title)}</b> (${esc(c.version_code)})<br><small>${esc(c.match_reasons.join('；'))}</small></div>`).join('') : '<span style="color:var(--muted)">无合规候选（不强推）</span>'}</td>` +
        `<td>${m.primary_gaps.map(g => `<span class="tag warn">${esc(g)}</span>`).join('')}<div style="margin-top:4px;font-size:12px;color:var(--muted)">${m.excluded_details.slice(0, 3).map(e => `${esc(e.title)}：${esc(e.exclusion_reasons.join('；'))}`).join('<br>')}</div></td></tr>`
      ).join('')) +
    '</tbody></table></div>';
}

async function renderDemands() {
  const [vRes, dRes] = await Promise.all([req('/api/venues'), req('/api/demands')]);
  const venues = vRes.items || [];
  const dems = dRes.items || [];
  $('s2Main').innerHTML =
    '<div class="headrow"><div><h1>区域公共文化场馆与需求单登记</h1><p>独立登记服务点位、终端能力与无障碍约束，允许记录当前尚无资源的真实未满足需求。</p></div></div>' +
    '<div class="panel"><h2>新增区域文化需求单</h2><div class="form-grid">' +
    `<label class="f">服务场馆<select id="dm_venue">${venues.map(v => `<option value="${esc(v.venue_id)}">${esc(v.venue_name)} (${esc(v.venue_type)})</option>`).join('')}</select></label>` +
    '<label class="f">需求名称 *<input id="dm_title" placeholder="如：社区银发非遗专场展映"></label>' +
    '<label class="f">服务对象<input id="dm_aud" placeholder="如：社区老人 / 青少年"></label>' +
    '<label class="f">期望主题词（顿号分隔）<input id="dm_topics" placeholder="如：非遗、运河、口述史"></label>' +
    '<label class="f">活动开始日<input id="dm_start" type="date" value="2026-12-28"></label>' +
    '<label class="f">活动结束日<input id="dm_end" type="date" value="2026-12-30"></label>' +
    '<label class="f">最小时长（分钟）<input id="dm_min" type="number" value="5"></label>' +
    '<label class="f">最大时长（分钟）<input id="dm_max" type="number" value="45"></label>' +
    `<label class="f">终端能力<select id="dm_term">${Object.entries(meta.terminal_profiles).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select></label>` +
    '<label class="f">无障碍要求<select id="dm_cap"><option value="1">必须带无障碍中文字幕</option><option value="0">不强制字幕</option></select></label>' +
    '</div><div class="actions" style="margin-top:12px"><button type="button" class="btn primary" id="btnAddDemand">登记需求单</button></div></div>' +
    '<div class="panel"><h2>已登记需求单（' + dems.length + ' 项）</h2><table><thead><tr><th>需求编号 / 名称</th><th>场馆与人群</th><th>活动窗口与时长</th><th>约束条件</th></tr></thead><tbody>' +
    dems.map(d =>
      `<tr><td><b>${esc(d.title)}</b><br><small>${esc(d.demand_id)}</small></td>` +
      `<td>${esc(d.venue_name)}<br><small>${esc(d.audience_group || '-')}</small></td>` +
      `<td>${esc(d.start_date)} 至 ${esc(d.end_date)}<br><small>${d.min_minutes}–${d.max_minutes} 分钟</small></td>` +
      `<td>${d.require_captions ? '<span class="tag warn">须中文字幕</span>' : ''}<span class="tag">${esc(meta.terminal_profiles[d.terminal_profile] || d.terminal_profile)}</span><br><small>主题：${esc((d.topics || []).join('、'))}</small></td></tr>`
    ).join('') + '</tbody></table></div>';
}

async function renderCatalog() {
  const res = await req('/api/catalog');
  const items = res.items || [];
  $('s2Main').innerHTML =
    '<div class="headrow"><div><h1>上游受控供给目录与版本状态</h1><p>导入 S1 导出的脱敏交换 JSON 或第三方合法清单；上游已撤回版本自动拦截新匹配并保留既有历史台账。</p></div></div>' +
    '<div class="panel"><h2>导入上游 JSON 供给交换目录</h2><textarea id="impJson" rows="4" style="width:100%;padding:8px;border:1px solid var(--line);border-radius:6px" placeholder=\'粘贴 S1 导出的 cultural_supply_exchange_v1 JSON 内容\'></textarea>' +
    '<div class="actions" style="margin-top:8px"><button type="button" class="btn primary" id="btnImpCat">校验并导入目录快照</button></div></div>' +
    '<div class="panel"><h2>当前候选供给目录（' + items.length + ' 项）</h2><table><thead><tr><th>资源 / 版本</th><th>供给状态与有效期</th><th>字幕 / 终端兼容性</th><th>版本状态</th></tr></thead><tbody>' +
    items.map(x =>
      `<tr><td><b>${esc(x.title)}</b><br><small>${esc(x.resource_id)} · ${esc(x.version_code)}</small></td>` +
      `<td><span class="tag ${x.supply_status === '可供' ? 'ok' : 'warn'}">${esc(x.supply_status)}</span><br><small>${esc(x.valid_from || '-')} ~ ${esc(x.valid_until || '-')}</small></td>` +
      `<td>字幕：${x.has_subtitle ? '有' : '无'} · H.264兼容：${x.web_compatible ? '是' : '否'}<br><small>主题：${esc((x.tags || []).join('、'))}</small></td>` +
      `<td>${x.revoked_in_upstream ? '<span class="tag danger">上游已撤回（禁新匹配）</span>' : '<span class="tag ok">有效在库</span>'}</td></tr>`
    ).join('') + '</tbody></table></div>';
}

async function renderTracking() {
  const res = await req('/api/deliveries');
  const m = res.metrics || {};
  const dels = res.deliveries || [];
  const issues = res.issues || [];
  $('s2Main').innerHTML =
    '<div class="headrow"><div><h1>服务投放漏斗与问题复测闭环</h1><p>严格区分推荐、接收、实际投放与完成四态；改后未复测问题绝不计入已解决；零启动与缺测显式标 NA。</p></div></div>' +
    '<div class="kpi-grid">' +
    `<div class="kpi"><small>去重投放批次</small><b>${m.total_delivery_batches}</b></div>` +
    `<div class="kpi"><small>真实完成服务</small><b>${m.completed_service_count}</b></div>` +
    `<div class="kpi"><small>原始人数 / 人次</small><b>${esc(m.unique_participants_total)} / ${esc(m.attendance_person_times_total)}</b></div>` +
    `<div class="kpi"><small>复测通过解决率</small><b>${esc(m.issue_resolution_rate)}</b></div>` +
    '</div>' +
    '<div class="panel"><h2>场馆投放记录（' + dels.length + ' 条）</h2><table><thead><tr><th>批次 / 编号</th><th>需求与资源</th><th>四态阶段</th><th>人数 / 人次</th></tr></thead><tbody>' +
    dels.map(d =>
      `<tr><td><b>${esc(d.batch_no)}</b><br><small>${esc(d.delivery_id)}</small></td>` +
      `<td>需求 ${esc(d.demand_id)} · 场馆 ${esc(d.venue_id)}<br><small>资源 ${esc(d.resource_id)} (${esc(d.resource_version)})</small></td>` +
      `<td><span class="tag ${d.stage === 'service_completed' ? 'ok' : 'warn'}">${esc(meta.delivery_stages[d.stage] || d.stage)}</span></td>` +
      `<td>${d.unique_participants ?? 'NA'} 人 / ${d.attendance_person_times ?? 'NA'} 人次</td></tr>`
    ).join('') + '</tbody></table></div>' +
    '<div class="panel"><h2>问题反馈与复测台账（按问题编号去重，' + issues.length + ' 条）</h2><table><thead><tr><th>问题编号 / 类别</th><th>问题描述</th><th>复测状态</th><th>复测记录</th></tr></thead><tbody>' +
    issues.map(i =>
      `<tr><td><b>${esc(i.issue_code)}</b><br><small>${esc(i.category)}</small></td>` +
      `<td>${esc(i.description)}</td>` +
      `<td><span class="tag ${i.status === 'retest_passed' ? 'ok' : 'warn'}">${esc(meta.issue_states[i.status] || i.status)}</span></td>` +
      `<td>${esc(i.retest_note || '-')}</td></tr>`
    ).join('') + '</tbody></table></div>';
}

async function render() {
  renderNav();
  note('');
  if (tab === 'matching') await renderMatching();
  else if (tab === 'demands') await renderDemands();
  else if (tab === 'catalog') await renderCatalog();
  else await renderTracking();
}

document.addEventListener('click', async e => {
  const tb = e.target.closest('[data-tab]');
  if (tb) { tab = tb.dataset.tab; return render().catch(err => note(err.message)); }
  if (e.target.id === 'btnAddDemand') {
    try {
      await req('/api/demands', {
        venue_id: $('dm_venue').value,
        title: $('dm_title').value.trim(),
        audience_group: $('dm_aud').value.trim(),
        topics: $('dm_topics').value.trim(),
        start_date: $('dm_start').value,
        end_date: $('dm_end').value,
        min_minutes: Number($('dm_min').value || 0),
        max_minutes: Number($('dm_max').value || 120),
        terminal_profile: $('dm_term').value,
        require_captions: $('dm_cap').value === '1',
      });
      note('已登记区域文化需求单，可切至“可解释配对与情景测算”查看实时匹配结果。');
      await renderDemands();
    } catch (err) { note(err.message); }
  }
  if (e.target.id === 'btnImpCat') {
    try {
      const parsed = JSON.parse($('impJson').value);
      const r = await req('/api/catalog/import', parsed);
      note(`导入成功（快照 ${r.snapshot_id}）：写入 ${r.imported} 条候选资源，标记上游撤回 ${r.revoked_marked} 条。`);
      await renderCatalog();
    } catch (err) { note('JSON 格式或目录内容有误：' + err.message); }
  }
});

(async () => {
  meta = await req('/api/meta');
  await render();
})();
