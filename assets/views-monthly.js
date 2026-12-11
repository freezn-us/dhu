/* 月报工作台：数据完整性概览、待审核队列、人工补充录入、正式月报生成与发布 */
(function () {
  'use strict';
  var S = window.Store, U = window.UI;

  var month = '';
  var tab = 'overview';
  var overview = null, manual = null;
  var loading = false, loaded = false, seq = 0, errMsg = '';
  var migrating = false, migrateErr = '';
  var report = null, repLoading = false, repErr = '', repSeq = 0;
  var generating = false, busy = false;
  var detail = null, detailRun = '', detailLoading = false;
  var evSessions = [], evItems = [];

  var SITE = { media: '多媒体教室', lab: '机房', unallocated: '其他区域' };
  var WORK_TYPE = {
    inspection_shift: '日常巡检班次', repair_service: '维修及服务', system_update: '系统/软件/网络更新',
    exam_support: '考试保障', installation_support: '安装配合与审验', special_project: '专项维护',
    environment_work: '环境与网络专项', tool_project: '工具建设'
  };
  var EVENT_TYPE = {
    exam_support: '考试保障', installation_support: '安装配合与审验', special_project: '专项维护',
    environment_work: '环境与网络专项', network_project: '网络改造', third_party_test: '第三方测试',
    tool_project: '工具建设'
  };
  var RECORD_STATUS = {
    valid: ['有效', 'tag-green'], pending_review: ['待审核', 'tag-orange'],
    duplicate: ['重复', 'tag-gray'], excluded: ['已排除', 'tag-gray'], failed: ['导入失败', 'tag-red']
  };
  var DOC_STATUS = {
    pending: ['待确认', 'tag-orange'], planned: ['待确认', 'tag-orange'],
    confirmed: ['已确认', 'tag-green'], rejected: ['已排除', 'tag-gray']
  };

  function canEdit() { return S.hasPermission('monthly_report_edit'); }
  function canApprove() { return S.hasPermission('monthly_report_approve'); }
  function canMigrate() { return S.isAdmin(); }

  function initMonth() {
    if (month) return;
    var now = S.nowLocal();
    month = S.fmtDate(now).slice(0, 7);
  }

  function num(v) { return (v === null || v === undefined || v === '') ? '—' : v; }
  function esc(v) { return S.esc(v === null || v === undefined ? '' : String(v)); }
  function tag(map, key) {
    var m = map[key];
    if (!m) return '<span class="tag tag-gray">' + esc(key || '未判定') + '</span>';
    return '<span class="tag ' + m[1] + '">' + m[0] + '</span>';
  }
  function siteText(r) {
    var parts = [SITE[r.site_type] || r.site_type || '未判定'];
    if (r.building) parts.push(r.building);
    if (r.room) parts.push(r.room);
    return parts.join(' · ');
  }
  function qtyText(r) {
    var unit = r.unit ? ' ' + r.unit : '';
    if (r.quantity_type === 'estimated') return num(r.quantity_min) + '～' + num(r.quantity_max) + unit;
    return num(r.quantity_exact) + unit;
  }
  function countBy(obj, key) { return obj && obj[key] ? obj[key] : 0; }

  function pending() {
    var m = manual || {};
    return {
      work: (m.workRecords || []).length,
      materials: (m.materials || []).filter(function (r) { return r.status === 'pending'; }).length,
      assets: (m.assetReplacements || []).filter(function (r) { return r.status === 'pending'; }).length,
      events: (m.specialEvents || []).filter(function (r) { return r.status === 'pending' || r.status === 'planned'; }).length
    };
  }

  // ---------- 数据加载 ----------
  function load() {
    var my = ++seq;
    loading = true;
    errMsg = '';
    App.render();
    Promise.all([S.monthlyOverview(month), S.monthlyManual(month)]).then(function (res) {
      if (my !== seq) return;
      overview = res[0];
      manual = res[1];
      loading = false;
      App.render();
    }).catch(function (e) {
      if (my !== seq) return;
      loading = false;
      overview = null;
      manual = null;
      errMsg = e.status === 403 ? '当前账号没有月报查看权限（需要「统计报表」权限）' : (e.message || '加载失败');
      App.render();
    });
  }

  function reload() {
    load();
    if (report && report.run) {
      detail = null;
      detailRun = '';
      loadReport(report.run.id);
    }
  }
  function setMonth(v) {
    if (!v) return;
    month = v;
    report = null;
    repErr = '';
    repSeq++;
    detail = null;
    detailRun = '';
    load();
  }
  function setTab(t) {
    tab = t;
    if (t === 'report' && !report && !repLoading && !repErr) {
      var runs = (overview && overview.runs) || [];
      if (runs.length) loadReport(runs[0].id);
    }
    App.render();
  }

  // ---------- 概览 ----------
  function overviewHtml() {
    var rd = overview.readiness || {};
    var wr = rd.workRecords || {};
    var mr = rd.monthRecords || {};
    var sch = rd.schedule || {};
    var p = pending();
    var monthTotal = Object.keys(mr.byStatus || {}).reduce(function (a, k) { return a + mr.byStatus[k]; }, 0);
    var pendingDocs = p.materials + p.assets + p.events;

    var kpis = '<div class="kpis" style="grid-template-columns:repeat(4,1fr)">' +
      '<div class="kpi blue"><div class="lab">本月工作记录</div><div class="val">' + monthTotal + '</div>' +
      '<div class="sub">待审核 ' + countBy(mr.byStatus, 'pending_review') + ' 条</div></div>' +
      '<div class="kpi orange"><div class="lab">待人工处理</div><div class="val">' + (p.work + pendingDocs) + '</div>' +
      '<div class="sub">工作记录 ' + p.work + ' · 耗材/设备/专项 ' + pendingDocs + '</div></div>' +
      '<div class="kpi ' + (sch.missingDays ? 'red' : 'green') + '"><div class="lab">排课缺失天数</div><div class="val">' +
      num(sch.missingDays) + '<small> / ' + num(sch.expectedDays) + ' 天</small></div>' +
      '<div class="sub">未导入按缺失计，不按 0 计</div></div>' +
      '<div class="kpi purple"><div class="lab">影响字段缺失</div><div class="val">' + num(wr.impactFieldsNull) + '</div>' +
      '<div class="sub">影响绝对结论的表述口径</div></div>' +
      '</div>';

    var mig = rd.migration;
    var migStats = (mig && mig.stats) || {};
    var migBtn = migrating
      ? '<button class="btn btn-primary btn-sm" disabled>' + U.icon('refresh') + '迁移执行中…</button>'
      : '<button class="btn ' + (mig ? 'btn-ghost' : 'btn-primary') + ' btn-sm" onclick="Views.monthly.runMigration()">' +
        U.icon('refresh') + (mig ? '重新执行数据迁移' : '执行数据迁移') + '</button>';
    var migrateBar = canMigrate()
      ? migBtn + '<span class="hint">幂等执行，不删除、不改写原始数据</span>'
      : '<span class="hint">' + (mig ? '数据迁移已由管理员执行' : '尚未执行数据迁移，需管理员在此页面执行') + '</span>';

    var meta = '<div class="card"><div class="card-head"><h3>' + U.icon('file') + '口径与迁移</h3>' +
      '<div class="head-actions" style="margin-left:auto">' + migrateBar + '</div></div>' +
      '<div class="stat-line">' +
      '<span>口径版本：<b>' + esc(overview.caliberVersion) + '</b></span>' +
      '<span>模板版本：<b>' + esc(overview.templateVersion) + '</b></span>' +
      '<span>结构版本：<b>' + esc(overview.schemaVersion) + '</b></span>' +
      '<span>迁移：<b>' + (mig ? esc(mig.at) + ' · ' + esc(migStats.actor || '系统') : '尚未执行') + '</b></span>' +
      '</div>' +
      (migrateErr ? '<div class="alert err">' + esc(migrateErr) + '</div>' : '') +
      (mig ? '' : '<div class="alert warn">历史工单、巡视、排课与配件明细尚未回填到规范化表，本页与后续月报都会缺少数据。请管理员点击上方「执行数据迁移」。</div>') +
      '<div class="hint">工作记录与派生数据只来自规范化表；缺失、未映射和冲突一律以状态表达，不会被当作 0 计入。</div></div>';

    var statusRows = Object.keys(mr.byStatus || {}).map(function (k) {
      return '<tr><td>' + tag(RECORD_STATUS, k) + '</td><td>' + mr.byStatus[k] + '</td></tr>';
    }).join('');
    var typeRows = Object.keys(wr.byWorkType || {}).map(function (k) {
      return '<tr><td>' + esc(WORK_TYPE[k] || k) + '</td><td>' + wr.byWorkType[k] + '</td></tr>';
    }).join('');
    var siteRows = Object.keys(wr.bySiteType || {}).map(function (k) {
      return '<tr><td>' + esc(SITE[k] || k) + '</td><td>' + wr.bySiteType[k] + '</td></tr>';
    }).join('');

    var records = '<div class="card"><div class="card-head"><h3>' + U.icon('list') + '工作记录分布</h3></div>' +
      '<div class="table-scroll"><table class="data-table"><thead><tr><th>本月状态</th><th>数量</th></tr></thead><tbody>' +
      (statusRows || '<tr><td colspan="2"><div class="empty">本月暂无工作记录</div></td></tr>') +
      '</tbody></table></div>' +
      '<div class="table-scroll" style="margin-top:12px"><table class="data-table"><thead><tr><th>工作类型（全库）</th><th>数量</th></tr></thead><tbody>' +
      (typeRows || '<tr><td colspan="2"><div class="empty">暂无数据</div></td></tr>') +
      '</tbody></table></div>' +
      '<div class="table-scroll" style="margin-top:12px"><table class="data-table"><thead><tr><th>区域（全库）</th><th>数量</th></tr></thead><tbody>' +
      (siteRows || '<tr><td colspan="2"><div class="empty">暂无数据</div></td></tr>') +
      '</tbody></table></div></div>';

    var missing = sch.missingDates || [];
    var schedule = '<div class="card"><div class="card-head"><h3>' + U.icon('calendar') + '排课覆盖</h3></div>' +
      '<div class="stat-line">' +
      '<span>预期天数：<b>' + num(sch.expectedDays) + '</b></span>' +
      '<span>已导入：<b>' + num(sch.importedDays) + '</b></span>' +
      '<span>确认无课：<b>' + num(sch.confirmedEmptyDays) + '</b></span>' +
      '<span>不适用：<b>' + num(sch.notApplicableDays) + '</b></span>' +
      '<span>缺失：<b>' + num(sch.missingDays) + '</b></span>' +
      '<span>课时占用：<b>' + num(sch.occupancy) + '</b></span>' +
      '<span>节次冲突：<b>' + num(sch.conflicts) + '</b></span>' +
      '<span>未处理解析问题：<b>' + num(sch.openIssues) + '</b></span>' +
      '</div>' +
      (missing.length ? '<div class="alert warn">缺失日期（共 ' + missing.length + ' 天）：' +
        esc(missing.slice(0, 12).join('、')) + (missing.length > 12 ? ' …' : '') + '</div>' : '') +
      '</div>';

    var issues = (rd.openParseIssues || []).map(function (i) {
      return '<tr><td style="white-space:nowrap">' + esc(i.date || '—') + '</td>' +
        '<td>' + esc(i.issue_type) + '</td><td>' + esc(i.severity) + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(i.detail) + '</td></tr>';
    }).join('');
    var issueCard = '<div class="card"><div class="card-head"><h3>' + U.icon('alert') + '未处理的解析问题</h3></div>' +
      '<div class="table-scroll"><table class="data-table"><thead><tr><th>日期</th><th>类型</th><th>级别</th><th>说明</th></tr></thead><tbody>' +
      (issues || '<tr><td colspan="4"><div class="empty">没有未处理的解析问题</div></td></tr>') +
      '</tbody></table></div></div>';

    return kpis + meta + records + schedule + issueCard;
  }

  // ---------- 待审核 ----------
  function reviewBtns(target, id) {
    if (!canApprove()) return '<span class="hint">需「月报审核发布」权限</span>';
    return '<button class="btn btn-primary btn-sm" onclick="Views.monthly.review(\'' + target + '\',\'' + esc(id) + '\',\'confirm\')">确认</button>' +
      '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.review(\'' + target + '\',\'' + esc(id) + '\',\'reject\')">排除</button>';
  }

  function reviewHtml() {
    var m = manual || {};
    var p = pending();
    var work = (m.workRecords || []).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.work_date) + '</td>' +
        '<td>' + esc(siteText(r)) + '</td>' +
        '<td>' + esc(WORK_TYPE[r.work_type] || r.work_type || '—') + '</td>' +
        '<td>' + esc(r.fault_detail || '—') + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.exclusion_reason || '—') + '</td>' +
        '<td style="white-space:nowrap">' + reviewBtns('work_records', r.id) + '</td></tr>';
    }).join('');
    var mats = (m.materials || []).filter(function (r) { return r.status === 'pending'; }).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.usage_date) + '</td>' +
        '<td>' + esc(r.material_name) + '</td><td>' + esc(qtyText(r)) + '</td>' +
        '<td>' + esc(siteText(r)) + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.basis || '—') + '</td>' +
        '<td style="white-space:nowrap">' + reviewBtns('material_usages', r.id) + '</td></tr>';
    }).join('');
    var assets = (m.assetReplacements || []).filter(function (r) { return r.status === 'pending'; }).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.replacement_date) + '</td>' +
        '<td>' + esc(r.asset_name) + '</td><td>' + esc(r.asset_category || '—') + '</td>' +
        '<td>' + esc(num(r.quantity) + (r.unit ? ' ' + r.unit : '')) + '</td>' +
        '<td>' + esc(siteText(r)) + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.reason || '—') + '</td>' +
        '<td style="white-space:nowrap">' + reviewBtns('asset_replacements', r.id) + '</td></tr>';
    }).join('');
    var events = (m.specialEvents || []).filter(function (r) { return r.status === 'pending' || r.status === 'planned'; }).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.start_date) + ' ~ ' + esc(r.end_date) + '</td>' +
        '<td>' + esc(EVENT_TYPE[r.event_type] || r.event_type) + '</td>' +
        '<td>' + esc(r.title) + '</td>' +
        '<td>场次 ' + (r.sessions || []).length + ' · 明细 ' + (r.items || []).length + '</td>' +
        '<td>' + esc(siteText(r)) + '</td>' +
        '<td style="white-space:nowrap">' + reviewBtns('special_events', r.id) + '</td></tr>';
    }).join('');

    function card(title, icon, head, rows, cols, empty) {
      return '<div class="card"><div class="card-head"><h3>' + U.icon(icon) + title + '</h3></div>' +
        '<div class="table-scroll"><table class="data-table"><thead><tr>' + head + '</tr></thead><tbody>' +
        (rows || '<tr><td colspan="' + cols + '"><div class="empty">' + empty + '</div></td></tr>') +
        '</tbody></table></div></div>';
    }

    return '<div class="alert info">审核只改状态，不删除记录；「排除」必须填写原因。共 ' +
      (p.work + p.materials + p.assets + p.events) + ' 条待处理。</div>' +
      card('待审核工作记录（' + p.work + '）', 'list',
        '<th>日期</th><th>区域</th><th>类型</th><th>故障/内容</th><th>原因</th><th>操作</th>', work, 6, '没有待审核的工作记录') +
      card('待确认耗材（' + p.materials + '）', 'bag',
        '<th>日期</th><th>耗材</th><th>数量</th><th>区域</th><th>依据</th><th>操作</th>', mats, 6, '没有待确认的耗材记录') +
      card('待确认关键设备更换（' + p.assets + '）', 'server',
        '<th>日期</th><th>设备</th><th>类别</th><th>数量</th><th>区域</th><th>说明</th><th>操作</th>', assets, 7, '没有待确认的关键设备更换') +
      card('待确认专项事件（' + p.events + '）', 'star',
        '<th>起止日期</th><th>类型</th><th>名称</th><th>场次/明细</th><th>区域</th><th>操作</th>', events, 6, '没有待确认的专项事件');
  }

  function review(target, id, action) {
    if (action === 'confirm') {
      S.monthlyReview(target, id, 'confirm', '').then(function () {
        U.toast('已确认', 'ok');
        load();
      }).catch(function (e) { U.toast(e.message || '审核失败', 'err'); });
      return;
    }
    U.modal('排除记录', '<div class="form"><div class="field"><label>排除原因<span class="req">*</span></label>' +
      '<textarea class="input" id="mr-note" rows="3" placeholder="说明为什么排除，审核留痕"></textarea></div></div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.confirmReject(\'' + target + '\',\'' + esc(id) + '\')">确认排除</button>');
  }

  function confirmReject(target, id) {
    var note = (document.getElementById('mr-note') || {}).value || '';
    if (!note.trim()) { U.toast('排除必须填写原因', 'err'); return; }
    S.monthlyReview(target, id, 'reject', note.trim()).then(function () {
      U.closeModal();
      U.toast('已排除', 'ok');
      load();
    }).catch(function (e) { U.toast(e.message || '审核失败', 'err'); });
  }

  // ---------- 人工补充记录 ----------
  function recordsHtml() {
    var m = manual || {};
    var mats = (m.materials || []).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.usage_date) + '</td>' +
        '<td>' + esc(r.material_name) + '</td><td>' + esc(qtyText(r)) + '</td>' +
        '<td>' + esc(siteText(r)) + '</td><td>' + tag(DOC_STATUS, r.status) + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.basis || '—') + '</td></tr>';
    }).join('');
    var assets = (m.assetReplacements || []).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.replacement_date) + '</td>' +
        '<td>' + esc(r.asset_name) + '</td><td>' + esc(r.asset_category || '—') + '</td>' +
        '<td>' + esc(num(r.quantity) + (r.unit ? ' ' + r.unit : '')) + '</td>' +
        '<td>' + esc(siteText(r)) + '</td><td>' + tag(DOC_STATUS, r.status) + '</td></tr>';
    }).join('');
    var events = (m.specialEvents || []).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.start_date) + ' ~ ' + esc(r.end_date) + '</td>' +
        '<td>' + esc(EVENT_TYPE[r.event_type] || r.event_type) + '</td>' +
        '<td>' + esc(r.title) + '</td>' +
        '<td>场次 ' + (r.sessions || []).length + ' · 明细 ' + (r.items || []).length + '</td>' +
        '<td>' + esc(siteText(r)) + '</td><td>' + tag(DOC_STATUS, r.status) + '</td></tr>';
    }).join('');
    var cal = (m.workCalendar || []).map(function (r) {
      return '<tr><td style="white-space:nowrap">' + esc(r.date) + '</td>' +
        '<td>' + esc(SITE[r.site_type] || r.site_type) + '</td>' +
        '<td>' + (r.expected ? '预期工作日' : '非预期') + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.reason || r.note || '—') + '</td>' +
        '<td>' + esc(r.confirmed_by || '—') + '</td></tr>';
    }).join('');

    function card(title, icon, head, rows, cols, empty) {
      return '<div class="card"><div class="card-head"><h3>' + U.icon(icon) + title + '</h3></div>' +
        '<div class="table-scroll"><table class="data-table"><thead><tr>' + head + '</tr></thead><tbody>' +
        (rows || '<tr><td colspan="' + cols + '"><div class="empty">' + empty + '</div></td></tr>') +
        '</tbody></table></div></div>';
    }

    return card('耗材记录', 'bag', '<th>日期</th><th>耗材</th><th>数量</th><th>区域</th><th>状态</th><th>依据</th>',
      mats, 6, '本月没有耗材记录') +
      card('关键设备更换', 'server', '<th>日期</th><th>设备</th><th>类别</th><th>数量</th><th>区域</th><th>状态</th>',
        assets, 6, '本月没有关键设备更换记录') +
      card('专项事件', 'star', '<th>起止日期</th><th>类型</th><th>名称</th><th>场次/明细</th><th>区域</th><th>状态</th>',
        events, 6, '本月没有专项事件') +
      card('预期工作日历', 'calendar', '<th>日期</th><th>区域</th><th>预期</th><th>原因/备注</th><th>确认人</th>',
        cal, 5, '本月没有人工配置的日历');
  }

  // ---------- 录入弹窗 ----------
  function field(label, id, opts) {
    opts = opts || {};
    var req = opts.required ? '<span class="req">*</span>' : '';
    var input;
    if (opts.type === 'select') {
      input = '<select class="input" id="' + id + '">' + (opts.options || []).map(function (o) {
        return '<option value="' + esc(o[0]) + '"' + (o[0] === (opts.value || '') ? ' selected' : '') + '>' + esc(o[1]) + '</option>';
      }).join('') + '</select>';
    } else if (opts.type === 'textarea') {
      input = '<textarea class="input" id="' + id + '" rows="' + (opts.rows || 2) + '">' + esc(opts.value || '') + '</textarea>';
    } else {
      input = '<input class="input" id="' + id + '" type="' + (opts.type || 'text') + '"' +
        (opts.value !== undefined ? ' value="' + esc(opts.value) + '"' : '') +
        (opts.placeholder ? ' placeholder="' + esc(opts.placeholder) + '"' : '') + '>';
    }
    return '<div class="field"><label>' + label + req + '</label>' + input + '</div>';
  }
  function siteFields() {
    return '<div class="row-2">' +
      field('区域（留空按站点映射判定）', 'mf-site', { type: 'select', options: [['', '自动判定'], ['media', '多媒体教室'], ['lab', '机房'], ['unallocated', '其他区域']] }) +
      field('楼栋', 'mf-building') + '</div>' +
      '<div class="row-2">' + field('教室', 'mf-room') + field('备注', 'mf-note') + '</div>';
  }
  function readSite() {
    return {
      site_type: val('mf-site'), building: val('mf-building'), room: val('mf-room')
    };
  }
  function val(id) {
    var el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  }
  function today() { return S.fmtDate(S.nowLocal()); }

  function addMaterial() {
    U.modal('新增耗材记录',
      '<div class="form">' +
      '<div class="row-2">' + field('耗材名称', 'mf-name', { required: true }) + field('类别', 'mf-cat') + '</div>' +
      '<div class="row-2">' + field('使用日期', 'mf-date', { type: 'date', required: true, value: today() }) +
      field('单位', 'mf-unit', { required: true, placeholder: '个 / 米 / 卷' }) + '</div>' +
      '<div class="row-2">' + field('数量类型', 'mf-qtype', { type: 'select', options: [['exact', '精确'], ['estimated', '估算']] }) +
      field('精确数量', 'mf-qexact', { type: 'number', placeholder: '数量类型为「估算」时留空' }) + '</div>' +
      '<div class="row-2">' + field('估算最小值', 'mf-qmin', { type: 'number' }) +
      field('估算最大值', 'mf-qmax', { type: 'number' }) + '</div>' +
      field('估算公式（估算时必填）', 'mf-formula', { placeholder: '如：按每间 2 个 × 12 间' }) +
      siteFields() +
      field('依据', 'mf-basis', { required: true, type: 'textarea', placeholder: '原始单据、通知或现场记录' }) +
      '</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.saveMaterial()">保存</button>');
  }

  function saveMaterial() {
    var qtype = val('mf-qtype') || 'exact';
    var data = {
      material_name: val('mf-name'), material_category: val('mf-cat'),
      usage_date: val('mf-date'), unit: val('mf-unit'),
      quantity_type: qtype, formula: val('mf-formula'), basis: val('mf-basis')
    };
    if (qtype === 'exact') data.quantity_exact = val('mf-qexact');
    else { data.quantity_min = val('mf-qmin'); data.quantity_max = val('mf-qmax'); }
    Object.assign(data, readSite());
    S.monthlyCreateMaterial(data).then(function () {
      U.closeModal();
      U.toast('已新增耗材记录，待审核', 'ok');
      load();
    }).catch(function (e) { U.toast(e.message || '保存失败', 'err'); });
  }

  function addAsset() {
    U.modal('新增关键设备更换',
      '<div class="form">' +
      '<div class="row-2">' + field('设备名称', 'mf-name', { required: true }) + field('设备类别', 'mf-cat', { required: true, placeholder: '如：功放 / 显示设备' }) + '</div>' +
      '<div class="row-2">' + field('更换日期', 'mf-date', { type: 'date', required: true, value: today() }) +
      field('数量', 'mf-qty', { type: 'number', required: true }) + '</div>' +
      '<div class="row-2">' + field('单位', 'mf-unit', { required: true, placeholder: '台 / 套' }) +
      field('更换类型', 'mf-rtype', { placeholder: '如：故障更换 / 升级' }) + '</div>' +
      '<div class="row-2">' + field('旧设备序列号', 'mf-old') + field('新设备序列号', 'mf-new') + '</div>' +
      siteFields() +
      field('依据', 'mf-basis', { required: true, type: 'textarea' }) +
      '</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.saveAsset()">保存</button>');
  }

  function saveAsset() {
    var data = {
      asset_name: val('mf-name'), asset_category: val('mf-cat'),
      replacement_date: val('mf-date'), quantity: val('mf-qty'), unit: val('mf-unit'),
      replacement_type: val('mf-rtype'), old_asset_sn: val('mf-old'), new_asset_sn: val('mf-new'),
      basis: val('mf-basis')
    };
    Object.assign(data, readSite());
    S.monthlyCreateAsset(data).then(function () {
      U.closeModal();
      U.toast('已新增关键设备更换，待审核', 'ok');
      load();
    }).catch(function (e) { U.toast(e.message || '保存失败', 'err'); });
  }

  function eventRows() {
    var s = evSessions.map(function (row, i) {
      return '<div class="row-2" data-i="' + i + '">' +
        '<div class="field"><label>场次日期</label><input class="input ev-sdate" type="date" value="' + esc(row.session_date) + '"></div>' +
        '<div class="field"><label>场次说明</label><input class="input ev-slabel" value="' + esc(row.session_label) + '"></div></div>';
    }).join('');
    var it = evItems.map(function (row, i) {
      return '<div class="row-2" data-i="' + i + '">' +
        '<div class="field"><label>明细名称</label><input class="input ev-iname" value="' + esc(row.item_name) + '"></div>' +
        '<div class="field"><label>数量 / 单位</label>' +
        '<input class="input ev-iqty" type="number" value="' + esc(row.quantity) + '" style="width:60%">' +
        '<input class="input ev-iunit" value="' + esc(row.unit) + '" style="width:38%;margin-left:2%"></div></div>';
    }).join('');
    var sBox = document.getElementById('ev-sessions');
    var iBox = document.getElementById('ev-items');
    if (sBox) sBox.innerHTML = s || '<div class="hint">未添加场次</div>';
    if (iBox) iBox.innerHTML = it || '<div class="hint">未添加明细</div>';
  }
  function addSession() {
    evSessions.push({ session_date: today(), session_label: '' });
    eventRows();
  }
  function addItem() {
    evItems.push({ item_name: '', quantity: '', unit: '' });
    eventRows();
  }

  function addEvent() {
    evSessions = [];
    evItems = [];
    U.modal('新增专项事件',
      '<div class="form">' +
      '<div class="row-2">' + field('事件类型', 'mf-etype', { type: 'select', options: Object.keys(EVENT_TYPE).map(function (k) { return [k, EVENT_TYPE[k]]; }) }) +
      field('事件名称', 'mf-title', { required: true }) + '</div>' +
      '<div class="row-2">' + field('开始日期', 'mf-start', { type: 'date', required: true, value: today() }) +
      field('结束日期', 'mf-end', { type: 'date', value: today() }) + '</div>' +
      siteFields() +
      field('说明', 'mf-desc', { type: 'textarea' }) +
      '<div class="field"><label>场次（场次与数量分开统计，不相加）</label>' +
      '<div id="ev-sessions"></div>' +
      '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addSession()">' + U.icon('plus') + '添加场次</button></div>' +
      '<div class="field"><label>明细（设备 / 数量）</label>' +
      '<div id="ev-items"></div>' +
      '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addItem()">' + U.icon('plus') + '添加明细</button></div>' +
      field('依据', 'mf-basis', { required: true, type: 'textarea' }) +
      '</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.saveEvent()">保存</button>', { wide: true });
    eventRows();
  }

  function readEventRows() {
    var sessions = [];
    document.querySelectorAll('#ev-sessions .row-2').forEach(function (row) {
      var d = row.querySelector('.ev-sdate').value;
      var l = row.querySelector('.ev-slabel').value;
      if (d) sessions.push({ session_date: d, session_label: l });
    });
    var items = [];
    document.querySelectorAll('#ev-items .row-2').forEach(function (row) {
      var n = row.querySelector('.ev-iname').value.trim();
      if (!n) return;
      items.push({
        item_name: n,
        quantity: row.querySelector('.ev-iqty').value,
        unit: row.querySelector('.ev-iunit').value.trim(),
        item_type: 'device'
      });
    });
    return { sessions: sessions, items: items };
  }

  function saveEvent() {
    var data = {
      event_type: val('mf-etype'), title: val('mf-title'),
      start_date: val('mf-start'), end_date: val('mf-end') || val('mf-start'),
      description: val('mf-desc'), basis: val('mf-basis')
    };
    Object.assign(data, readSite());
    Object.assign(data, readEventRows());
    S.monthlyCreateEvent(data).then(function () {
      U.closeModal();
      U.toast('已新增专项事件，待审核', 'ok');
      load();
    }).catch(function (e) { U.toast(e.message || '保存失败', 'err'); });
  }

  function addCalendar() {
    U.modal('配置预期工作日历',
      '<div class="form">' +
      '<div class="row-2">' + field('日期', 'mf-date', { type: 'date', required: true, value: today() }) +
      field('区域', 'mf-site', { type: 'select', options: [['media', '多媒体教室'], ['lab', '机房'], ['unallocated', '其他区域']] }) + '</div>' +
      field('是否为预期工作日', 'mf-expected', { type: 'select', options: [['1', '是'], ['0', '否']] }) +
      field('原因（标记为非预期时必填）', 'mf-reason') +
      field('备注', 'mf-note') +
      '</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.saveCalendar()">保存</button>');
  }

  function saveCalendar() {
    var data = {
      date: val('mf-date'), site_type: val('mf-site'),
      expected: val('mf-expected'), reason: val('mf-reason'), note: val('mf-note')
    };
    S.monthlySaveCalendar(data).then(function () {
      U.closeModal();
      U.toast('已保存日历配置', 'ok');
      load();
    }).catch(function (e) { U.toast(e.message || '保存失败', 'err'); });
  }

  // ---------- 历史数据迁移 ----------
  function runMigration() {
    var already = !!(overview && (overview.readiness || {}).migration);
    U.confirm(already ? '重新执行数据迁移' : '执行月报数据迁移',
      '把历史工单、巡视任务、排课与配件明细回填到月报规范化层。<br>' +
      '· 幂等，可重复执行；已迁移过的批次不会重复写入<br>' +
      '· 只新增规范化数据，不删除、不改写原始记录<br>' +
      '· 数据量大时可能需要几分钟，期间页面会显示「迁移执行中」，请勿重复点击' +
      (already ? '<br>· 上次迁移：' + esc(overview.readiness.migration.at) : ''),
      doMigrate, '开始迁移');
  }

  function doMigrate() {
    migrating = true;
    migrateErr = '';
    App.render();
    S.monthlyMigrate().then(function (res) {
      migrating = false;
      var st = (res && res.stats) || {};
      U.toast('数据迁移完成' + (st.migratedAt ? '（' + st.migratedAt.slice(0, 19).replace('T', ' ') + '）' : ''), 'ok');
      load();
    }).catch(function (e) {
      migrating = false;
      migrateErr = e.message || '迁移失败';
      U.toast(migrateErr, 'err');
      App.render();
    });
  }

  // ---------- 正式月报 ----------
  function canGenerate() { return S.hasPermission('monthly_report_generate'); }
  function canExport() { return S.hasPermission('monthly_report_export'); }

  var RUN_STATUS = {
    draft: ['草稿（未发布）', 'tag-orange'], submitted: ['待审核', 'tag-blue'],
    published: ['已发布', 'tag-green'], rejected: ['已驳回', 'tag-red']
  };
  var QUALITY = { blocked: ['存在阻塞项', 'tag-red'], warning: ['需注意', 'tag-orange'], ready: ['数据可用', 'tag-green'] };
  var ADJ_STATUS = {
    pending: ['待审核', 'tag-orange'], approved: ['已批准', 'tag-green'],
    rejected: ['已驳回', 'tag-red']
  };

  function citationText(list) {
    var ids = [];
    (list || []).forEach(function (c) {
      var id = (c && c.metric_id) || c;
      if (id && ids.indexOf(id) < 0) ids.push(id);
    });
    return ids.length ? '引用：' + ids.join('、') : '';
  }

  function loadReport(runId) {
    if (!runId) { report = null; App.render(); return; }
    if (detailRun !== runId) { detail = null; detailRun = ''; }
    var my = ++repSeq;
    repLoading = true;
    repErr = '';
    App.render();
    S.monthlyReport(runId).then(function (res) {
      if (my !== repSeq) return;
      report = res.report || null;
      repLoading = false;
      App.render();
    }).catch(function (e) {
      if (my !== repSeq) return;
      repLoading = false;
      repErr = e.status === 403 ? '当前账号没有月报查看权限（需要「统计报表」权限）' : (e.message || '读取失败');
      App.render();
    });
  }

  function generateReport() {
    U.modal('生成正式月报',
      '<div class="form"><div class="field"><label>统计月份</label>' +
      '<input class="input" value="' + esc(month) + '" disabled></div>' +
      '<div class="field"><label>版本备注</label>' +
      '<textarea class="input" id="rp-note" rows="3" placeholder="本次生成的背景，例如：补录 11-05 停电后重新生成"></textarea></div>' +
      '</div><div class="hint" style="margin-top:8px">生成只做快照与组装：数字取自规范化表，' +
      '章节文字为草稿并标注引用指标；已批准的月报调整会自动沿用。</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.doGenerate()">生成新版本</button>');
  }

  function doGenerate() {
    var note = ((document.getElementById('rp-note') || {}).value || '').trim();
    generating = true;
    repErr = '';
    App.render();
    S.monthlyGenerate(month, note).then(function (res) {
      generating = false;
      U.closeModal();
      U.toast('已生成运行版本 ' + ((res && res.runId) || ''), 'ok');
      tab = 'report';
      report = (res && res.report) || null;
      detail = null;
      detailRun = '';
      S.monthlyOverview(month).then(function (ov) { overview = ov; App.render(); });
    }).catch(function (e) {
      generating = false;
      repErr = e.message || '生成失败';
      U.toast(repErr, 'err');
      App.render();
    });
  }

  function setStatus(action) {
    if (!report || !report.run) return;
    var runId = report.run.id;
    if (action === 'reject') {
      U.modal('驳回月报',
        '<div class="form"><div class="field"><label>原因<span class="req">*</span></label>' +
        '<textarea class="input" id="st-note" rows="3" placeholder="说明需要补充或修正的内容"></textarea></div></div>',
        '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
        '<button class="btn btn-primary" onclick="Views.monthly.doSetStatus(\'' + action + '\')">确认</button>');
      return;
    }
    doSetStatus(action, '');
  }

  function doSetStatus(action, forceNote) {
    var runId = report && report.run ? report.run.id : '';
    var note = (forceNote !== undefined && forceNote !== null) ? forceNote
      : (((document.getElementById('st-note') || {}).value || '').trim());
    if (action === 'reject' && !note) {
      U.toast('该操作必须填写原因', 'err');
      return;
    }
    busy = true;
    S.monthlySetStatus(runId, action, note).then(function () {
      busy = false;
      U.closeModal();
      U.toast(action === 'publish' ? '月报已发布' : '状态已更新', 'ok');
      loadReport(runId);
      S.monthlyOverview(month).then(function (ov) { overview = ov; App.render(); });
    }).catch(function (e) {
      busy = false;
      var bs = (e.payload && e.payload.blockers) || [];
      U.toast(e.message || '操作失败', 'err');
      if (bs.length) {
        repErr = '发布被阻塞：' + bs.map(function (b) { return b.issue_type; }).join('；');
        App.render();
      }
    });
  }

  function rollbackRun(runId, runNo) {
    if (!runId) return;
    if (!canApprove()) { U.toast('版本回滚需要「月报审核」权限', 'err'); return; }
    U.modal('版本回滚（退回草稿）',
      '<div class="form"><div class="field"><label>回滚原因<span class="req">*</span></label>' +
      '<textarea class="input" id="st-note" rows="3" placeholder="说明为什么需要回滚，例如：发布后发现 11-05 停电处置漏记"></textarea></div></div>' +
      '<div class="hint" style="margin-top:8px">第 ' + esc(runNo) + ' 版将从「已发布」退回「草稿」：审核人与发布时间清空，' +
      '该版本导出重新标注为草稿；已发布的其他版本不受影响。回滚会写入审核轨迹，请填写原因。</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.doRollback(\'' + esc(runId) + '\',' +
      Number(runNo) + ')">确认回滚</button>');
  }

  function doRollback(runId, runNo) {
    var note = (((document.getElementById('st-note') || {}).value || '')).trim();
    if (!note) { U.toast('版本回滚必须填写原因', 'err'); return; }
    busy = true;
    S.monthlySetStatus(runId, 'reopen', note).then(function () {
      busy = false;
      U.closeModal();
      U.toast('第 ' + runNo + ' 版已回滚为草稿', 'ok');
      if (report && report.run && report.run.id === runId) loadReport(runId);
      S.monthlyOverview(month).then(function (ov) { overview = ov; App.render(); });
    }).catch(function (e) {
      busy = false;
      U.toast(e.message || '回滚失败', 'err');
    });
  }

  function exportReport(fmt) {
    if (!report || !report.run) return;
    S.monthlyExport(report.run.id, fmt).then(function (r) {
      U.toast('已下载 ' + ((r && r.name) || fmt), 'ok');
    }).catch(function (e) { U.toast(e.message || '导出失败', 'err'); });
  }

  function metricRowLabel(r) {
    var dim = r.dimension_json || '{}';
    return r.metric_id + '　' + (dim === '{}' ? '（无维度）' : dim);
  }

  function metricOptionsHtml(chKey) {
    var rows = ((detail && detail.metrics) || []).slice();
    if (!rows.length) return '';
    if (chKey) {
      var ch = null;
      (report.chapters || []).forEach(function (x) { if (x.key === chKey) ch = x; });
      var ids = (ch && ch.refs) || [];
      if (ids.length) {
        rows = rows.filter(function (r) { return ids.indexOf(r.metric_id) >= 0; });
      }
    }
    return rows.map(function (r) {
      return '<option value="' + esc(r.metric_id + '\u0001' + (r.dimension_json || '{}')) + '">' +
        esc(metricRowLabel(r)) + '</option>';
    }).join('');
  }

  function pickAdjust(chKey) {
    if (!report || !report.run) return;
    var runId = report.run.id;
    if (!detail || detailRun !== runId) {
      detailLoading = true;
      App.render();
      S.monthlyReportDetail(runId).then(function (res) {
        detailLoading = false;
        detail = res.detail || res || null;
        detailRun = runId;
        App.render();
        openAdjustForm(chKey);
      }).catch(function (e) {
        detailLoading = false;
        U.toast(e.message || '读取指标快照失败', 'err');
        App.render();
      });
      return;
    }
    openAdjustForm(chKey);
  }

  function openAdjustForm(chKey) {
    var opts = metricOptionsHtml(chKey);
    if (!opts) { U.toast('本版快照没有可选指标，请先重新生成月报', 'err'); return; }
    U.modal('新增指标调整',
      '<div class="form">' +
      '<div class="field"><label>指标与维度<span class="req">*</span></label>' +
      '<select class="input" id="aj-sel">' + opts + '</select></div>' +
      '<div class="field"><label>方式</label><select class="input" id="aj-mode">' +
      '<option value="replace">替换生效值</option><option value="fill_missing">仅填补缺失值</option></select></div>' +
      '<div class="field"><label>调整后值（JSON）<span class="req">*</span></label>' +
      '<textarea class="input" id="aj-after" rows="3" placeholder=\'{"count": 12}\'></textarea></div>' +
      '<div class="field"><label>原因<span class="req">*</span></label>' +
      '<textarea class="input" id="aj-reason" rows="2"></textarea></div>' +
      '<div class="field"><label>依据 / 计算公式</label>' +
      '<input class="input" id="aj-basis" placeholder="例如：资产盘点表 11 月版"></div>' +
      '</div><div class="hint" style="margin-top:8px">只能选择本版快照里真实存在的指标维度；' +
      '调整不覆盖原始值，审核通过后在重新生成时生效。</div>',
      '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
      '<button class="btn btn-primary" onclick="Views.monthly.doAdjust()">提交调整</button>');
  }

  function doAdjust() {
    var sel = ((document.getElementById('aj-sel') || {}).value || '');
    var parts = sel.split('\u0001');
    var metricId = (parts[0] || '').trim();
    var dimension;
    try { dimension = JSON.parse(parts[1] || '{}'); } catch (e) { U.toast('维度解析失败', 'err'); return; }
    var val = function (id) { return ((document.getElementById(id) || {}).value || '').trim(); };
    var after;
    try { after = JSON.parse(val('aj-after') || 'null'); } catch (e) { U.toast('调整后值需为 JSON', 'err'); return; }
    if (after === null) { U.toast('请填写调整后值', 'err'); return; }
    if (!val('aj-reason')) { U.toast('请填写调整原因', 'err'); return; }
    S.monthlyCreateAdjustment(report.run.id, {
      metric_id: metricId, dimension: dimension, adjustment_mode: val('aj-mode') || 'replace',
      after_value: after, reason: val('aj-reason'), basis: val('aj-basis')
    }).then(function () {
      U.closeModal();
      U.toast('调整已提交，待审核', 'ok');
      loadReport(report.run.id);
    }).catch(function (e) { U.toast(e.message || '提交失败', 'err'); });
  }

  function reviewAdjust(id, action) {
    if (action === 'reject') {
      U.modal('驳回指标调整',
        '<div class="form"><div class="field"><label>驳回原因<span class="req">*</span></label>' +
        '<textarea class="input" id="aj-note" rows="3"></textarea></div></div>',
        '<button class="btn btn-ghost" onclick="UI.closeModal()">取消</button>' +
        '<button class="btn btn-primary" onclick="Views.monthly.doReviewAdjust(\'' + esc(id) + '\',\'reject\')">确认驳回</button>');
      return;
    }
    doReviewAdjust(id, action);
  }

  function doReviewAdjust(id, action) {
    var note = ((document.getElementById('aj-note') || {}).value || '').trim();
    S.monthlyReviewAdjustment(id, action, note).then(function () {
      U.closeModal();
      U.toast(action === 'confirm' ? '调整已批准，重新生成后生效' : '调整已驳回', 'ok');
      loadReport(report ? report.run.id : '');
    }).catch(function (e) { U.toast(e.message || '审核失败', 'err'); });
  }

  function reportListHtml() {
    var runs = (overview && overview.runs) || [];
    if (!runs.length) {
      return '<div class="card"><div class="empty">本月还没有运行版本。' +
        (canGenerate() ? '点击「生成新版月报」创建第一版。' : '需「月报生成」权限才能创建。') + '</div></div>';
    }
    var currentPub = '';
    runs.forEach(function (r) { if (!currentPub && r.status === 'published') currentPub = r.id; });
    var rows = runs.map(function (r) {
      return '<tr' + (report && report.run && report.run.id === r.id ? ' style="background:var(--bg)"' : '') + '>' +
        '<td><a href="javascript:Views.monthly.loadReport(\'' + esc(r.id) + '\')">' + esc(r.id) + '</a></td>' +
        '<td>第 ' + esc(r.run_no) + ' 版</td>' +
        '<td>' + tag(RUN_STATUS, r.status) +
          (r.id === currentPub ? ' <span class="tag tag-green">当前发布</span>' : '') + '</td>' +
        '<td>' + esc(r.generated_at || '—') + '</td>' +
        '<td>' + esc(r.generated_by || '—') + '</td>' +
        '<td style="font-size:12px;color:var(--sub)">' + esc(r.approved_by ? r.approved_by + ' · ' + (r.approved_at || '') : '—') + '</td>' +
        '<td>' + ((r.status === 'published' && canApprove())
          ? '<button class="btn btn-ghost btn-sm" ' + (busy ? 'disabled' : '') +
            ' onclick="Views.monthly.rollbackRun(\'' + esc(r.id) + '\',' + Number(r.run_no) + ')">回滚为草稿</button>'
          : '—') + '</td>' +
        '</tr>';
    }).join('');
    return '<div class="card"><div class="card-title">运行版本</div>' +
      '<div class="table-scroll"><table class="data-table"><thead><tr><th>版本</th><th>序号</th>' +
      '<th>状态</th><th>生成时间</th><th>生成人</th><th>审核人/时间</th><th>操作</th></tr></thead><tbody>' +
      rows + '</tbody></table></div>' +
      '<div class="hint" style="margin-top:6px">「当前发布」为本月序号最大（最新）的已发布版本；' +
      '版本回滚会把所选版本从「已发布」退回「草稿」并写入审核轨迹，已发布的其他版本不受影响。</div></div>';
  }

  function reportActionsHtml() {
    if (!report || !report.run) return '';
    var st = report.run.status;
    var btns = [];
    if (canGenerate()) {
      btns.push('<button class="btn btn-ghost btn-sm" onclick="Views.monthly.generateReport()"' +
        (generating ? ' disabled' : '') + '>' + U.icon('refresh') + (generating ? '生成中…' : '生成新版月报') + '</button>');
    }
    if (canApprove()) {
      if (st === 'draft' || st === 'rejected') {
        btns.push('<button class="btn btn-primary btn-sm" onclick="Views.monthly.setStatus(\'submit\')" ' +
          (busy ? 'disabled' : '') + '>提交审核</button>');
      }
      if (st === 'submitted') {
        btns.push('<button class="btn btn-primary btn-sm" onclick="Views.monthly.setStatus(\'publish\')" ' +
          (busy ? 'disabled' : '') + '>审核通过并发布</button>' +
          '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.setStatus(\'reject\')">驳回</button>');
      }
      if (st === 'published') {
        btns.push('<button class="btn btn-ghost btn-sm" onclick="Views.monthly.rollbackRun(\'' +
          esc(report.run.id) + '\',' + Number(report.run.run_no) + ')">版本回滚</button>');
      }
      if (st === 'rejected') {
        btns.push('<button class="btn btn-ghost btn-sm" onclick="Views.monthly.setStatus(\'reopen\')">退回草稿</button>');
      }
    }
    if (canExport()) {
      btns.push('<button class="btn btn-primary btn-sm" onclick="Views.monthly.exportReport(\'pdf\')">导出 PDF</button>' +
        '<button class="btn btn-primary btn-sm" onclick="Views.monthly.exportReport(\'docx\')">导出 Word</button>' +
        '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.exportReport(\'md\')">导出 Markdown</button>' +
        '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.exportReport(\'html\')">导出 HTML</button>' +
        '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.exportReport(\'csv\')">导出指标 CSV</button>' +
        '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.exportReport(\'evidence\')">导出证据包</button>');
    }
    return '<div class="head-actions" style="display:flex;gap:8px;flex-wrap:wrap;margin:10px 0">' +
      (btns.length ? btns.join('') : '<span class="hint">当前账号无生成/审核/导出权限，只能查看</span>') + '</div>';
  }

  function reportMetaHtml() {
    var q = report.quality || {};
    var qr = QUALITY[q.status] || ['未判定', 'tag-gray'];
    var lines = [
      '统计月份：' + report.month,
      '运行版本：' + report.run.id + '（第 ' + report.run.run_no + ' 版）',
      '生成时间：' + num(report.run.generated_at) + '　生成人：' + num(report.run.generated_by),
      '数据截止：' + num(report.run.cutoff_at),
      '指标口径：' + report.caliberVersion + '　模板：' + report.templateVersion + '　公式：' + report.formulaVersion,
      '审核状态：' + ((RUN_STATUS[report.status] || [report.status])[0]) +
        (report.run.approved_by ? '　审核人/时间：' + report.run.approved_by + ' / ' + num(report.run.approved_at) : ''),
      '指标条数：' + report.metricCount + '　章节文字：' + (report.narrativeStatus === 'reviewed' ? '已审核' : '草稿待审')
    ];
    var html = '<div class="card"><div style="display:flex;justify-content:space-between;align-items:center">' +
      '<div class="card-title" style="margin:0">正式月报 · ' + esc(report.month) + '</div>' +
      '<span class="tag ' + qr[1] + '">' + qr[0] + '</span></div>' +
      '<div style="margin-top:8px;font-size:12px;color:var(--sub);line-height:1.9">' +
      lines.map(function (l) { return '<div>' + esc(l) + '</div>'; }).join('') + '</div></div>';
    if ((q.blockers || []).length) {
      html += '<div class="card"><div class="alert err"><b>发布阻塞项（' + q.blockers.length + '）</b>' +
        q.blockers.map(function (b) {
          return '<div style="margin-top:4px">· [' + esc(b.issue_type) + '] ' + esc(b.detail) + '</div>';
        }).join('') + '</div></div>';
    }
    if ((q.warnings || []).length) {
      html += '<div class="card"><div class="alert warn"><b>需注意（' + q.warnings.length + '）</b>' +
        q.warnings.map(function (b) {
          return '<div style="margin-top:4px">· [' + esc(b.issue_type) + '] ' + esc(b.detail) + '</div>';
        }).join('') + '</div></div>';
    }
    return html;
  }

  function chapterHtml(ch) {
    var items = (ch.items || []).map(function (it) {
      var refs = (it.refs || []).map(function (r) { return r.metric_id; }).filter(function (v, i, a) { return a.indexOf(v) === i; });
      return '<li><b>' + esc(it.label) + '</b>：' + esc(it.value) +
        (refs.length ? ' <span class="hint">引用 ' + esc(refs.join('、')) + '</span>' : '') +
        (it.note ? '<div class="hint">' + esc(it.note) + '</div>' : '') + '</li>';
    }).join('');
    var tables = (ch.tables || []).map(function (tb) {
      var head = (tb.columns || []).map(function (cn) { return '<th>' + esc(cn) + '</th>'; }).join('');
      var body = (tb.rows || []).map(function (row) {
        return '<tr>' + row.map(function (cell) {
          return '<td>' + esc(cell === null || cell === undefined ? '—' : cell) + '</td>';
        }).join('') + '</tr>';
      }).join('');
      return '<div style="margin-top:12px"><div class="card-title" style="font-size:13px">' +
        esc(tb.title) + '</div>' +
        (body ? '<div class="table-scroll"><table class="data-table"><thead><tr>' + head +
          '</tr></thead><tbody>' + body + '</tbody></table></div>'
          : '<div class="hint">本月无符合条件的记录。</div>') +
        (tb.note ? '<div class="hint" style="margin-top:4px">' + esc(tb.note) + '</div>' : '') + '</div>';
    }).join('');
    var narrs = (ch.narratives || []).map(function (n) {
      return '<div style="border:1px dashed var(--line);border-radius:6px;padding:10px 12px;margin-top:10px">' +
        '<div style="white-space:pre-wrap">' + esc(n.content) + '</div>' +
        '<div class="hint" style="margin-top:6px">' + esc(citationText(n.citations)) +
        '　生成角色：' + esc(n.sectionKey) + '</div>' +
        '</div>';
    }).join('');
    var adjBtn = canEdit()
      ? '<button class="btn btn-ghost btn-sm" ' + (detailLoading ? 'disabled' : '') +
        ' onclick="Views.monthly.pickAdjust(\'' + esc(ch.key) + '\')">' +
        (detailLoading ? '读取指标快照…' : '对本章指标提调整') + '</button>'
      : '';
    return '<div class="card"><div style="display:flex;justify-content:space-between;align-items:center">' +
      '<div class="card-title">' + esc(ch.title) + '</div>' + adjBtn + '</div>' +
      (items ? '<ul style="margin:0;padding-left:18px;line-height:1.9">' + items + '</ul>' : '') +
      tables + narrs + '</div>';
  }

  function reportHtml() {
    if (repLoading || generating) {
      return '<div class="card"><div class="empty">正在读取/生成运行版本快照…</div></div>';
    }
    if (repErr) return '<div class="card"><div class="alert err">' + esc(repErr) + '</div></div>';
    if (!report) return reportListHtml();
    var adjusts = report.adjustments || [];
    var adjHtml = adjusts.length
      ? '<div class="card"><div class="card-title">人工补充与调整</div>' +
        '<div class="table-scroll"><table class="data-table"><thead><tr><th>指标</th><th>维度</th>' +
        '<th>方式</th><th>原始值</th><th>调整值</th><th>原因</th><th>依据</th><th>审核</th>' +
        '<th>本版</th><th>操作</th>' +
        '</tr></thead><tbody>' + adjusts.map(function (a) {
          return '<tr><td>' + esc(a.metric_id) + '</td>' +
            '<td style="font-size:12px">' + esc(a.dimension_json) + '</td>' +
            '<td>' + esc(a.adjustment_mode) + '</td>' +
            '<td style="font-size:12px">' + esc(a.before_json) + '</td>' +
            '<td style="font-size:12px">' + esc(a.after_json) + '</td>' +
            '<td>' + esc(a.reason) + '</td>' +
            '<td style="font-size:12px">' + esc(a.basis || a.formula || '—') + '</td>' +
            '<td>' + tag(ADJ_STATUS, a.review_status) + '</td>' +
            '<td>' + (a.applied ? '本版生效' : '未生效') + '</td>' +
            '<td>' + (a.review_status === 'pending' && canApprove()
              ? '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.reviewAdjust(\'' + esc(a.id) + '\',\'confirm\')">' +
                '批准</button> <button class="btn btn-ghost btn-sm" onclick="Views.monthly.reviewAdjust(\'' +
                esc(a.id) + '\',\'reject\')">驳回</button>' : '—') + '</td></tr>';
        }).join('') + '</tbody></table></div></div>'
      : '';
    return reportMetaHtml() + reportActionsHtml() +
      (report.chapters || []).map(chapterHtml).join('') + adjHtml + reportListHtml();
  }


  function render() {
    initMonth();
    var p = pending();
    var total = p.work + p.materials + p.assets + p.events;
    var actions = (canGenerate()
      ? '<button class="btn btn-primary btn-sm" onclick="Views.monthly.generateReport()">' +
        U.icon('refresh') + '生成新版月报</button>' : '') +
      (canEdit()
        ? '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addMaterial()">' + U.icon('plus') + '新增耗材</button>' +
          '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addAsset()">' + U.icon('plus') + '新增关键设备更换</button>' +
          '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addEvent()">' + U.icon('plus') + '新增专项事件</button>' +
          '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.addCalendar()">' + U.icon('calendar') + '配置工作日历</button>'
        : '<span class="hint">录入需「月报人工补充」权限</span>');

    var head = '<div class="page-head"><div><div class="page-title">月报工作台</div>' +
      '<div class="page-sub">数据完整性概览、待审核队列、人工补充录入，以及正式月报的生成、审核发布与导出</div></div>' +
      '<div class="head-actions">' + actions +
      '<button class="btn btn-ghost btn-sm" onclick="Views.monthly.reload()">' + U.icon('refresh') + '刷新</button>' +
      '</div></div>';

    var toolbar = '<div class="card"><div class="toolbar" style="padding:0;box-shadow:none;margin-bottom:0;gap:8px;flex-wrap:wrap">' +
      '<span class="hint">月份</span>' +
      '<input type="month" class="inp sm" id="m-month" value="' + esc(month) + '" onchange="Views.monthly.setMonth(this.value)">' +
      (overview ? '<span class="hint">口径 ' + esc(overview.caliberVersion) + '</span>' : '') +
      '</div></div>';

    var tabs = '<div class="tabs">' +
      '<button class="' + (tab === 'overview' ? 'on' : '') + '" onclick="Views.monthly.setTab(\'overview\')">数据完整性</button>' +
      '<button class="' + (tab === 'review' ? 'on' : '') + '" onclick="Views.monthly.setTab(\'review\')">待审核<span class="n">' + total + '</span></button>' +
      '<button class="' + (tab === 'records' ? 'on' : '') + '" onclick="Views.monthly.setTab(\'records\')">人工补充记录</button>' +
      '<button class="' + (tab === 'report' ? 'on' : '') + '" onclick="Views.monthly.setTab(\'report\')">正式月报</button>' +
      '</div>';

    var body;
    if (loading) body = '<div class="card"><div class="empty">加载中…</div></div>';
    else if (errMsg) body = '<div class="card"><div class="alert err">' + esc(errMsg) + '</div></div>';
    else if (!overview) body = '<div class="card"><div class="empty">暂无数据</div></div>';
    else if (tab === 'report') body = reportHtml();
    else body = tab === 'review' ? reviewHtml() : (tab === 'records' ? recordsHtml() : overviewHtml());

    return head + toolbar + tabs + body;
  }

  function afterRender() {
    if (loaded) return;
    loaded = true;
    load();
  }

  window.Views = window.Views || {};
  window.Views.monthly = {
    render: render, afterRender: afterRender,
    reload: reload, setMonth: setMonth, setTab: setTab,
    review: review, confirmReject: confirmReject,
    runMigration: runMigration,
    addMaterial: addMaterial, saveMaterial: saveMaterial,
    addAsset: addAsset, saveAsset: saveAsset,
    addEvent: addEvent, saveEvent: saveEvent, addSession: addSession, addItem: addItem,
    addCalendar: addCalendar, saveCalendar: saveCalendar,
    generateReport: generateReport, doGenerate: doGenerate, loadReport: loadReport,
    setStatus: setStatus, doSetStatus: doSetStatus, exportReport: exportReport,
    rollbackRun: rollbackRun, doRollback: doRollback,
    pickAdjust: pickAdjust, doAdjust: doAdjust,
    reviewAdjust: reviewAdjust, doReviewAdjust: doReviewAdjust
  };
})();
