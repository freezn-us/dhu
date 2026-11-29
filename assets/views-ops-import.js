(function () {
  'use strict';
  var S = window.Store, U = window.UI;
  var preview = null, currentWb = null, lastResult = null;
  var importing = false;
  var opts = { skipUnfinishedPatrol: false };

  var HEADER_MAP = {
    '标题': 'title', '日期': 'createdAt', '教学楼': 'building', '区域': 'area',
    '教室编号': 'room', '对象': 'device', '故障类型': 'fault', '分类': 'category',
    '状态': 'status', '优先级': 'urgency', '时段': 'periodText', '现象描述': 'desc',
    '处理措施': 'action', '处理人': 'handler', '耗时分钟': 'duration',
    '责任人': 'owner', '配件名称': 'partName', '配件数量': 'partQty',
    '配件单位': 'partUnit', '备注': 'remark', '录入人': 'creator'
  };
  var STATUS_MAP = {
    '已完成': 'closed', '已记录': 'closed', '已结单': 'closed',
    '处理中': 'processing', '待处理': 'new', '未完成': 'new', '待填报': 'new'
  };
  var BUILDING_MAP = { '第一教学楼': '一教', '第二教学楼': '二教', '第三教学楼': '三教', '第四教学楼': '四教' };

  function text(v) { return String(v == null ? '' : v).trim(); }
  function normalizeHeader(v) { return text(v).replace(/^\uFEFF/, '').replace(/[\s*（）()_]/g, ''); }
  function unique(list) {
    var seen = {};
    return list.filter(function (x) { if (!x || seen[x]) return false; seen[x] = true; return true; });
  }
  function people(raw) {
    return unique(text(raw).split(/[，,、;；\s]+/).map(function (x) { return x.trim(); }).filter(Boolean));
  }
  function warn(result, line, msg) { result.warnings.push({ line: line, msg: msg }); }

  function defaultTime(periodText) {
    if (/晚间/.test(periodText)) return { h: 20, m: 30 };
    if (/午后/.test(periodText)) return { h: 13, m: 30 };
    if (/课前/.test(periodText)) return { h: 7, m: 30 };
    return { h: 9, m: 0 };
  }

  function parseDate(value, periodText, result, line) {
    var y, m, d, h, min, inferred = false;
    if (value instanceof Date && !isNaN(value.getTime())) {
      return { value: S.isoLocal(value), inferred: false };
    }
    if (typeof value === 'number' && isFinite(value)) {
      var excel = new Date(Math.round((value - 25569) * 86400000));
      y = excel.getUTCFullYear(); m = excel.getUTCMonth() + 1; d = excel.getUTCDate();
      h = excel.getUTCHours(); min = excel.getUTCMinutes();
    } else {
      var s = text(value).replace(/[年月]/g, '-').replace(/日/g, ' ').replace(/\//g, '-');
      var match = s.match(/(\d{4})[-.](\d{1,2})[-.](\d{1,2})(?:[ T](\d{1,2}):(\d{1,2}))?/);
      if (!match) {
        result.errors.push({ line: line, msg: '日期无法识别：' + (s || '空') });
        return null;
      }
      y = +match[1]; m = +match[2]; d = +match[3]; h = +(match[4] || 0); min = +(match[5] || 0);
      inferred = !match[4];
    }
    if (inferred) {
      var dt = defaultTime(periodText); h = dt.h; min = dt.m;
      warn(result, line, '日期仅精确到日，按「' + (periodText || '课中') + '」推定为 ' + S.pad(h) + ':' + S.pad(min));
    }
    var local = new Date(y, m - 1, d, h, min);
    if (local.getFullYear() !== y || local.getMonth() !== m - 1 || local.getDate() !== d) {
      result.errors.push({ line: line, msg: '日期不是有效日历日期' });
      return null;
    }
    return { value: S.isoLocal(local), inferred: inferred };
  }

  function normalizeRoom(raw, result, line) {
    var room = text(raw);
    if (!room) {
      warn(result, line, '教室编号为空，已保留为空并导入');
      return { room: room, changed: false };
    }
    if (/^\d{4}$/.test(room) && room !== '0000') return { room: room, changed: false };
    var runs = room.match(/\d+/g) || [];
    var candidates = unique(runs.filter(function (x) { return /^\d{4}$/.test(x) && x !== '0000'; }));
    if (candidates.length === 1 && candidates[0] !== room) {
      warn(result, line, '教室「' + room + '」已提取唯一四位编号「' + candidates[0] + '」，原值保留在备注');
      return { room: candidates[0], changed: true };
    }
    warn(result, line, '教室编号「' + room + '」非标准四位编号，已保留原文，未自动猜测');
    return { room: room, changed: false };
  }

  function locateHeader(ws) {
    var aoa = window.XLSX.utils.sheet_to_json(ws, { header: 1, defval: '', raw: true });
    for (var i = 0; i < Math.min(8, aoa.length); i++) {
      var mapped = (aoa[i] || []).map(normalizeHeader);
      if (mapped.indexOf('日期') >= 0 && mapped.indexOf('故障类型') >= 0 && mapped.indexOf('现象描述') >= 0) {
        return { aoa: aoa, headerIndex: i, headers: mapped };
      }
    }
    throw new Error('“运维记录”工作表缺少日期、故障类型或现象描述表头');
  }

  function genNo(createdAt, usedSeq) {
    var dk = S.fmtDate(createdAt).replace(/-/g, '');
    var base = S.nextNo(S.fmtDate(createdAt));
    var seq = parseInt(base.slice(base.lastIndexOf('-') + 1), 10) || 1;
    if (usedSeq[dk]) seq = Math.max(seq, usedSeq[dk] + 1);
    usedSeq[dk] = seq;
    return 'WL-' + dk + '-' + S.pad(seq);
  }

  function parseWorkbook(wb) {
    if (!wb || !wb.Sheets || !wb.Sheets['运维记录']) {
      throw new Error('未找到“运维记录”工作表，请使用原始“运维工作台全量导出”.xlsx 文件');
    }
    var located = locateHeader(wb.Sheets['运维记录']);
    var aoa = located.aoa;
    if (aoa.length - located.headerIndex - 1 > 20000) throw new Error('单次最多导入 20000 行，请拆分文件');
    var columns = {};
    located.headers.forEach(function (h, i) { if (HEADER_MAP[h]) columns[HEADER_MAP[h]] = i; });
    var result = {
      ok: [], samples: [], errors: [], warnings: [], skippedUnfinished: 0,
      otherSheets: wb.SheetNames.filter(function (n) { return n !== '运维记录'; }),
      detected: 'ops-workbench'
    };
    var st = S.getState();
    var faultNames = (st.settings.faultTypes || []).map(function (f) { return f.name; });
    var engNames = (st.settings.engineers || []).map(function (e) { return e.name; });
    var unknownFaults = {}, unknownPeople = {}, usedSeq = {};

    for (var ri = located.headerIndex + 1; ri < aoa.length; ri++) {
      var row = aoa[ri] || [];
      if (!row.some(function (v) { return text(v) !== ''; })) continue;
      var line = ri + 1;
      function cell(key) { return columns[key] == null ? '' : row[columns[key]]; }
      var title = text(cell('title'));
      var periodText = text(cell('periodText'));
      var statusRaw = text(cell('status'));
      var isPatrol = /^(课前巡检|午后巡检|晚间巡检)$/.test(title);
      if (opts.skipUnfinishedPatrol && isPatrol && statusRaw === '未完成') {
        result.skippedUnfinished++;
        continue;
      }
      var parsedDate = parseDate(cell('createdAt'), periodText, result, line);
      if (!parsedDate) continue;
      var createdAt = parsedDate.value;
      var desc = text(cell('desc')) || title;
      if (!desc) {
        result.errors.push({ line: line, msg: '现象描述和标题均为空' });
        continue;
      }
      var roomInfo = normalizeRoom(cell('room'), result, line);
      var faultRaw = text(cell('fault')) || '服务类';
      var fault = faultRaw === '正常' ? '服务类' : faultRaw;
      var canonical = faultNames.filter(function (n) { return n === fault; })[0] ||
        faultNames.filter(function (n) { return n.indexOf(fault) >= 0 || fault.indexOf(n) >= 0; })[0];
      if (canonical) fault = canonical;
      else if (faultNames.length) unknownFaults[fault] = (unknownFaults[fault] || 0) + 1;

      var handlers = people(cell('handler')), owners = people(cell('owner'));
      var allPeople = unique(handlers.concat(owners));
      allPeople.forEach(function (name) {
        if (engNames.indexOf(name) < 0) unknownPeople[name] = (unknownPeople[name] || 0) + 1;
      });
      var assignee = allPeople[0] || '';
      var helpers = allPeople.slice(1).join('，');
      var status = STATUS_MAP[statusRaw] || 'new';
      if (!STATUS_MAP[statusRaw]) warn(result, line, '状态「' + (statusRaw || '空') + '」未识别，按待填报导入');
      var urgencyRaw = text(cell('urgency'));
      var urgency = urgencyRaw === '高' || urgencyRaw === '紧急' ? '紧急' : urgencyRaw === '低' ? '低' : '常规';
      var periodKey = /晚/.test(periodText) ? 'ev' : /午后|下午/.test(periodText) ? 'pm' :
        /课前|上午/.test(periodText) ? 'am' : S.periodOf(createdAt);
      var duration = parseFloat(text(cell('duration')));
      if (!isFinite(duration) || duration < 0) duration = 0;
      var area = text(cell('area')), sourceBuilding = text(cell('building'));
      var creator = text(cell('creator'));
      var remarks = [];
      if (text(cell('remark'))) remarks.push(text(cell('remark')));
      if (text(cell('category'))) remarks.push('来源分类：' + text(cell('category')));
      if (periodText) remarks.push('原时段：' + periodText);
      if (sourceBuilding || area) remarks.push('来源位置：' + [sourceBuilding, area].filter(Boolean).join(' / '));
      if (urgencyRaw) remarks.push('原优先级：' + urgencyRaw);
      if (roomInfo.changed) remarks.push('原教室编号：' + text(cell('room')));
      if (text(cell('owner'))) remarks.push('原责任人：' + text(cell('owner')));
      if (creator) remarks.push('录入人：' + creator);
      if (parsedDate.inferred) remarks.push('原日期仅精确到日，时间按原时段推定');
      var partName = text(cell('partName')), partQty = text(cell('partQty'));
      var partUnit = text(cell('partUnit'));
      // 需求④：模板原有两列升级为结构化明细（单条），同时保留 parts 文本镜像
      var partItems = [];
      if (partName) {
        var pq = parseInt(partQty, 10);
        partItems.push({ name: partName, qty: (pq > 0 ? pq : 1), unit: partUnit });
      }
      var no = genNo(createdAt, usedSeq);
      var t = {
        no: no, createdAt: createdAt, caller: '运维工作台', phone: '',
        room: roomInfo.room, building: BUILDING_MAP[sourceBuilding] || S.buildingOf(roomInfo.room),
        device: text(cell('device')), devices: text(cell('device')),
        fault: fault, symptom: '', desc: desc, summary: desc, detail: '',
        urgency: urgency, status: status, period: periodKey, stage: '',
        logType: isPatrol ? 'patrol' : 'repair', source: '运维工作台导入',
        createdBy: creator, assignee: assignee, helpers: helpers,
        assignedAt: '', acceptedAt: '', arrivedAt: '', action: text(cell('action')),
        parts: partName ? partName + (partQty ? ' × ' + partQty : '') : '',
        partsItems: partItems,
        solved: status === 'closed' ? true : status === 'new' ? false : null,
        resolvedAt: '', durationMin: duration, callback: status === 'closed' ? '未回访（运维工作台导入）' : '',
        satisfaction: 0, closedAt: '', remark: remarks.join('；'),
        timeline: [{ at: createdAt, text: '运维工作台导入：运维记录第 ' + line + ' 行', by: creator || '系统导入', type: 'create' }]
      };
      result.ok.push(t);
      result.samples.push({ line: line, ticket: t });
    }
    Object.keys(unknownFaults).forEach(function (name) {
      warn(result, 0, '故障类型「' + name + '」不在当前字典，已保留原文（' + unknownFaults[name] + ' 条），未修改基础配置');
    });
    Object.keys(unknownPeople).forEach(function (name) {
      warn(result, 0, '人员「' + name + '」不在工程师名单，已保留原文（' + unknownPeople[name] + ' 条），未自动新增人员');
    });
    return result;
  }

  function previewHtml() {
    if (!preview) return '';
    var p = preview;
    var duplicates = p.duplicates || 0;
    var canImport = Math.max(0, p.ok.length - duplicates);
    // 需求④：统计本次导入的配件明细与字典外名称
    var partRows = 0, partCustom = 0;
    var catNames = ((S.getState().settings || {}).partCatalog || [])
      .filter(function (x) { return x && x.active !== false; })
      .map(function (x) { return x.name; });
    (p.ok || []).forEach(function (t) {
      (t.partsItems || []).forEach(function (it) {
        partRows++;
        if (catNames.indexOf(it.name) < 0) partCustom++;
      });
    });
    var html = '<div class="alert ' + (canImport ? 'ok' : duplicates ? 'warn' : 'err') + '">' +
      '<b>' + U.esc(p.fileName) + '</b>：可导入 <b>' + p.ok.length + '</b> 条' +
      (duplicates ? ' · 系统已有重复 <b>' + duplicates + '</b> 条（将跳过）' : '') +
      (p.errors.length ? ' · 失败 <b>' + p.errors.length + '</b> 条' : '') +
      (p.warnings.length ? ' · 提醒 <b>' + p.warnings.length + '</b> 项' : '') +
      (p.skippedUnfinished ? ' · 跳过未完成巡检 <b>' + p.skippedUnfinished + '</b> 条' : '') +
      (partRows ? ' · 配件明细 <b>' + partRows + '</b> 条（未登记名称 <b>' + partCustom + '</b> 条）' : '') + '</div>';
    html += '<div class="alert warn" style="margin-top:6px">仅导入“运维记录”；已识别并跳过 ' +
      U.esc(p.otherSheets.join('、') || '无其他工作表') + '，不会把操作审计混入工作日志。异常值保留原文并提醒，不自动修改教室、人员或故障字典。</div>';
    if (p.errors.length) {
      html += '<div class="alert err" style="max-height:150px;overflow:auto;margin-top:6px"><b>未导入行：</b><br>' +
        p.errors.slice(0, 15).map(function (e) { return '第 ' + e.line + ' 行：' + U.esc(e.msg); }).join('<br>') +
        (p.errors.length > 15 ? '<br>… 另有 ' + (p.errors.length - 15) + ' 行' : '') + '</div>';
    }
    if (p.warnings.length) {
      html += '<div class="alert warn" style="max-height:180px;overflow:auto;margin-top:6px"><b>导入提醒：</b><br>' +
        p.warnings.slice(0, 15).map(function (w) { return (w.line ? '第 ' + w.line + ' 行：' : '') + U.esc(w.msg); }).join('<br>') +
        (p.warnings.length > 15 ? '<br>… 另有 ' + (p.warnings.length - 15) + ' 项，仍可按原值导入' : '') + '</div>';
    }
    if (p.ok.length) {
      html += '<div class="preview-table" style="margin-top:8px"><table><thead><tr><th>源行</th><th>日志编号</th><th>时间</th><th>教室</th><th>故障类型</th><th>现象</th><th>状态</th><th>处理人</th><th>配件</th></tr></thead><tbody>' +
        p.samples.slice(0, 8).map(function (item) {
          var t = item.ticket;
          return '<tr><td>' + item.line + '</td><td class="t-no">' + U.esc(t.no) + '</td><td class="mono">' + U.esc(S.fmtFull(t.createdAt)) + '</td><td>' + U.esc(t.room || '—') + '</td><td>' + U.esc(t.fault) + '</td><td>' + U.esc(t.desc) + '</td><td>' + U.esc((S.STATUS[t.status] || {}).label || t.status) + '</td><td>' + U.esc(t.assignee || '—') + '</td><td>' + U.esc(t.parts || '—') + '</td></tr>';
        }).join('') + '</tbody></table></div>';
    }
    html += '<div style="display:flex;gap:8px;margin-top:10px">' +
      (canImport && !importing ? '<button class="btn btn-primary btn-sm" id="ops-confirm-import" onclick="Views.opsImport.confirmImport()">确认导入 ' + canImport + ' 条</button>' : '') +
      (!importing ? '<button class="btn btn-ghost btn-sm" onclick="Views.opsImport.cancelPreview()">取消</button>' : '<span class="hint">正在保存，请勿关闭页面…</span>') + '</div>';
    return html;
  }

  function resultHtml() {
    if (!lastResult) return '';
    var r = lastResult;
    return '<div class="card" style="margin-top:16px"><div class="card-head"><h3>最近导入结果</h3></div>' +
      '<div class="alert ' + (r.saveFailed ? 'err' : 'ok') + '">' + U.esc(r.fileName) + '：新增 <b>' + r.added + '</b> 条，跳过重复 <b>' + r.duplicates + '</b> 条。' +
      (r.saveFailed ? '服务器保存失败，数据仍在待保存队列，请重试保存，不要重复上传。' : '已同步到日志数据库。') + '</div>' +
      (r.saveFailed && !importing ? '<button class="btn btn-primary btn-sm" onclick="Views.opsImport.retrySave()">重试保存</button>' : '') + '</div>';
  }

  function render() {
    return '<div class="page-head"><div><div class="page-title">运维工作台一次性导入</div>' +
      '<div class="page-sub">独立隐藏工具 · 仅管理员访问 · 不显示在系统菜单</div></div></div>' +
      '<div class="card"><div class="card-head"><h3>' + U.icon('upload') + '上传运维工作台全量导出文件</h3><span class="more">XLSX</span></div>' +
      '<div class="dropzone" id="ops-dropzone" onclick="document.getElementById(\'ops-import-file\').click()" ondragover="Views.opsImport.dragOver(event)" ondragleave="Views.opsImport.dragLeave(event)" ondrop="Views.opsImport.dropFile(event)">' +
      U.icon('upload', 36) + '<b>点击选择，或把原始 .xlsx 拖到这里</b><span>无需预处理；保留“运维记录 / 操作日志 / 变更历史”工作表及原始表头，文件不超过 10MB</span></div>' +
      '<input type="file" id="ops-import-file" class="hidden" accept=".xlsx" onchange="Views.opsImport.pickFile(event)">' +
      '<label style="display:flex;align-items:center;gap:6px;cursor:pointer;margin-top:12px;font-size:12px">' +
      '<input type="checkbox" ' + (opts.skipUnfinishedPatrol ? 'checked' : '') + ' onchange="Views.opsImport.setSkipUnfinished(this.checked)">跳过未完成的自动巡检（默认保留全部记录）</label>' +
      '<div class="hint" style="margin-top:8px">上传后仅解析预览，点击“确认导入”才写库；重复日志自动跳过。请勿在保存过程中关闭页面。</div>' +
      '<div id="ops-import-result" style="margin-top:14px">' + previewHtml() + '</div></div>' + resultHtml();
  }

  function refresh() { if (window.currentRoute === 'ops-import') window.App.render(); }
  function parseCurrent(fileName) {
    preview = parseWorkbook(currentWb);
    preview.fileName = fileName;
    preview.duplicates = S.dupeCount(preview.ok);
    lastResult = null;
    refresh();
  }
  function readFile(file) {
    if (!/\.xlsx$/i.test(file.name)) { U.toast('仅支持原始 .xlsx 文件', 'err'); return; }
    if (file.size > 10 * 1024 * 1024) { U.toast('文件超过 10MB，请拆分后再导入', 'err'); return; }
    if (!U.hasXLSX()) {
      U.ensureXLSX().then(function () { readFile(file); }, function () {});
      return;
    }
    var reader = new FileReader();
    reader.onload = function (e) {
      try {
        currentWb = window.XLSX.read(new Uint8Array(e.target.result), { type: 'array', cellDates: true });
        parseCurrent(file.name);
        U.toast(preview.ok.length ? '解析完成，可导入 ' + preview.ok.length + ' 条' : '没有可导入的数据', preview.ok.length ? 'ok' : 'err');
      } catch (err) {
        console.error(err);
        currentWb = null; preview = null; refresh();
        U.toast('文件解析失败：' + err.message, 'err');
      }
    };
    reader.readAsArrayBuffer(file);
  }
  function pickFile(e) {
    var file = e.target.files && e.target.files[0];
    if (file) readFile(file);
    e.target.value = '';
  }
  function dropFile(e) {
    e.preventDefault();
    document.getElementById('ops-dropzone').classList.remove('drag');
    var file = e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) readFile(file);
  }
  function dragOver(e) { e.preventDefault(); document.getElementById('ops-dropzone').classList.add('drag'); }
  function dragLeave(e) { document.getElementById('ops-dropzone').classList.remove('drag'); }
  function cancelPreview() { preview = null; currentWb = null; refresh(); }

  function finishSave(r, fileName) {
    if (!S.isStorageOK()) { saveFailed(r, fileName, new Error(S.lastError() || '服务器保存失败')); return; }
    importing = false;
    lastResult = { fileName: fileName, added: r.added, duplicates: r.duplicates, saveFailed: false };
    refresh();
    U.toast('导入完成：新增 ' + r.added + ' 条，跳过重复 ' + r.duplicates + ' 条', r.added ? 'ok' : 'err');
  }
  function saveFailed(r, fileName, err) {
    importing = false;
    lastResult = { fileName: fileName, added: r.added, duplicates: r.duplicates, saveFailed: true };
    refresh();
    U.toast('保存失败：' + ((err && err.message) || S.lastError() || '请重试保存'), 'err');
  }
  function confirmImport() {
    if (!preview || !preview.ok.length || importing) return;
    var tickets = preview.ok.slice(), fileName = preview.fileName;
    importing = true; refresh();
    var r;
    try {
      r = S.commitImport(tickets);
      preview = null; currentWb = null;
      Promise.resolve(S.flushSave()).then(function () { finishSave(r, fileName); }, function (err) { saveFailed(r, fileName, err); });
    } catch (err) {
      importing = false;
      saveFailed(r || { added: 0, duplicates: 0 }, fileName, err);
    }
  }
  function retrySave() {
    if (!lastResult || !lastResult.saveFailed || importing) return;
    importing = true; refresh();
    var r = { added: lastResult.added, duplicates: lastResult.duplicates }, fileName = lastResult.fileName;
    try {
      S.retrySave();
      Promise.resolve(S.flushSave()).then(function () { finishSave(r, fileName); }, function (err) { saveFailed(r, fileName, err); });
    } catch (err) { saveFailed(r, fileName, err); }
  }

  window.Views = window.Views || {};
  var api = {
    render: render, parseWorkbook: parseWorkbook,
    pickFile: pickFile, dropFile: dropFile, dragOver: dragOver, dragLeave: dragLeave,
    confirmImport: confirmImport, cancelPreview: cancelPreview, retrySave: retrySave,
    setSkipUnfinished: function (value) {
      opts.skipUnfinishedPatrol = !!value;
      if (currentWb && preview) parseCurrent(preview.fileName);
    }
  };
  window.Views['ops-import'] = api;
  window.Views.opsImport = api;
})();
