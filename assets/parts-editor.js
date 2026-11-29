/* 配件明细共用组件（四需求④）
 * 5 个录入入口共用：每日工作日志新增/批量、单条日志录入、再次填写结果、运维导入。
 * IIFE → window.PartsEditor；内联 onclick 请用全局名，新增函数必须导出。
 */
(function () {
  'use strict';
  var S = window.Store, U = window.UI;

  function esc(v) { return S.esc(String(v == null ? '' : v)); }

  function catalog() {
    var st = S.getState() || {};
    return (((st.settings || {}).partCatalog) || []).filter(function (p) {
      return p && p.name && p.active !== false;
    });
  }

  function rowHtml(p, id) {
    return '<div class="pe-row" style="display:grid;grid-template-columns:1fr 88px 88px 52px;gap:6px;margin-bottom:6px;align-items:center">' +
      '<input class="inp pe-name" list="' + esc(id) + '-list" placeholder="配件名称（可选字典/手输）" value="' + esc(p.name) + '" onchange="PartsEditor.pickName(this)">' +
      '<input class="inp pe-qty" type="number" min="1" step="1" placeholder="数量" value="' + esc(p.qty == null ? '' : p.qty) + '">' +
      '<input class="inp pe-unit" maxlength="10" placeholder="单位" value="' + esc(p.unit) + '">' +
      '<button type="button" class="btn btn-ghost btn-sm" onclick="PartsEditor.del(this)">删除</button>' +
      '</div>';
  }

  /** 返回可直接插入表单的 HTML。id 必须在本页唯一。 */
  function render(id, items) {
    var list = (items || []).slice(0, 20);
    return '<div class="parts-editor" id="' + esc(id) + '">' +
      '<div class="pe-rows">' + list.map(function (p) { return rowHtml(p, id); }).join('') + '</div>' +
      '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
      '<button type="button" class="btn btn-ghost btn-sm" onclick="PartsEditor.add(\'' + esc(id) + '\')">＋ 添加配件</button>' +
      '<span class="hint" style="font-size:11px;color:var(--faint)">最多 20 种；数量为正整数；字典外名称会标注「未登记配件」，不会拦截保存</span>' +
      '</div>' +
      '<datalist id="' + esc(id) + '-list">' + catalog().map(function (p) {
        return '<option value="' + esc(p.name) + '"></option>';
      }).join('') + '</datalist>' +
      '</div>';
  }

  function add(id) {
    var box = document.getElementById(id);
    if (!box) return;
    var rows = box.querySelector('.pe-rows');
    if (!rows) return;
    if (rows.querySelectorAll('.pe-row').length >= 20) {
      if (U) U.toast('单条记录最多登记 20 种配件', 'warn');
      return;
    }
    rows.insertAdjacentHTML('beforeend', rowHtml({}, id));
  }

  function del(btn) {
    var r = btn.closest ? btn.closest('.pe-row') : btn.parentNode;
    if (r && r.parentNode) r.parentNode.removeChild(r);
  }

  /** 选中字典项时自动带入默认单位（用户手填的单位优先，不覆盖）。 */
  function pickName(input) {
    var row = input.parentNode;
    var unit = row && row.querySelector('.pe-unit');
    if (!unit || unit.value) return;
    var v = String(input.value || '').trim();
    var hit = catalog().filter(function (p) { return p.name === v; })[0];
    if (hit) unit.value = hit.unit || '';
  }

  /** 读取表单明细；空行自动忽略，数量交给服务端统一校验。 */
  function read(id) {
    var box = document.getElementById(id);
    if (!box) return [];
    var out = [];
    Array.prototype.forEach.call(box.querySelectorAll('.pe-row'), function (r) {
      var name = String(((r.querySelector('.pe-name') || {}).value || '')).trim();
      var qty = String(((r.querySelector('.pe-qty') || {}).value || '')).trim();
      var unit = String(((r.querySelector('.pe-unit') || {}).value || '')).trim();
      if (!name && !qty) return;
      out.push({ name: name, qty: qty, unit: unit });
    });
    return out;
  }

  /** 结构化 → 文本镜像（与服务端 _parts_text 口径一致）。 */
  function toText(items) {
    return (items || []).map(function (p) {
      return String(p.name || '') + ' ×' + (p.qty || 0) + (p.unit || '');
    }).join('、');
  }

  function summary(items) {
    var qty = 0, count = 0;
    (items || []).forEach(function (p) {
      var v = parseInt(p.qty, 10);
      if (v > 0) { qty += v; count++; }
    });
    return { count: count, qty: qty };
  }

  window.PartsEditor = {
    render: render, add: add, del: del, read: read,
    toText: toText, summary: summary, pickName: pickName, catalog: catalog
  };
})();
