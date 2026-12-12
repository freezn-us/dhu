# -*- coding: utf-8 -*-
"""正式月报快照读取、章节组装与文字生成（指标规格表 §6、§7）。

正式月报、看板、证据包一律读取同一 run_id 的 report_metrics 快照，
不再回到业务表重新查询，避免三套数字。

正文只输出统计与分析：每章给汇总、构成、占比、集中度与分析结论；
逐日、逐条、逐地点、逐批次等明细由 build_detail 提供，只进入证据包。
"""
import calendar
import datetime
import json
import re

from monthly_metrics import (EVENT_TYPE_LABEL, FORMULA_VERSION, KIND_LABEL, SITE_LABEL, _eff, _pj)
from monthly_report import SITE_TYPES

REF_RE = re.compile(r'(TCH|OPS|MAT|SPC|DQ|CLM)-[0-9]{3}')

REVIEW_LABEL = {'pending': '待审核', 'approved': '已批准', 'rejected': '已驳回'}


def load_snapshot(c, run_id):
    rows = []
    for r in c.execute('SELECT * FROM report_metrics WHERE run_id=? ORDER BY metric_id',
                       (run_id,)).fetchall():
        d = dict(r)
        rows.append({'metric_id': d['metric_id'], 'dimension': _pj(d['dimension_json'], {}) or {},
                     'raw': _pj(d['raw_value_json']), 'effective': _pj(d['effective_value_json']),
                     'unit': d['unit'], 'data_status': d['data_status'],
                     'quality_status': d['quality_status'], 'coverage': _pj(d['coverage_json'], {}) or {},
                     'source_refs': _pj(d['source_refs_json'], []) or [],
                     'adjustment_refs': _pj(d['adjustment_refs_json'], []) or [],
                     'flags': _pj(d['quality_flags_json'], []) or [], 'id': d['id']})
    return rows


def ref(metric_id, **dim):
    return {'metric_id': metric_id, 'dimension': dim}


# ---------- 数值展示 ----------

def num(v, dash='—'):
    if v is None or v == '':
        return dash
    if isinstance(v, float) and float(v).is_integer():
        v = int(v)
    if isinstance(v, int):
        return '{:,}'.format(v)
    return str(v)


def pct(part, whole, digits=1):
    """占比展示：分母缺失或为 0 时显示「—」，不按 0 解读。"""
    if part is None or not whole:
        return '—'
    return '%.*f%%' % (digits, float(part) / float(whole) * 100)


def val(rows, metric_id, default=None, **dim):
    v = _eff(rows, metric_id, **dim)
    return default if v is None else v


def pick(rows, metric_id, **dim):
    for r in rows:
        if r['metric_id'] != metric_id:
            continue
        if all(str(r['dimension'].get(k, '')) == str(v) for k, v in dim.items()):
            return r
    return None


def status_label(row):
    if row is None:
        return '未计算'
    return {'complete': '完整', 'partial': '部分', 'missing': '缺失', 'manual': '人工确认',
            'not_applicable': '不适用'}.get(row['data_status'], row['data_status'] or '')


def quality_label(row):
    if row is None:
        return '—'
    return {'ready': '可用', 'warning': '注意', 'blocked': '阻塞'}.get(
        row['quality_status'], row['quality_status'] or '')


def item(label, value, refs=None, note=None):
    return {'label': label, 'value': value, 'refs': list(refs or []), 'note': note}


def table(title, columns, rows, refs=None, note=None):
    return {'title': title, 'columns': list(columns), 'rows': [list(r) for r in rows],
            'refs': list(refs or []), 'note': note}


def _site_val(rows, metric_id, key, site='all', default=None):
    v = val(rows, metric_id, site_type=site)
    if isinstance(v, dict):
        return v.get(key, default)
    return default


def _rows_of(rows, metric_id, **dim):
    out = []
    for r in rows:
        if r['metric_id'] != metric_id:
            continue
        if all(str(r['dimension'].get(k, '')) == str(v) for k, v in dim.items()):
            out.append(r)
    return out


# ---------- 六.2 文字生成：数字一律取自快照 ----------

def build_narratives(rows, month):
    """生成七个章节的分析文字草稿，全部由快照数值模板化拼装，不做任何重新查询。"""
    out = []
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    ops1 = val(rows, 'OPS-001', site_type='all') or {}
    ops2 = val(rows, 'OPS-002', site_type='all') or {}
    ops3 = val(rows, 'OPS-003', site_type='all') or {}
    ops5 = val(rows, 'OPS-005', site_type='all') or {}
    ops6 = val(rows, 'OPS-006', site_type='all') or {}
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    clm4 = val(rows, 'CLM-004', scope='global') or {}
    missing = tch4.get('missing_days') or 0
    coverage_note = ('排课数据覆盖 %s/%s 天，缺失 %s 天（缺失日期按缺失计，不计为 0 课时）'
                     % (tch4.get('covered_days'), tch4.get('expected_days'), missing)
                     if missing else
                     '排课数据已覆盖全月 %s 天' % tch4.get('expected_days'))

    def add(section, agent, text, refs):
        out.append({'section_key': section, 'agent_key': agent, 'content': text,
                    'citations': refs})

    if tch1.get('count'):
        add('ch1.summary', 'management-summary-agent',
            '%s 月共记录巡检班次 %s 班次、维修及服务 %s 起、系统更新 %s 项；'
            '已导入排课数据支撑教学 %s 课时（多媒体 %s、机房 %s、其他区域 %s）。%s。'
            % (month, num(ops3.get('shifts')), num(ops5.get('count')), num(ops6.get('count')),
               num(tch1.get('count')), num(_site_val(rows, 'TCH-001', 'count', 'media')),
               num(_site_val(rows, 'TCH-001', 'count', 'lab')),
               num(_site_val(rows, 'TCH-001', 'count', 'unallocated')), coverage_note),
            [ref('TCH-001', site_type='all'), ref('OPS-003', site_type='all'),
             ref('OPS-005', site_type='all'), ref('OPS-006', site_type='all'),
             ref('TCH-004', scope='global')])
    else:
        add('ch1.summary', 'management-summary-agent',
            '%s 月未查询到有效排课占用数据，本月报暂不输出教学课时结论。%s'
            % (month, coverage_note),
            [ref('TCH-001', site_type='all'), ref('TCH-004', scope='global')])

    add('ch1.value', 'management-summary-agent',
        '价值结论（严格证据模式）：' + '；'.join(clm4.get('allowed') or ['暂无可证据化表述']) + '。'
        + (' 禁止使用的表述：' + '、'.join(clm4.get('forbidden') or []) + '。')
        if clm4.get('forbidden') else '',
        [ref('CLM-004', scope='global'), ref('DQ-004', scope='global')])

    top_site = _top_site(rows)
    top_text = ('课时结构上占比最高的区域为 %s。' % top_site
                if top_site != '无有效课时数据'
                else '本月无有效课时数据，暂不比较区域占比。')
    add('ch2.metrics', 'report-composer-agent',
        ('本月实际工作 %s 天（预期 %s）；巡检 %s 班次、维修及服务 %s 起、系统更新 %s 项，'
         '考试保障 %s 场次（%s 个事件），关键设备更换 %s 件，耗材合计%s。%s')
        % (num(ops1.get('days')),
           ('%s 天（缺失 %s 天）' % (ops2.get('expected_days'), ops2.get('missing_days'))
            if ops2.get('calendar_configured') else '未配置预期工作日历'),
           num(ops3.get('shifts')), num(ops5.get('count')), num(ops6.get('count')),
           num(spc1.get('sessions')), num(spc1.get('events')), num(mat4.get('events')),
           ('可合并为 %s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                                   mat3.get('report_unit')) if mat3.get('combinable')
            else '不可合并（报表单位不统一，按单位分别列出）'),
           top_text),
        [ref('OPS-001', site_type='all'), ref('OPS-002', site_type='all'),
         ref('OPS-003', site_type='all'), ref('OPS-005', site_type='all'),
         ref('SPC-001', scope='sessions'), ref('MAT-003-MERGED', scope='global'),
         ref('MAT-004', scope='global', unit='ALL'), ref('TCH-001', site_type='all')])

    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    avg_imported = val(rows, 'TCH-007', basis='imported') or {}
    tch8 = val(rows, 'TCH-008', site_type='all') or {}
    add('ch3.teaching', 'teaching-support-agent',
        '本月保障教学 %s 课时，其中课 %s、借 %s、考 %s；%s %s 课时（%s）；'
        '已导入日期日均 %s 课时；有课教室 %s 间 / 已导入教室 %s 间。%s'
        % (num(tch1.get('count')),
           num((val(rows, 'TCH-002', kind='课', site_type='all') or {}).get('count')),
           num((val(rows, 'TCH-002', kind='借', site_type='all') or {}).get('count')),
           num((val(rows, 'TCH-002', kind='考', site_type='all') or {}).get('count')),
           peak.get('label') or '单日峰值', num(peak.get('value')), peak.get('date') or '无有效日期',
           num(avg_imported.get('value')), num(tch8.get('used_rooms')),
           num(tch8.get('available_rooms')), coverage_note),
        [ref('TCH-001', site_type='all'), ref('TCH-002', site_type='all'),
         ref('TCH-006'), ref('TCH-007', basis='imported'), ref('TCH-008', site_type='all'),
         ref('TCH-004', scope='global')])

    media = val(rows, 'OPS-005', site_type='media') or {}
    lab = val(rows, 'OPS-005', site_type='lab') or {}
    top = _rows_of(rows, 'OPS-009')
    add('ch4.repair', 'repair-analysis-agent',
        '维修及服务共 %s 起（多媒体 %s、机房 %s、其他区域 %s），其中系统/软件/网络更新 %s 项，'
        '更新计数包含在维修及服务之内。故障类型分布只对多媒体记录统计，占比最高的为 %s。'
        '典型问题由系统按出现次数、涉及教室数、停机时长和最近日期自动推荐，本月候选 %s 条，'
        '均待人工确认后才会作为正式表述。'
        % (num(ops5.get('count')), num(media.get('count')), num(lab.get('count')),
           num(_site_val(rows, 'OPS-005', 'count', 'unallocated')), num(ops6.get('count')),
           _top_fault(rows), num(len(top))),
        [ref('OPS-005', site_type='all'), ref('OPS-006', site_type='all'), ref('OPS-007'),
         ref('OPS-009')])

    ops11 = val(rows, 'OPS-011', scope='global') or {}
    fields = ops11.get('fields') or {}
    tea = fields.get('teaching_interrupted') or {}
    add('ch4.impact', 'repair-analysis-agent',
        '影响字段：本月 %s 条有效工作记录中，已填写教学中断的 %s 条（其中中断 %s 条），'
        '未填写 %s 条；空值一律单独统计，不作为「无中断」。'
        % (num(ops11.get('records')), num(tea.get('known')), num(tea.get('yes')),
           num(tea.get('unknown'))),
        [ref('OPS-011', scope='global'), ref('CLM-002', scope='global')])

    exact_rows = _rows_of(rows, 'MAT-001')
    est_rows = _rows_of(rows, 'MAT-002')
    add('ch5.assets', 'asset-material-agent',
        '系统/软件/网络更新 %s 项。耗材按名称与单位分别列示：精确记录 %s 项、估算记录 %s 项，'
        '精确值与估算区间不混记；耗材合计%s。关键设备更换 %s 件，与安装项目关键字重叠 %s 件，'
        '重叠项需人工复核归属。采购量、库存量与安装支持数量不计入本章使用量。'
        % (num(ops6.get('count')), num(len([r for r in exact_rows if r['effective']])),
           num(len([r for r in est_rows if r['effective']])),
           ('可合并为 %s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                                   mat3.get('report_unit')) if mat3.get('combinable')
           else '因报表单位不统一不可合并'),
           num(mat4.get('events')), num(mat4.get('overlapInstallItem'))),
        [ref('OPS-006', site_type='all'), ref('MAT-001'), ref('MAT-002'),
         ref('MAT-003-MERGED', scope='global'), ref('MAT-004', scope='global', unit='ALL')])

    spc2 = [r for r in _rows_of(rows, 'SPC-002') if r['effective']]
    spc5 = val(rows, 'SPC-005', scope='events') or {}
    spc6 = val(rows, 'SPC-006', scope='events') or {}
    spc7 = val(rows, 'SPC-007', scope='events') or {}
    add('ch6.special', 'special-project-agent',
        '专项工作分别统计、互不相加：考试保障 %s 场次（%s 个事件）；安装配合数量 %s；'
        '专项维护 %s 个事件；环境与网络专项 %s 个事件 / %s 个地点；工具建设 %s 个事件；'
        '第三方测试与配合 %s 个事件。'
        % (num(spc1.get('sessions')), num(spc1.get('events')),
           ('；'.join('%s %s' % (num((r['effective'] or {}).get('quantity')),
                                r['dimension'].get('unit')) for r in spc2) if spc2 else '无已确认数量'),
           num(spc4.get('events')), num(spc5.get('events')), num(spc5.get('locations')),
           num(spc6.get('events')), num(spc7.get('events'))),
        [ref('SPC-001', scope='sessions'), ref('SPC-002'), ref('SPC-004', scope='events'),
         ref('SPC-005', scope='events'), ref('SPC-006', scope='events'),
         ref('SPC-007', scope='events')])

    dq1 = val(rows, 'DQ-001', scope='global') or {}
    dq2 = val(rows, 'DQ-002', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    add('ch7.quality', 'data-quality-agent',
        '来源覆盖 %s/%s；排课覆盖 %s/%s 天。重复记录 %s 条、待审核工作记录 %s 条、'
        '排课冲突单元 %s 个、未处理解析问题 %s 条，全部保留并计入统计。'
        '对账规则 %s 条，未通过：%s。本月人工调整 %s 条（待审核 %s 条）。'
        % (num(dq1.get('available')), num(dq1.get('required')),
           num(tch4.get('covered_days')), num(tch4.get('expected_days')),
           num(dq2.get('duplicateRecords')),
           num(dq2.get('pendingRecords')), num(dq2.get('conflictUnits')),
           num(dq2.get('openParseIssues')), num(dq5.get('total')),
           ('无' if not dq5.get('failed') else '、'.join(dq5.get('failed'))),
           num((dq6.get('approved') or 0) + (dq6.get('pending') or 0)),
           num(dq6.get('pending'))),
        [ref('DQ-001', scope='global'), ref('DQ-002', scope='global'),
         ref('TCH-004', scope='global'), ref('DQ-005', scope='summary'),
         ref('DQ-006', scope='global')])
    return out


def _top_fault(rows):
    best = None
    for r in rows:
        if r['metric_id'] != 'OPS-007' or r['dimension'].get('fault_group') == 'UNCLASSIFIED':
            continue
        e = r['effective'] or {}
        if best is None or (e.get('count') or 0) > (best[1].get('count') or 0):
            best = (r['dimension'].get('fault_group'), e)
    if not best:
        return '无多媒体故障记录'
    return '%s（%s 次，占多媒体维修 %s%%）' % (best[1].get('name'), num(best[1].get('count')),
                                          round((best[1].get('ratio') or 0) * 100, 1))


def _top_site(rows):
    total = (val(rows, 'TCH-001', site_type='all') or {}).get('count')
    best = None
    for site in SITE_TYPES:
        v = (val(rows, 'TCH-001', site_type=site) or {}).get('count')
        if v is None:
            continue
        if best is None or v > best[1]:
            best = (site, v)
    if not best or not total:
        return '无有效课时数据'
    return '%s %s 课时（%s）' % (SITE_LABEL[best[0]], num(best[1]), pct(best[1], total))


# ---------- 七章文档 ----------

CH_TITLES = (
    ('ch1', '一、工作概述'),
    ('ch2', '二、关键运维指标'),
    ('ch3', '三、教学保障课时分析'),
    ('ch4', '四、维修与故障处理'),
    ('ch5', '五、系统软件与耗材设备保障'),
    ('ch6', '六、专项工作说明'),
    ('ch7', '七、统计说明'),
)


def _load_issues(c, run_id):
    return [dict(r) for r in c.execute(
        'SELECT * FROM report_issues WHERE run_id=? ORDER BY severity, issue_type', (run_id,))]


def _load_sources(c, run_id):
    return [dict(r) for r in c.execute(
        'SELECT * FROM report_sources WHERE run_id=? ORDER BY source_type', (run_id,))]


def _load_adjustments(c, run_id, month):
    adjustments = [dict(r) for r in c.execute(
        'SELECT a.* FROM report_adjustments a JOIN report_runs rr ON rr.id = a.run_id '
        'WHERE a.run_id=? OR (rr.month=? AND a.review_status=\'approved\') '
        'ORDER BY a.created_at', (run_id, month))]
    applied_ids = set()
    for r in c.execute('SELECT adjustment_refs_json FROM report_metrics WHERE run_id=?', (run_id,)):
        applied_ids.update(_pj(r['adjustment_refs_json'], []) or [])
    for a in adjustments:
        a['applied'] = a['id'] in applied_ids
    return adjustments


def build_document(conn, run_id):
    c = conn.cursor()
    run = c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone()
    if not run:
        return None
    run = dict(run)
    rows = load_snapshot(c, run_id)
    issues = _load_issues(c, run_id)
    narratives = [dict(r) for r in c.execute(
        'SELECT * FROM report_narratives WHERE run_id=? ORDER BY section_key', (run_id,))]
    adjustments = _load_adjustments(c, run_id, run['month'])
    approvals = [dict(r) for r in c.execute(
        'SELECT * FROM report_approvals WHERE run_id=? ORDER BY acted_at', (run_id,))]
    blockers = [i for i in issues if str(i.get('severity')) == 'blocker'
                and str(i.get('status')) == 'open']
    warnings = [i for i in issues if str(i.get('severity')) == 'warning'
                and str(i.get('status')) == 'open']

    month = run['month']
    nav = dict((key, (row.get('content') if row else ''))
               for key, row in ((n['section_key'], n) for n in narratives))
    cite = dict((n['section_key'], _pj(n['citations_json'], []) or []) for n in narratives)

    chapters = [
        _ch1(rows, month, nav, cite),
        _ch2(rows, month, nav, cite),
        _ch3(rows, month, nav, cite),
        _ch4(rows, month, nav, cite),
        _ch5(rows, month, nav, cite),
        _ch6(rows, month, nav, cite),
        _ch7(rows, month, nav, cite, run),
    ]
    return {'run': run, 'month': month, 'status': run['status'],
            'caliberVersion': run['caliber_version'], 'templateVersion': run['template_version'],
            'formulaVersion': FORMULA_VERSION,
            'quality': {'status': 'blocked' if blockers else ('warning' if warnings else 'ready'),
                        'blockers': blockers, 'warnings': warnings[:40]},
            'metricCount': len(rows), 'approvals': approvals,
            'narrativeStatus': 'draft' if any(n['status'] == 'draft' for n in narratives)
            else 'reviewed',
            'chapters': chapters, 'adjustments': adjustments,
            'publication': _publication(rows, month, run, nav)}


def build_detail(conn, run_id):
    """明细附表：逐日、逐条、逐地点、逐批次与稽核过程，只进入证据包。"""
    c = conn.cursor()
    run = c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone()
    if not run:
        return None
    run = dict(run)
    rows = load_snapshot(c, run_id)
    issues = _load_issues(c, run_id)
    sources = _load_sources(c, run_id)
    adjustments = _load_adjustments(c, run_id, run['month'])
    dq3 = val(rows, 'DQ-003', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    tables = [
        _t_region_detail(rows),
        _t_daily(rows),
        _t_kind(rows),
        _t_weekly_table(rows),
        _t_candidates(rows),
        _t_material_detail(rows),
        _t_material_units(rows),
        _t_assets(rows),
        _t_install_detail(rows),
        _t_install_summary(rows),
        _t_exam_sessions(rows),
        _t_quality(rows),
        _t_impact(rows),
        _t_sources(sources),
        _t_issues(issues, dq3),
        _t_reconcile(rows, dq5),
        _t_adjustments(adjustments, dq6),
    ]
    return {'run': run, 'month': run['month'], 'tables': tables}


def _refs(citations):
    return sorted(set(m.group(0) for m in REF_RE.finditer(json.dumps(
        citations or [], ensure_ascii=False))))


def _chapter(key, items, tables, narratives):
    return {'key': key, 'title': dict(CH_TITLES)[key], 'items': items, 'tables': tables,
            'narratives': narratives, 'refs': sorted(set(
                r['metric_id'] for it in items for r in (it.get('refs') or [])) |
                set(r['metric_id'] for t in tables for r in (t.get('refs') or [])))}


def _narrs(nav, cite, key):
    pairs = []
    for sec_key in sorted(nav):
        if sec_key == key or sec_key.startswith(key + '.'):
            if nav[sec_key]:
                pairs.append({'sectionKey': sec_key, 'content': nav[sec_key],
                              'citations': cite.get(sec_key) or []})
    return pairs


def _ch1(rows, month, nav, cite):
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    ops3 = val(rows, 'OPS-003', site_type='all') or {}
    ops5 = val(rows, 'OPS-005', site_type='all') or {}
    ops6 = val(rows, 'OPS-006', site_type='all') or {}
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc2 = [r for r in _rows_of(rows, 'SPC-002') if r['effective']]
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    clm = [val(rows, m, scope='global') or {} for m in ('CLM-001', 'CLM-002', 'CLM-003', 'CLM-004')]
    tch_missing = (pick(rows, 'TCH-001', site_type='all') or {}).get('data_status') == 'missing'
    items = [
        item('统计周期', '%s-01 ~ %s（自然月 %s 天）' % (
            month, month + '-' + str(tch4.get('expected_days') or ''), tch4.get('expected_days')),
             [ref('TCH-004', scope='global')]),
        item('教学保障',
             ('—（排课数据未导入，不按 0 课时计）'
              if tch_missing or not tch4.get('imported_days')
              else '支撑教学 %s 课时（多媒体 %s / 机房 %s / 其他区域 %s）' % (
                  num(tch1.get('count')), num(_site_val(rows, 'TCH-001', 'count', 'media')),
                  num(_site_val(rows, 'TCH-001', 'count', 'lab')),
                  num(_site_val(rows, 'TCH-001', 'count', 'unallocated')))),
             [ref('TCH-001', site_type='all')]),
        item('运维投入', '巡检 %s 班次；维修及服务 %s 起；系统/软件/网络更新 %s 项（更新含在维修内）' % (
            num(ops3.get('shifts')), num(ops5.get('count')), num(ops6.get('count'))),
             [ref('OPS-003', site_type='all'), ref('OPS-005', site_type='all'),
              ref('OPS-006', site_type='all')]),
        item('设备保障', '耗材合计：%s；关键设备更换 %s 件；安装配合 %s' % (
            ('%s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                           mat3.get('report_unit'))) if mat3.get('combinable') else '不可合并（按单位分列）',
            num(mat4.get('events')),
            ('；'.join('%s %s' % (num((r['effective'] or {}).get('quantity')),
                                  r['dimension'].get('unit')) for r in spc2) if spc2 else '无已确认数量')),
             [ref('MAT-003-MERGED', scope='global'), ref('MAT-004', scope='global', unit='ALL'),
              ref('SPC-002')]),
        item('专项保障', '考试保障 %s 场次 / %s 个事件；专项维护 %s 个事件（场次、事件数、数量分别统计）' % (
            num(spc1.get('sessions')), num(spc1.get('events')), num(spc4.get('events'))),
             [ref('SPC-001', scope='sessions'), ref('SPC-004', scope='events')]),
    ]
    value_items = [item('价值结论 %d' % (i + 1), (clm[i].get('statement') or '；'.join(
        clm[i].get('allowed') or ['暂无可证据化表述'])) if i < 3 else
        '；'.join(clm[i].get('allowed') or ['暂无可证据化表述']),
        [ref('CLM-00%d' % (i + 1), scope='global')],
        ('禁止表述：' + '、'.join(clm[i].get('forbidden') or [])) if clm[i].get('forbidden') else None)
        for i in range(4)]
    return _chapter('ch1', items + value_items, [], _narrs(nav, cite, 'ch1'))


def _ch2(rows, month, nav, cite):
    core = [
        ('保障教学课时', 'TCH-001', 'count', '课时', {'site_type': 'all'}),
        ('实际工作天数', 'OPS-001', 'days', '天', {'site_type': 'all'}),
        ('日常巡检班次', 'OPS-003', 'shifts', '班次', {'site_type': 'all'}),
        ('维修及服务', 'OPS-005', 'count', '起', {'site_type': 'all'}),
        ('系统/软件/网络更新', 'OPS-006', 'count', '项', {'site_type': 'all'}),
        ('考试保障场次', 'SPC-001', 'sessions', '场次', {'scope': 'sessions'}),
        ('关键设备更换', 'MAT-004', 'events', '件', {'scope': 'global', 'unit': 'ALL'}),
    ]
    body = []
    for label, mid, key, unit, dim in core:
        row = pick(rows, mid, **dim)
        v = (row or {}).get('effective') or {}
        body.append([label, num(v.get(key)), unit])
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    body.append(['耗材合计范围',
                 '%s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                               mat3.get('report_unit')) if mat3.get('combinable') else '不可合并',
                 mat3.get('report_unit') or '多单位'])
    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    body.append([peak.get('label') or '单日峰值', num(peak.get('value')), '课时'])
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    if tch1.get('count') and tch4.get('imported_days'):
        body.append(['已导入日期日均课时',
                     num((val(rows, 'TCH-007', basis='imported') or {}).get('value')), '课时/天'])
    else:
        body.append(['全月日均课时', '—（覆盖不完整，不按补 0 计算）', '课时/天'])

    total_hours = tch1.get('count')
    region = []
    for site in list(SITE_TYPES) + ['all']:
        r_tch = val(rows, 'TCH-001', site_type=site) or {}
        r3 = val(rows, 'OPS-003', site_type=site) or {}
        r5 = val(rows, 'OPS-005', site_type=site) or {}
        r6 = val(rows, 'OPS-006', site_type=site) or {}
        r1 = val(rows, 'OPS-001', site_type=site) or {}
        region.append([SITE_LABEL[site], num(r_tch.get('count')),
                       '—' if site == 'all' else pct(r_tch.get('count'), total_hours),
                       num(r3.get('shifts')), num(r5.get('count')), num(r6.get('count')),
                       num(r1.get('days'))])
    tables = [
        table('核心指标表', ['指标', '数值', '单位'], body,
              [ref('TCH-001', site_type='all'), ref('OPS-001', site_type='all')],
              '「—」表示数据缺失或未导入，不按 0 计。'),
        table('区域汇总表', ['区域', '保障课时', '课时占比', '巡检班次', '维修及服务', '系统更新',
                       '实际工作天数'], region,
              [ref('OPS-001'), ref('TCH-001'), ref('OPS-003'), ref('OPS-005'), ref('OPS-006')],
              '工作天数合计为日期并集，不等于各区域相加；课时、巡检、维修、更新可按区域相加，'
              '并保留「其他区域」行以证明未分配值。课时占比 = 区域课时 ÷ 合计课时，均取自同一快照；'
              '预期天数、缺失天数与数据状态见证据包明细。'),
    ]
    return _chapter('ch2', [], tables, _narrs(nav, cite, 'ch2'))


def _ch3(rows, month, nav, cite):
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch3 = val(rows, 'TCH-003', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    tch8 = val(rows, 'TCH-008', site_type='all') or {}
    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    avg = val(rows, 'TCH-007', basis='imported') or {}
    items = [
        item('统计口径', '13 节次；按「教室 × 节次」计 1 课时；类型分为课 / 借 / 考；座位数不计入。',
             [ref('TCH-001', site_type='all')]),
        item('总体情况', '保障教学 %s 课时；已导入 %s 天，确认无课 %s 天，未导入 %s 天' % (
            num(tch1.get('count')), tch4.get('imported_days'), tch4.get('confirmed_empty_days'),
            tch4.get('missing_days')), [ref('TCH-001', site_type='all'),
                                        ref('TCH-004', scope='global')]),
        item('峰值与日均', '%s %s 课时（%s）；已导入日期日均 %s 课时' % (
            peak.get('label') or '单日峰值', num(peak.get('value')),
            peak.get('date') or '无有效日期', num(avg.get('value'))),
             [ref('TCH-006'), ref('TCH-007', basis='imported')]),
        item('教室覆盖', '本月有课教室 %s 间 / 已导入教室 %s 间（%s）' % (
            num(tch8.get('used_rooms')), num(tch8.get('available_rooms')),
            pct(tch8.get('used_rooms'), tch8.get('available_rooms'))),
             [ref('TCH-008', site_type='all')]),
        item('分钟口径', '课时分钟数合计 %s（按导入节次时长求和；默认 45 分钟与真实时长无法区分，'
             '涉及 %s 个占用单元）' % (num(tch3.get('minutes')), num(tch3.get('default_slot_minutes'))),
             [ref('TCH-003', site_type='all')]),
    ]

    tables = [
        _t_daily_body(rows),
        _t_kind(rows),
        _t_weekly_table(rows),
    ]
    return _chapter('ch3', items, tables, _narrs(nav, cite, 'ch3'))


def _t_kind(rows):
    kind_total = 0
    for label in list(KIND_LABEL.values()) + ['未标注']:
        kind_total += (val(rows, 'TCH-002', kind=label, site_type='all') or {}).get('count') or 0
    kind_body = []
    for label in list(KIND_LABEL.values()) + ['未标注']:
        v = (val(rows, 'TCH-002', kind=label, site_type='all') or {}).get('count')
        kind_body.append([label, num(v), pct(v, kind_total)])
    return table('课时类型构成', ['类型', '课时', '占比'], kind_body,
                 [ref('TCH-002', site_type='all')],
                 '占比分母为类型合计 %s 课时；「未标注」为排课数据未写明占用类型。' % num(kind_total))


def _t_weekly_table(rows):
    week_body, _week_total = _weekly(rows)
    return table('按周课时分布', ['周次', '日期范围', '课时', '占比', '有数据天数', '缺失天数'],
                 week_body, [ref('TCH-005')],
                 '按自然周（周一至周日）聚合，仅统计本月日期；缺失日期按缺失计，不按 0 课时补齐，'
                 '逐日明细见证据包。')


def _t_daily_body(rows):
    dates = sorted(set(r['dimension'].get('date') for r in _rows_of(rows, 'TCH-005')
                       if r['dimension'].get('date')))
    show_other = any((r['effective'] or {}).get('unallocated') for r in _rows_of(rows, 'TCH-005'))
    columns = ['日期', '多媒体教室', '机房'] + (['其他区域'] if show_other else []) + ['合计']
    body = []
    for d in dates:
        row = pick(rows, 'TCH-005', date=d)
        v = (row or {}).get('effective') or {}
        if (row or {}).get('data_status') in ('missing', 'not_applicable'):
            cells = ['—'] * (len(columns) - 1)
        else:
            cells = [num(v.get('media')), num(v.get('lab'))]
            if show_other:
                cells.append(num(v.get('unallocated')))
            cells.append(num(v.get('total')))
        body.append(['%d月%d日' % (int(d[5:7]), int(d[8:10]))] + cells)
    return table('全月逐日课时', columns, body, [ref('TCH-005')],
                 '「—」表示排课数据未导入（缺失），不计为 0 课时；确认无课的日期按 0 计。')


def _weekly(rows):
    """按自然周聚合逐日课时；缺失日只计数不补 0。"""
    buckets = {}
    for r in _rows_of(rows, 'TCH-005'):
        d = r['dimension'].get('date')
        if not d:
            continue
        try:
            day = datetime.date(int(d[:4]), int(d[5:7]), int(d[8:10]))
        except (TypeError, ValueError):
            continue
        key = day.isocalendar()[:2]
        b = buckets.setdefault(key, {'dates': [], 'hours': 0, 'known': 0, 'missing': 0})
        b['dates'].append(d)
        v = r['effective'] or {}
        if r['data_status'] == 'missing':
            b['missing'] += 1
        elif r['data_status'] == 'not_applicable':
            continue
        else:
            b['known'] += 1
            b['hours'] += v.get('total') or 0
    ordered = sorted(buckets.items(), key=lambda kv: min(kv[1]['dates']))
    total = sum(b['hours'] for _k, b in ordered)
    body = []
    for i, (_key, b) in enumerate(ordered, 1):
        dates = sorted(b['dates'])
        body.append(['第 %d 周' % i, '%s ~ %s' % (dates[0][5:], dates[-1][5:]),
                     num(b['hours']), pct(b['hours'], total), num(b['known']), num(b['missing'])])
    return body, total


def _ch4(rows, month, nav, cite):
    ops5_all = val(rows, 'OPS-005', site_type='all') or {}
    ops6 = val(rows, 'OPS-006', site_type='all') or {}
    items = [
        item('维修及服务总量', '%s 起（多媒体 %s / 机房 %s / 其他区域 %s）' % (
            num(ops5_all.get('count')),
            num(_site_val(rows, 'OPS-005', 'count', 'media')),
            num(_site_val(rows, 'OPS-005', 'count', 'lab')),
            num(_site_val(rows, 'OPS-005', 'count', 'unallocated'))),
             [ref('OPS-005', site_type='all')]),
        item('系统/软件/网络更新', '%s 项，属于维修及服务的子集' % num(ops6.get('count')),
             [ref('OPS-006', site_type='all')]),
        item('故障集中度', '多媒体故障中占比最高的是 %s' % _top_fault(rows),
             [ref('OPS-007', site_type='media')]),
    ]
    fault_rows = [r for r in _rows_of(rows, 'OPS-007')
                  if r['dimension'].get('site_type') == 'media']
    fault_rows.sort(key=lambda r: -(r['effective'] or {}).get('count', 0))
    fbody = [[(r['effective'] or {}).get('name'), num((r['effective'] or {}).get('count')),
              ('%.1f%%' % (((r['effective'] or {}).get('ratio') or 0) * 100)),
              '未分组，需补充映射' if r['dimension'].get('fault_group') == 'UNCLASSIFIED' else r[
                  'dimension'].get('fault_group')]
             for r in fault_rows]
    media_total = (val(rows, 'OPS-005', site_type='media') or {}).get('count') or 0
    tables = [table('多媒体故障类型分布', ['故障类型', '次数', '占比', '故障组'], fbody,
                    [ref('OPS-007', site_type='media')],
                    '占比分母为多媒体维修及服务总量 %s 起；机房记录不参与该分布。' % num(media_total))]

    groups = {}
    for r in _rows_of(rows, 'OPS-009'):
        e = r['effective'] or {}
        site = r['dimension'].get('site_type')
        key = (site, e.get('fault_group') or '未分组')
        g = groups.setdefault(key, {'cands': 0, 'count': 0, 'latest': ''})
        g['cands'] += 1
        g['count'] += e.get('count') or 0
        g['latest'] = max(g['latest'], str(e.get('latest_date') or ''))
    cbody = []
    for (site, fg), g in sorted(groups.items(), key=lambda kv: -kv[1]['count']):
        site_total = (val(rows, 'OPS-005', site_type=site) or {}).get('count')
        cbody.append([SITE_LABEL.get(site, site), fg, num(g['cands']), num(g['count']),
                      pct(g['count'], site_total), g['latest'] or '—', '待人工确认'])
    tables.append(table('典型问题汇总（自动推荐）',
                        ['区域', '故障组', '候选条数', '合计次数', '占该区域维修', '最近日期',
                         '确认状态'], cbody, [ref('OPS-009')],
                        '候选仅包含同一教室同一故障组出现 2 次及以上的记录，每个区域最多取前 10 条；'
                        '合计次数为候选条目之和，不等于区域维修总量。全部候选均为自动推荐、'
                        '待人工确认；教室级明细见证据包，人工确认或替换不改变 OPS-005 / OPS-007 的数字。'))
    clm3 = val(rows, 'CLM-003', scope='global') or {}
    items.append(item('时效与影响结论', '%s　｜　%s' % (
        (val(rows, 'CLM-001', scope='global') or {}).get('statement', ''),
        clm3.get('allowable', '')),
        [ref('CLM-001', scope='global'), ref('CLM-002', scope='global'),
         ref('OPS-010', scope='global')],
        '禁止表述：' + '、'.join(clm3.get('forbidden') or []) if clm3.get('forbidden') else None))
    return _chapter('ch4', items, tables, _narrs(nav, cite, 'ch4'))


def _ch5(rows, month, nav, cite):
    items = [item('系统/软件/网络更新', '合计 %s 项；多媒体 %s / 机房 %s / 其他区域 %s' % (
        num(_site_val(rows, 'OPS-006', 'count', 'all')),
        num(_site_val(rows, 'OPS-006', 'count', 'media')),
        num(_site_val(rows, 'OPS-006', 'count', 'lab')),
        num(_site_val(rows, 'OPS-006', 'count', 'unallocated'))),
        [ref('OPS-006', site_type='all')])]
    tables = [_t_materials(rows), _t_material_units(rows), _t_assets(rows)]
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    if mat3.get('combinable'):
        items.append(item('耗材合计范围', '%s — %s %s' % (num(mat3.get('total_min')),
                       num(mat3.get('total_max')), mat3.get('report_unit')),
                          [ref('MAT-003-MERGED', scope='global')]))
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    items.append(item('关键设备更换', '已确认 %s 件；待确认候选 %s 件；与安装项目关键字重叠 %s 件' % (
        num(mat4.get('events')), num(mat4.get('pending')), num(mat4.get('overlapInstallItem'))),
        [ref('MAT-004', scope='global', unit='ALL')]))
    items.append(item('明确排除', '采购数量、库存备件、安装支持设备、第三方测试设备不计入耗材与关键设备使用量。',
                      [ref('MAT-004', scope='global', unit='ALL'), ref('SPC-002')]))
    return _chapter('ch5', items, tables, _narrs(nav, cite, 'ch5'))


def _t_materials(rows):
    mbody = []
    for r in sorted((x for x in _rows_of(rows, 'MAT-001') if x['effective']),
                    key=lambda x: -(x['effective'] or {}).get('quantity', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), num(e.get('quantity')), '—',
                      r['dimension'].get('unit')])
    for r in sorted((x for x in _rows_of(rows, 'MAT-002') if x['effective']),
                    key=lambda x: -(x['effective'] or {}).get('quantity_max', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), '—',
                      '%s — %s' % (num(e.get('quantity_min')), num(e.get('quantity_max'))),
                      r['dimension'].get('unit')])
    return table('耗材按名称汇总', ['名称', '精确数量', '估算范围', '单位'], mbody,
                 [ref('MAT-001'), ref('MAT-002')],
                 '精确值与估算区间分列，不把估算写成精确；记录条数与估算依据见证据包明细。')


def _t_material_units(rows):
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    ubody = []
    for r in [x for x in _rows_of(rows, 'MAT-003') if x['effective']]:
        e = r['effective'] or {}
        ubody.append([r['dimension'].get('report_unit'), num(e.get('exact_total')),
                      '%s — %s' % (num(e.get('estimated_min')), num(e.get('estimated_max'))),
                      '%s — %s' % (num(e.get('total_min')), num(e.get('total_max'))),
                      '未配置换算 %s 条' % num(e.get('unconfigured_conversion'))
                      if e.get('unconfigured_conversion') else '换算已配置'])
    return table('耗材按报表单位分组', ['报表单位', '精确合计', '估算区间', '合计范围', '换算状态'],
                 ubody, [ref('MAT-003')],
                 mat3.get('reason') or '单位统一，可给出合计范围。')


def _t_assets(rows):
    abody = []
    for r in _rows_of(rows, 'MAT-005'):
        e = r['effective'] or {}
        abody.append([r['dimension'].get('asset_category'), num(e.get('events')),
                      '；'.join('%s %s' % (num(q), u) for u, q in
                                sorted((e.get('quantity_by_unit') or {}).items()))])
    return table('关键设备更换分类', ['设备类别', '更换事件', '数量（按单位）'], abody,
                 [ref('MAT-005')],
                 '关键设备清单由「关键字字典」维护（15 项）；台账快照不能证明本月发生更换，'
                 '只有已确认的更换记录计入。')


def _ch6(rows, month, nav, cite):
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc2 = [r for r in _rows_of(rows, 'SPC-002') if r['effective']]
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    spc5 = val(rows, 'SPC-005', scope='events') or {}
    spc6 = val(rows, 'SPC-006', scope='events') or {}
    spc7 = val(rows, 'SPC-007', scope='events') or {}

    tables = [_t_install_summary(rows), _t_exam_sessions(rows)]

    items = [
        item('安装配合数量', '；'.join('%s %s' % (num((r['effective'] or {}).get('quantity')),
               r['dimension'].get('unit')) for r in spc2) or '无已确认数量',
             [ref('SPC-002')]),
        item('考试保障', '%s 场次 / %s 个事件；待确认场次 %s、待确认事件 %s' % (
            num(spc1.get('sessions')), num(spc1.get('events')), num(spc1.get('pendingSessions')),
            num(spc1.get('pendingEvents'))), [ref('SPC-001', scope='sessions')]),
        item('专项维护', '%s 个事件（%s）' % (num(spc4.get('events')),
             '、'.join('%s %s' % (EVENT_TYPE_LABEL.get(t, t), n)
                       for t, n in sorted((spc4.get('byType') or {}).items()) if n)),
             [ref('SPC-004', scope='events')]),
        item('环境与网络专项', '%s 个事件 / %s 个地点' % (num(spc5.get('events')),
             num(spc5.get('locations'))), [ref('SPC-005', scope='events')]),
        item('工具建设', '%s 个事件' % num(spc6.get('events')), [ref('SPC-006', scope='events')]),
        item('第三方测试/配合', '%s 个事件' % num(spc7.get('events')),
             [ref('SPC-007', scope='events')]),
        item('计数规则', '场次、事件数、设备数量分别统计，互不相加；'
             '安装配合数量不与关键设备更换重复计数。',
             [ref('DQ-005', rule='R_SPC_UNITS_SEPARATE')]),
    ]
    return _chapter('ch6', items, tables, _narrs(nav, cite, 'ch6'))


def _t_install_summary(rows):
    agg = {}
    for r in _rows_of(rows, 'SPC-003'):
        e = r['effective'] or {}
        if not e:
            continue
        key = (r['dimension'].get('item_name'), e.get('unit') or '')
        a = agg.setdefault(key, {'qty': 0.0, 'locations': 0})
        a['qty'] += float(e.get('quantity') or 0)
        a['locations'] += 1
    ibody = [[name, num(qty), unit or '—', num(a['locations'])]
             for (name, unit), a in sorted(agg.items(), key=lambda kv: -kv[1]['qty'])]
    return table('安装项目汇总', ['设备/项目', '数量', '单位', '涉及地点数'], ibody,
                 [ref('SPC-003')],
                 '按项目与单位汇总；地点级明细见证据包。数量为实际安装并审验通过的数量。')


def _t_exam_sessions(rows):
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    by_building = spc1.get('byBuilding') or {}
    sessions_total = spc1.get('sessions') or 0
    bbody = [[b, num(c), pct(c, sessions_total)]
             for b, c in sorted(by_building.items(), key=lambda kv: -kv[1])]
    return table('考试保障场次分布', ['楼栋', '场次', '占比'], bbody,
                 [ref('SPC-001', scope='sessions')],
                 '场次与事件数并列统计，不与设备数量相加。')


def _ch7(rows, month, nav, cite, run):
    dq1 = val(rows, 'DQ-001', scope='global') or {}
    dq2 = val(rows, 'DQ-002', scope='global') or {}
    dq3 = val(rows, 'DQ-003', scope='global') or {}
    dq4 = val(rows, 'DQ-004', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    dq7 = val(rows, 'DQ-007', scope='global') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    excl = val(rows, 'TCH-001-EXCLUDED', scope='global') or {}
    ops1 = val(rows, 'OPS-001', site_type='all') or {}
    ops2 = val(rows, 'OPS-002', site_type='all') or {}
    items = [
        item('统计周期与截止', '%s；数据截止 %s；生成时间 %s（生成人 %s）' % (
            month, run.get('cutoff_at'), run.get('generated_at'), run.get('generated_by')), []),
        item('口径与版本', '指标口径 %s；模板 %s；公式版本 monthly-formula-v1；'
             '解析器版本 %s；运行版本 %s（第 %s 版，状态 %s）' % (
                 run.get('caliber_version'), run.get('template_version'),
                 run.get('parser_version') or '未记录', run.get('id'), run.get('run_no'),
                 run.get('status')), []),
        item('来源覆盖率', '%s / %s' % (num(dq1.get('available')), num(dq1.get('required'))),
             [ref('DQ-001', scope='global')]),
        item('排课覆盖', '已覆盖 %s / %s 天，缺失 %s 天（缺失日期按缺失计，不计为 0 课时）' % (
            num(tch4.get('covered_days')), num(tch4.get('expected_days')),
            num(tch4.get('missing_days'))), [ref('TCH-004', scope='global')]),
        item('证据完整性', '需证据记录 %s 条，证据完整 %s 条' % (num(dq4.get('requiring')),
             num(dq4.get('complete'))), [ref('DQ-004', scope='global')]),
        item('人工调整', '本月 %s 条（已批准 %s、待审核 %s、未命中指标 %s）；'
             '原始工单、原始排课与原始配件记录均未被修改' % (
                 num((dq6.get('approved') or 0) + (dq6.get('pending') or 0)),
                 num(dq6.get('approved')), num(dq6.get('pending')), num(dq6.get('unmatched'))),
             [ref('DQ-006', scope='global')]),
        item('对账结果', '对账规则 %s 条，通过 %s 条；未通过：%s' % (
            num(dq5.get('total')), num(dq5.get('passed')),
            '无' if not dq5.get('failed') else '、'.join(dq5.get('failed'))),
             [ref('DQ-005', scope='summary')]),
        item('AI 文字状态', '章节文字 %s 段，引用有效 %s 段；审核状态：%s' % (
            num(dq7.get('sections')), num(dq7.get('with_valid_refs')),
            '草稿待审' if not dq7.get('reviewed') else '已审核'), [ref('DQ-007', scope='global')]),
    ]

    tables = [_t_quality(rows), _t_impact(rows)]
    return _chapter('ch7', items, tables, _narrs(nav, cite, 'ch7'))


def _t_quality(rows):
    dq1 = val(rows, 'DQ-001', scope='global') or {}
    dq2 = val(rows, 'DQ-002', scope='global') or {}
    dq3 = val(rows, 'DQ-003', scope='global') or {}
    dq4 = val(rows, 'DQ-004', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    dq7 = val(rows, 'DQ-007', scope='global') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    excl = val(rows, 'TCH-001-EXCLUDED', scope='global') or {}
    ops1 = val(rows, 'OPS-001', site_type='all') or {}
    ops2 = val(rows, 'OPS-002', site_type='all') or {}
    unmapped = '、'.join('%s %s' % (k, v) for k, v in sorted((dq3 or {}).items()) if v) or '无'
    qbody = [
        ['来源覆盖', '%s / %s' % (num(dq1.get('available')), num(dq1.get('required'))),
         '必需来源中本月有数据的数量'],
        ['排课覆盖', '%s / %s 天' % (num(tch4.get('covered_days')), num(tch4.get('expected_days'))),
         '缺失 %s 天，按缺失计' % num(tch4.get('missing_days'))],
        ['工作天数', '%s / %s 天' % (num(ops1.get('days')), num(ops2.get('expected_days')))
         if ops2.get('calendar_configured') else '%s 天' % num(ops1.get('days')),
         '缺失 %s 天' % num(ops2.get('missing_days')) if ops2.get('calendar_configured')
         else '未配置预期工作日历'],
        ['重复工作记录', num(dq2.get('duplicateRecords')), '保留并计数，不静默丢弃'],
        ['待审核工作记录', num(dq2.get('pendingRecords')), '不计入正式班次与维修量'],
        ['排课冲突单元', num(dq2.get('conflictUnits')), '未解决冲突不计入课时'],
        ['课时剔除单元', '版式行 %s、未映射教室 %s、未解决冲突 %s、其他 %s' % (
            num(excl.get('layout')), num(excl.get('unknown_room')), num(excl.get('conflict')),
            num(excl.get('other'))), '保留计数，不静默丢弃'],
        ['未处理解析问题', num(dq2.get('openParseIssues')), '需人工处理后重新生成'],
        ['未分类与未映射', unmapped, '需人工确认或作为限制条件'],
        ['证据完整性', '%s / %s' % (num(dq4.get('complete')), num(dq4.get('requiring'))),
         '缺证据的结论只能表述为「已登记记录显示」'],
        ['对账规则', '%s / %s' % (num(dq5.get('passed')), num(dq5.get('total'))),
         '未通过规则为发布阻塞项'],
        ['人工调整', '%s 条' % num((dq6.get('approved') or 0) + (dq6.get('pending') or 0)),
         '待审核 %s 条' % num(dq6.get('pending'))],
        ['章节文字', '%s 段' % num(dq7.get('sections')),
         '引用有效 %s 段' % num(dq7.get('with_valid_refs'))],
    ]
    return table('数据质量汇总', ['项目', '数值', '说明'], qbody,
                 [ref('DQ-001', scope='global'), ref('DQ-002', scope='global'),
                  ref('DQ-003', scope='global'), ref('DQ-004', scope='global'),
                  ref('DQ-005', scope='summary'), ref('DQ-006', scope='global'),
                  ref('DQ-007', scope='global'), ref('TCH-001-EXCLUDED', scope='global'),
                  ref('TCH-004', scope='global')],
                 '明细问题清单、导入批次、对账明细与人工调整记录见证据包。')


def _t_impact(rows):
    ops11 = val(rows, 'OPS-011', scope='global') or {}
    fields = ops11.get('fields') or {}
    ibody = []
    for field, label in (('teaching_interrupted', '教学中断'), ('downtime_minutes', '停机时长'),
                         ('affected_classes', '影响班级'), ('affected_rooms', '影响教室'),
                         ('major_incident', '重大事件')):
        st = fields.get(field) or {}
        ibody.append([label, num(st.get('known')), num(st.get('unknown')),
                      pct(st.get('known'), (st.get('known') or 0) + (st.get('unknown') or 0))])
    return table('影响字段填写情况', ['字段', '已填写', '未填写', '填写率'], ibody,
                 [ref('OPS-011', scope='global')],
                 '未填写不为 0，合计仅统计已填写记录。')


# ---------- 公文版发布视图（Word / PDF / Markdown / HTML 正文） ----------
# 版式参照《东华大学运维工作月报（2026年11月）》：两行标题 + 七章正文；
# 正文不出现指标引用、生成角色与内部禁止表述，数字全部取自同一快照。

def _n(v, dash='—'):
    if v is None or v == '':
        return dash
    if isinstance(v, float):
        if v.is_integer():
            v = int(v)
        else:
            return ('%.2f' % v).rstrip('0').rstrip('.')
    return str(v)


def _qty(v, unit):
    if v is None or v == '':
        return '—'
    return '%s %s' % (_n(v), unit)


def _blk_p(text, kind='body'):
    return {'type': 'p', 'text': text, 'kind': kind}


def _blk_bullets(items):
    return {'type': 'bullets', 'items': [{'label': a, 'text': b} for a, b in items]}


def _blk_sub(text):
    return {'type': 'subhead', 'text': text}


def _blk_label(text):
    return {'type': 'label', 'text': text}


def _blk_table(columns, rows, widths, align='left', note=None, title=None):
    return {'type': 'table', 'title': title, 'columns': list(columns),
            'rows': [list(r) for r in rows], 'widths': list(widths), 'align': align,
            'note': note}


def _pub_month(month):
    return '%s年%s月' % (month[:4], int(month[5:7]))


def _pub_period(month, run):
    """Return publication title/period context for a full or month-to-date run."""
    year, mon = int(month[:4]), int(month[5:7])
    last_day = calendar.monthrange(year, mon)[1]
    raw = str(run.get('cutoff_at') or '').strip()
    cutoff = None
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            cutoff = datetime.datetime.strptime(raw[:19], fmt).date()
            break
        except (TypeError, ValueError):
            continue
    if cutoff is None:
        try:
            cutoff = datetime.date(year, mon, last_day)
        except ValueError:
            cutoff = datetime.date.today()
    partial = cutoff.year == year and cutoff.month == mon and cutoff.day < last_day
    end_day = cutoff.day if partial else last_day
    suffix = '（截至%d月%d日）' % (mon, end_day) if partial else ''
    date_range = '%d年%d月1日—%d月%d日' % (year, mon, mon, end_day)
    return {
        'partial': partial,
        'cutoff_day': end_day,
        'suffix': suffix,
        'date_range': date_range,
        'scope_label': '统计期' if partial else '全月',
        'as_of': '截至%d月%d日' % (mon, end_day) if partial else '本月',
    }


def _pub_datetime(value):
    text = str(value or '').replace('T', ' ')
    return text[:16] if len(text) >= 16 else text


def _pub_material_text(rows):
    body = _pub_material_rows(rows)
    if not body:
        return '本月无已确认耗材记录'
    return '；'.join('%s%s' % (name, qty.replace(' ', '')) for name, qty in body)


def _pub_asset_text(rows):
    """Key-asset replacement text that prefers concrete asset names over categories."""
    items = []
    events = 0
    for r in _rows_of(rows, 'MAT-005'):
        e = r['effective'] or {}
        events += int(e.get('events') or 0)
        names = [str(x).strip() for x in (e.get('asset_names') or []) if str(x).strip()]
        label = '、'.join(names) or str(r['dimension'].get('asset_category') or '未分类')
        qty = '、'.join('%s%s' % (_n(q), u) for u, q in
                         sorted((e.get('quantity_by_unit') or {}).items()))
        items.append('%s%s' % (label, qty))
    return events, '；'.join(items)


def _install_quantity(rows):
    parts = []
    for r in _rows_of(rows, 'SPC-002'):
        e = r['effective'] or {}
        unit = r['dimension'].get('unit')
        if e.get('quantity') is None or not unit or unit == '*':
            continue
        parts.append('%s %s' % (_n(e.get('quantity')), unit))
    return '；'.join(parts) if parts else '无已确认数量'


def _material_total(rows):
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    if not mat3.get('combinable'):
        return '不可合并（按单位分列）'
    lo, hi = mat3.get('total_min'), mat3.get('total_max')
    unit = mat3.get('report_unit') or ''
    return _qty(lo, unit) if lo == hi else '约 %s—%s %s' % (_n(lo), _n(hi), unit)


def _titles_suffix(v, limit=3):
    titles = [t for t in (v.get('titles') or []) if t]
    if not titles:
        return ''
    shown = '、'.join(titles[:limit])
    return '（%s%s）' % (shown, ' 等 %d 项' % len(titles) if len(titles) > limit else '')


def _publication(rows, month, run, nav):
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    tch8 = val(rows, 'TCH-008', site_type='all') or {}
    ops1 = val(rows, 'OPS-001', site_type='all') or {}
    ops2 = val(rows, 'OPS-002', site_type='all') or {}
    ops3 = val(rows, 'OPS-003', site_type='all') or {}
    ops5 = val(rows, 'OPS-005', site_type='all') or {}
    ops6 = val(rows, 'OPS-006', site_type='all') or {}
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    spc5 = val(rows, 'SPC-005', scope='events') or {}
    spc6 = val(rows, 'SPC-006', scope='events') or {}
    spc7 = val(rows, 'SPC-007', scope='events') or {}
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    clm3 = val(rows, 'CLM-003', scope='global') or {}
    clm4 = val(rows, 'CLM-004', scope='global') or {}
    dq1 = val(rows, 'DQ-001', scope='global') or {}
    dq2 = val(rows, 'DQ-002', scope='global') or {}
    dq4 = val(rows, 'DQ-004', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    avg_imported = val(rows, 'TCH-007', basis='imported') or {}

    year, mon = int(month[:4]), int(month[5:7])
    natural_days = calendar.monthrange(year, mon)[1]
    period = _pub_period(month, run)
    partial = period['partial']
    media_hours = (val(rows, 'TCH-001', site_type='media') or {}).get('count')
    lab_hours = (val(rows, 'TCH-001', site_type='lab') or {}).get('count')
    other_hours = (val(rows, 'TCH-001', site_type='unallocated') or {}).get('count')
    covered = tch4.get('covered_days')
    expected = tch4.get('expected_days') or natural_days
    missing = tch4.get('missing_days') or 0
    teach_ok = (bool(tch4.get('imported_days'))
                and (pick(rows, 'TCH-001', site_type='all') or {}).get('data_status') != 'missing')
    asset_events, asset_text = _pub_asset_text(rows)
    material_text = _pub_material_text(rows)

    # ---------- 一、工作概述 ----------
    if teach_ok:
        sites = '（多媒体教室 %s 课时、机房 %s 课时%s）' % (
            _n(media_hours), _n(lab_hours),
            '、其他区域 %s 课时' % _n(other_hours) if other_hours else '')
        teach = '%s已导入排课数据合计 %s 课时%s，排课覆盖 %s/%s 天%s' % (
            '统计期内' if partial else '全月', _n(tch1.get('count')), sites,
            _n(covered), _n(expected), '，缺失 %s 天按缺失计' % _n(missing) if missing else '')
    else:
        teach = '—（排课数据未导入，不按 0 课时计），排课覆盖 %s/%s 天' % (
            _n(covered), _n(expected))
    special_total = sum(int((x or {}).get('events') or 0) for x in
                        (spc1, spc4, spc5, spc6, spc7))
    if special_total:
        special = '考试保障 %s 场次（%s 个事件）、专项维护 %s 个事件' % (
            _n(spc1.get('sessions')), _n(spc1.get('events')), _n(spc4.get('events')))
    else:
        special = '%s暂未登记考试保障、专项维护、第三方测试、环境网络专项及工具建设事项' % period['as_of']
    asset_display = asset_text or ('%s 台' % _n(asset_events) if asset_events else '无已确认更换')
    ch1_blocks = [
        _blk_p('%s，系统共记录巡检 %s 班次、维修及服务 %s 起、系统/软件/网络更新 %s 项；'
               '已导入排课数据合计 %s 课时。' % (
                   period['as_of'], _n(ops3.get('shifts')), _n(ops5.get('count')),
                   _n(ops6.get('count')), _n(tch1.get('count')) if teach_ok else '—')),
        _blk_bullets([
            ('教学保障', teach),
            ('运维投入', '完成日常巡检 %s 班次、处理维修及服务 %s 起、系统/软件/网络更新 %s 项'
                         '（更新计入维修及服务）' % (_n(ops3.get('shifts')), _n(ops5.get('count')),
                                                    _n(ops6.get('count')))),
            ('设备保障', '本月耗材记录为%s；登记更换关键设备%s' % (
                material_text, asset_display)),
            ('专项保障', special),
        ]),
        _blk_p('统计周期：%s（共 %d 天）；数据截止 %s。' % (
            period['date_range'], period['cutoff_day'], _pub_datetime(run.get('cutoff_at'))), 'note'),
    ]

    # ---------- 二、关键运维指标 ----------
    core = [
        ['已导入排课课时' if partial else '保障教学课时',
         _qty(tch1.get('count'), '课时') if teach_ok else '—'],
        ['日常巡检班次', _qty(ops3.get('shifts'), '次')],
        ['维修及服务事件', _qty(ops5.get('count'), '起')],
        ['系统/软件/网络更新', _qty(ops6.get('count'), '项')],
        ['考试保障（机房专项）', _qty(spc1.get('sessions'), '场次')],
        ['配合安装设备（审验）', _install_quantity(rows) if _install_quantity(rows) != '无已确认数量' else '未登记'],
        ['耗材使用情况', material_text + '*'],
        ['关键设备更换', (asset_text or _qty(asset_events, '台'))],
    ]
    region = []
    for site in list(SITE_TYPES) + ['all']:
        r1 = val(rows, 'OPS-001', site_type=site) or {}
        r3 = val(rows, 'OPS-003', site_type=site) or {}
        r5 = val(rows, 'OPS-005', site_type=site) or {}
        r6 = val(rows, 'OPS-006', site_type=site) or {}
        r_t = val(rows, 'TCH-001', site_type=site) or {}
        label = '合计' if site == 'all' else SITE_LABEL[site]
        days = _qty(r1.get('days'), '天') if site != 'all' else (
            '%s 天*' % _n(r1.get('days')) if r1.get('days') is not None else '—')
        region.append([label, days, _n(r_t.get('count')) if teach_ok else '—',
                       _n(r3.get('shifts')), _n(r5.get('count')), _n(r6.get('count'))])
    if ops2.get('calendar_configured'):
        region_note = ('* 工作天数为有实际工作记录的日期并集，不等于各区域相加；预期 %s 天，'
                       '缺失 %s 天。课时、巡检、维修及更新可按区域相加。'
                       % (_n(ops2.get('expected_days')), _n(ops2.get('missing_days'))))
    else:
        region_note = ('* 工作天数为有实际工作记录的日期并集，不等于各区域相加；未配置预期工作日历。'
                       '课时、巡检、维修及更新可按区域相加。')
    ch2_blocks = [
        _blk_p('本月团队核心运维指标汇总如下：'),
        _blk_table(['核心指标', '数量'], core, [9.0, 6.25],
                   note='* 耗材使用情况按名称和数量分列；关键设备更换仅统计已确认记录。'),
        _blk_p('分区域明细：'),
        _blk_table(['区域', '有记录天数', '保障课时', '日常巡检', '维修及服务', '系统软件更新'],
                   region, [3.45, 2.35, 2.30, 2.30, 2.30, 2.55], note=region_note),
    ]

    # ---------- 三、教学保障课时分析 ----------
    if teach_ok:
        overview = ('%s已导入排课数据合计 %s 课时，其中多媒体教室 %s 课时、机房 %s 课时%s。%s %s 课时（%s）；'
                    '已导入日期日均 %s 课时；本月有课教室 %s 间 / 已导入教室 %s 间（%s）。'
                    % ('统计期内' if partial else '全月', _n(tch1.get('count')), _n(media_hours), _n(lab_hours),
                       '、其他区域 %s 课时' % _n(other_hours) if other_hours else '',
                       peak.get('label') or '单日峰值', _n(peak.get('value')),
                       peak.get('date') or '无有效日期', _n(avg_imported.get('value')),
                       _n(tch8.get('used_rooms')), _n(tch8.get('available_rooms')),
                       pct(tch8.get('used_rooms'), tch8.get('available_rooms'))))
    else:
        overview = ('本月排课数据未导入，暂不输出课时结论（缺失日期按缺失计，不按 0 课时）。'
                    '排课覆盖 %s/%s 天。' % (_n(covered), _n(expected)))
    allowed = clm4.get('allowed') or []
    ch3_blocks = [
        _blk_sub('3.1 统计口径'),
        _blk_p('课时来源于每日《排课表》PDF，按每日 13 个节次与「教室 × 节次」占用网格统计；'
               '每占用一个「教室×节次」计 1 课时，类型分为课/借/考，备注列座位数不计入。'
               '排课覆盖 %s/%s 天%s。' % (_n(covered), _n(expected),
                                         '，缺失 %s 天按缺失计' % _n(missing) if missing else '')),
        _blk_sub('3.2 总体情况'),
        _blk_p(overview),
        _blk_sub('3.3 本月逐日课时' if partial else '3.3 全月逐日课时'),
        _blk_p('下表为%s逐日课时%s：' % (_pub_month(month), period['suffix'])),
        _pub_daily_table(rows),
        _blk_sub('3.4 工作强度与价值'),
        _blk_p('1）强度：%s %s 课时教学保障，已导入日期日均 %s 课时，%s %s 课时，'
               '对设备稳定性与现场快速响应提出持续要求。'
               % ('统计期内' if partial else '全月', _n(tch1.get('count')), _n(avg_imported.get('value')),
                  peak.get('label') or '单日峰值', _n(peak.get('value')))
               if teach_ok else
               '1）强度：排课数据未导入，暂不输出课时强度结论（缺失日期按缺失计，不按 0 课时）。'),
        _blk_p('2）价值：%s。' % ('；'.join(allowed) if allowed else '暂无可证据化表述')),
        _blk_p('3）闭环：保障流程按「课前巡检—课中响应—课后维护」执行；巡检、维修与课时数据'
               '均取自同一运行版本快照。'),
    ]

    # ---------- 四、维修与故障处理 ----------
    fault_rows = [r for r in _rows_of(rows, 'OPS-007')
                  if r['dimension'].get('site_type') == 'media']
    fault_rows.sort(key=lambda r: -((r['effective'] or {}).get('count') or 0))
    fbody = [[(r['effective'] or {}).get('name'),
              _n((r['effective'] or {}).get('count')),
              '%.1f%%' % (((r['effective'] or {}).get('ratio') or 0) * 100)]
             for r in fault_rows if ((r['effective'] or {}).get('count') or 0) > 0]
    media_total = (val(rows, 'OPS-005', site_type='media') or {}).get('count') or 0
    lab_total = (val(rows, 'OPS-005', site_type='lab') or {}).get('count')
    unalloc_total = (val(rows, 'OPS-005', site_type='unallocated') or {}).get('count')
    ch4_blocks = [
        _blk_p('%s系统记录维修及服务 %s 起（多媒体教室 %s 起、机房 %s 起、其他区域 %s 起），'
               '其中系统/软件/网络更新 %s 项，'
               '属于维修及服务的子集。多媒体教室故障类型分布如下：'
               % (period['as_of'], _n(ops5.get('count')), _n(media_total), _n(lab_total), _n(unalloc_total),
                  _n(ops6.get('count')))),
    ]
    if fbody:
        ch4_blocks.append(_blk_table(['故障类型', '次数', '占比'], fbody, [9.15, 3.05, 3.05],
                                     align='center',
                                     note='占比分母为多媒体维修及服务总量 %s 起；'
                                          '机房记录不参与该分布。' % _n(media_total)))
    else:
        ch4_blocks.append(_blk_p('本月无多媒体故障记录。', 'note'))
    ch4_blocks += [
        _blk_label('机房典型问题：'),
        _blk_p('本期机房未登记维修及服务事件，相关记录可在系统中查询。'
               if not int(lab_total or 0) else
               '机房本月维修及服务 %s 起，逐条处置记录见证据包。' % _n(lab_total)),
        _blk_label('价值体现：'),
        _blk_p('%s；因影响范围字段尚未完整填写，本期不作“零中断”结论。'
               % (clm3.get('allowable') or '本月不给出响应时效结论')),
    ]

    # ---------- 五、系统软件与耗材设备保障 ----------
    mbody = _pub_material_rows(rows)
    material_note = ('耗材按名称与数量列示；精确记录与估算区间分列，估算值不写成精确；'
                     '报表单位不一致时不给出跨单位合计。')
    if mbody and mat3.get('combinable') and mat3.get('total_min') is not None:
        mbody.append(['合计', _material_total(rows)])
    cats = []
    for r in _rows_of(rows, 'MAT-005'):
        e = r['effective'] or {}
        qty = '；'.join('%s %s' % (_n(q), u) for u, q in
                        sorted((e.get('quantity_by_unit') or {}).items()))
        cats.append('%s %s（%s）' % (r['dimension'].get('asset_category'), _n(e.get('events')), qty))
    ch5_blocks = [
        _blk_sub('5.1 系统/软件/网络类更新'),
        _blk_p('本期未登记系统/软件/网络类更新事项。'
               if not int(ops6.get('count') or 0) else
               '共 %s 项（多媒体 %s、机房 %s、其他区域 %s），按一条工作记录计一项，'
               '更新计数包含在维修及服务之内。'
               % (_n(ops6.get('count')),
                  _n((val(rows, 'OPS-006', site_type='media') or {}).get('count')),
                  _n((val(rows, 'OPS-006', site_type='lab') or {}).get('count')),
                  _n((val(rows, 'OPS-006', site_type='unallocated') or {}).get('count')))),
        _blk_sub('5.2 耗材损耗统计'),
    ]
    if mbody:
        ch5_blocks.append(_blk_table(['耗材名称', '数量'], mbody, [9.5, 5.75], note=material_note))
    else:
        ch5_blocks.append(_blk_p('本月无已确认耗材记录。', 'note'))
    ch5_blocks += [
        _blk_sub('5.3 关键设备更换'),
        _blk_p('本月更换关键设备%s，按故障更换登记。' % asset_display
               if asset_events else '本月无已确认关键设备更换记录。'),
        _blk_p('另：本月配合完成教学设备安装 %s，该类工作为配合、辅助并审验性质，'
               '不计入关键设备更换。' % _install_quantity(rows)
               if _install_quantity(rows) != '无已确认数量' else
               '本月未登记配合安装设备记录；该类工作如后续发生，将作为配合、辅助并审验事项单列，'
               '不计入关键设备更换。'),
    ]

    # ---------- 六、专项工作说明 ----------
    install_rows, install_total = _pub_install_rows(rows)
    if not special_total and not install_rows:
        special = [
            _blk_p('%s系统暂未登记考试保障、专项维护、第三方测试、环境网络专项及工具建设事项，'
                   '后续将根据实际工作补充。' % period['as_of']),
        ]
    else:
        special = [
            _blk_p('本月专项工作按场次、事件数与设备数量分别统计，互不相加。安装项目分布如下：'),
        ]
        if install_rows:
            install_rows.append(['合计', '—', install_total])
            special.append(_blk_table(['安装项目', '分布明细', '数量'], install_rows,
                                      [5.08, 5.08, 5.08]))
            special.append(_blk_bullets([
                (name, '%s，配合完成安装与功能审验。' % detail)
                for name, detail, _qty_text in install_rows[:-1]]))
        else:
            special.append(_blk_p('本月无符合条件的安装记录。', 'note'))
        by_building = spc1.get('byBuilding') or {}
        bstr = '、'.join('%s %s 场次' % (k, _n(v))
                        for k, v in sorted(by_building.items(), key=lambda kv: -kv[1]))
        by_type = spc4.get('byType') or {}
        tstr = '、'.join('%s %s 个' % (EVENT_TYPE_LABEL.get(k, k), _n(v))
                        for k, v in sorted(by_type.items()) if v) or '无'
        special += [
            _blk_label('考试保障与专项维护：'),
            _blk_bullets([
                ('考试保障', '共 %s 场次、%s 个事件%s；场次与事件数分别统计。' % (
                    _n(spc1.get('sessions')), _n(spc1.get('events')),
                    '（楼栋分布：%s）' % bstr if bstr else '')),
                ('专项维护', '%s 个事件（%s）%s。' % (
                    _n(spc4.get('events')), tstr, _titles_suffix(spc4))),
                ('第三方测试与配合', '%s 个事件%s。' % (_n(spc7.get('events')),
                                                     _titles_suffix(spc7))),
            ]),
            _blk_label('环境与网络专项：'),
            _blk_bullets([
                ('环境与网络专项', '%s 个事件、%s 个地点%s。' % (
                    _n(spc5.get('events')), _n(spc5.get('locations')), _titles_suffix(spc5))),
            ]),
            _blk_label('工具建设：'),
            _blk_bullets([
                ('工具建设', '%s 个事件%s。' % (_n(spc6.get('events')), _titles_suffix(spc6))),
            ]),
            _blk_p('场次、事件数、设备数量分别统计，互不相加；安装配合数量不与关键设备更换重复计数。',
                   'note'),
        ]

    # ---------- 七、统计说明 ----------
    ch7_blocks = [
        _blk_p('1. 数据来源：本报告汇总每日《排课表》PDF与运维记录，数据截至%s，'
               '统计范围为系统内已登记记录。' % _pub_datetime(run.get('cutoff_at')), 'note'),
        _blk_p('2. 日常巡检班次：按实际工作记录中的巡检班次计；巡检中发现并处理的故障同时计入维修及服务。',
               'note'),
        _blk_p('3. 维修及服务事件：按有效工作记录中非巡检的维修与服务记录计；系统/软件/网络更新为其子集，'
               '一条工作记录计一项，不重复相加；多媒体故障类型分布仅统计多媒体记录，'
               '占比分母为多媒体维修及服务总量。', 'note'),
        _blk_p('4. 耗材与设备：耗材按名称、数量和用途分列，因单位不同不合并为单一总计；'
               '关键设备更换仅统计已确认记录。', 'note'),
        _blk_p('5. 教学课时：按每日 13 个节次与「教室 × 节次」占用网格统计，课/借/考均计 1 课时，'
               '座位数不计；未导入日期按缺失计，不按 0 课时；逐日课时与合计取自同一快照。', 'note'),
        _blk_p('6. 工作天数与数据质量：工作天数按有实际工作记录的日期去重统计；当前排课尚未完整导入，'
               '缺失日期按缺失处理，不计为 0 课时。', 'note'),
    ]

    return {'title': ['东华大学松江校区多媒体教室及机房', '运维工作月报' + period['suffix']],
            'period': _pub_month(month),
            'chapters': [
                {'title': '一、工作概述', 'blocks': ch1_blocks},
                {'title': '二、关键运维指标', 'blocks': ch2_blocks},
                {'title': '三、教学保障课时分析', 'blocks': ch3_blocks},
                {'title': '四、维修与故障处理', 'blocks': ch4_blocks},
                {'title': '五、系统软件与耗材设备保障', 'blocks': ch5_blocks},
                {'title': '六、专项工作说明', 'blocks': special},
                {'title': '七、统计说明', 'blocks': ch7_blocks},
            ]}


def _pub_daily_table(rows):
    dates = sorted(set(r['dimension'].get('date') for r in _rows_of(rows, 'TCH-005')
                       if r['dimension'].get('date')))
    show_other = any((r['effective'] or {}).get('unallocated') for r in _rows_of(rows, 'TCH-005'))
    columns = ['日期', '多媒体教室', '机房'] + (['其他区域'] if show_other else []) + ['合计']
    body = []
    for d in dates:
        row = pick(rows, 'TCH-005', date=d)
        v = (row or {}).get('effective') or {}
        if (row or {}).get('data_status') in ('missing', 'not_applicable'):
            cells = ['—'] * (len(columns) - 1)
        else:
            cells = [_n(v.get('media')), _n(v.get('lab'))]
            if show_other:
                cells.append(_n(v.get('unallocated')))
            cells.append(_n(v.get('total')))
        body.append(['%d月%d日' % (int(d[5:7]), int(d[8:10]))] + cells)
    width = 15.24 / len(columns)
    return _blk_table(columns, body, [width] * len(columns), align='center',
                      note='「—」表示排课数据未导入（缺失），不计为 0 课时；'
                           '确认无课的日期按 0 计。')


def _pub_material_rows(rows):
    body = []
    for r in sorted((x for x in _rows_of(rows, 'MAT-001') if x['effective']),
                    key=lambda x: -((x['effective'] or {}).get('quantity') or 0)):
        e = r['effective'] or {}
        body.append([r['dimension'].get('material_name'),
                     _qty(e.get('quantity'), r['dimension'].get('unit'))])
    for r in sorted((x for x in _rows_of(rows, 'MAT-002') if x['effective']),
                    key=lambda x: -((x['effective'] or {}).get('quantity_max') or 0)):
        e = r['effective'] or {}
        body.append([r['dimension'].get('material_name'),
                     '约 %s—%s %s' % (_n(e.get('quantity_min')), _n(e.get('quantity_max')),
                                      r['dimension'].get('unit'))])
    return body


def _pub_install_rows(rows):
    buckets = {}
    for r in _rows_of(rows, 'SPC-003'):
        e = r['effective'] or {}
        if not e:
            continue
        name = r['dimension'].get('item_name') or '未命名项目'
        unit = e.get('unit') or ''
        loc = r['dimension'].get('location') or '未记录地点'
        b = buckets.setdefault((name, unit), {'qty': 0.0, 'locs': {}})
        q = float(e.get('quantity') or 0)
        b['qty'] += q
        b['locs'][loc] = b['locs'].get(loc, 0) + q
    body = []
    unit_totals = {}
    for (name, unit), b in sorted(buckets.items(), key=lambda kv: -kv[1]['qty']):
        locs = sorted(b['locs'].items(), key=lambda kv: -kv[1])
        detail = '、'.join('%s %s%s' % (loc, _n(q), ' ' + unit if unit else '')
                          for loc, q in locs[:6])
        if len(locs) > 6:
            detail += '等 %d 个地点' % len(locs)
        total = int(b['qty']) if float(b['qty']).is_integer() else b['qty']
        body.append([name, detail, _qty(total, unit)])
        unit_totals[unit] = unit_totals.get(unit, 0) + b['qty']
    if len(unit_totals) == 1:
        unit = list(unit_totals)[0]
        total = list(unit_totals.values())[0]
        total = int(total) if float(total).is_integer() else total
        total_text = _qty(total, unit)
    elif unit_totals:
        total_text = '按单位分列'
    else:
        total_text = '—'
    return body, total_text


# ---------- 明细附表（仅证据包） ----------

def _t_region_detail(rows):
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    body = []
    for site in list(SITE_TYPES) + ['all']:
        r_tch = val(rows, 'TCH-001', site_type=site) or {}
        r_ops1 = val(rows, 'OPS-001', site_type=site) or {}
        r_ops2 = val(rows, 'OPS-002', site_type=site) or {}
        r3 = val(rows, 'OPS-003', site_type=site) or {}
        r5 = val(rows, 'OPS-005', site_type=site) or {}
        r6 = val(rows, 'OPS-006', site_type=site) or {}
        st = (pick(rows, 'OPS-005', site_type=site) or {}).get('data_status')
        body.append([SITE_LABEL[site], num(r_ops1.get('days')),
                     num(r_ops2.get('expected_days')) if r_ops2.get('calendar_configured') else '—',
                     num(r_ops2.get('missing_days')) if r_ops2.get('calendar_configured') else '—',
                     num(r_tch.get('count')), num(r3.get('shifts')), num(r5.get('count')),
                     num(r6.get('count')),
                     '部分（排课未导入 %s 天）' % tch4.get('missing_days')
                     if (tch4.get('missing_days') and site in ('all', 'media'))
                     else ('完整' if st == 'complete' else '缺失/待确认')])
    return table('区域明细表', ['区域', '实际工作天数', '预期天数', '缺失天数', '保障课时', '巡检班次',
                           '维修及服务', '系统更新', '数据状态'], body,
                 [ref('OPS-001'), ref('OPS-002'), ref('TCH-001'), ref('OPS-003'), ref('OPS-005'),
                  ref('OPS-006')],
                 '工作天数合计为日期并集；任一区域缺失时合计标记为部分。')


def _t_daily(rows):
    dates = sorted(set(r['dimension'].get('date') for r in _rows_of(rows, 'TCH-005')
                       if r['dimension'].get('date')))
    body = []
    for d in dates:
        v = val(rows, 'TCH-005', date=d) or {}
        r = pick(rows, 'TCH-005', date=d)
        body.append([d, num(v.get('media')), num(v.get('lab')), num(v.get('unallocated')),
                     num(v.get('total')), status_label(r)])
    return table('逐日课时表', ['日期', '多媒体', '机房', '其他区域', '合计', '数据状态'], body,
                 [ref('TCH-005')],
                 '「—」表示排课未导入（缺失），不是 0 课时；「0 + 人工确认」表示已确认无课。')


def _t_candidates(rows):
    cbody = []
    for r in _rows_of(rows, 'OPS-009'):
        e = r['effective'] or {}
        cbody.append([SITE_LABEL.get(r['dimension'].get('site_type')), e.get('rank'), e.get('room'),
                      e.get('fault_group'), num(e.get('count')), num(e.get('affected_rooms')),
                      num(e.get('downtime_minutes')) + ('' if e.get('downtime_known') else '（未记录）'),
                      e.get('latest_date'), '待人工确认'])
    return table('典型问题候选（教室级）',
                 ['区域', '排名', '教室/地点', '故障组', '次数', '涉及教室', '停机时长(分)',
                  '最近日期', '确认状态'], cbody, [ref('OPS-009')],
                 '由系统按次数 → 涉及教室 → 停机时长 → 最近日期自动推荐，'
                 '人工确认或替换不改变 OPS-005 / OPS-007 的数字。')


def _t_material_detail(rows):
    mbody = []
    for r in sorted((x for x in _rows_of(rows, 'MAT-001') if x['effective']),
                    key=lambda x: -(x['effective'] or {}).get('quantity', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), num(e.get('quantity')), '—',
                      r['dimension'].get('unit'), '%s 条' % num(e.get('records')),
                      '已确认（精确）'])
    for r in sorted((x for x in _rows_of(rows, 'MAT-002') if x['effective']),
                    key=lambda x: -(x['effective'] or {}).get('quantity_max', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), '—',
                      '%s — %s' % (num(e.get('quantity_min')), num(e.get('quantity_max'))),
                      r['dimension'].get('unit'), '%s 条' % num(e.get('records')),
                      ('估算：' + (e.get('formula') or '未填写公式'))])
    return table('耗材明细（仅已确认记录）',
                 ['名称', '精确数量', '估算范围', '单位', '记录数', '依据/状态'], mbody,
                 [ref('MAT-001'), ref('MAT-002')],
                 '精确值与估算区间分列，不把估算写成精确。')


def _t_install_detail(rows):
    ibody = []
    for r in _rows_of(rows, 'SPC-003'):
        e = r['effective'] or {}
        ibody.append([r['dimension'].get('item_name'), r['dimension'].get('location'),
                      num(e.get('quantity')), e.get('unit'), '%s 条' % num(e.get('records'))])
    return table('安装项目分布明细', ['设备/项目', '地点', '数量', '单位', '明细条数'], ibody,
                 [ref('SPC-003')], '数量为实际安装并审验通过的数量。')


def _t_sources(sources):
    sbody = [[s.get('source_type'), s.get('source_name'), s.get('imported_at'),
              s.get('parser_version') or '—', num(s.get('row_count')), num(s.get('skipped_count')),
              num(s.get('failed_count')), s.get('min_date'), s.get('max_date')]
             for s in sources]
    return table('数据来源与导入批次',
                 ['来源类型', '文件/来源', '导入时间', '解析器版本', '行数', '跳过', '失败',
                  '最早日期', '最晚日期'], sbody, [],
                 '来源清单在生成时固化，导出与证据包读取同一快照。')


def _t_issues(issues, dq3):
    ibody = [[i.get('severity'), i.get('issue_type'), i.get('metric_id') or '—',
              (i.get('detail') or '')[:120], i.get('status')] for i in issues]
    return table('缺失、重复、未分类与冲突', ['级别', '类型', '关联指标', '说明', '状态'], ibody,
                 [ref('DQ-002', scope='global'), ref('DQ-003', scope='global')],
                 '未分类明细：' + '、'.join('%s %s' % (k, v) for k, v in
                                           sorted((dq3 or {}).items()) if v))


def _t_reconcile(rows, dq5):
    rbody = [[r['metric_id'], r['dimension'].get('rule'), '通过' if (r['effective'] or {}).get('pass')
              else '未通过', json.dumps((r['effective'] or {}).get('detail'), ensure_ascii=False)[:160]]
             for r in _rows_of(rows, 'DQ-005') if r['dimension'].get('rule')]
    return table('对账结果', ['指标', '规则', '结果', '明细'], rbody,
                 [ref('DQ-005', scope='summary')],
                 '通过 %s / 共 %s；未通过规则为发布阻塞项。' % (
                     num(dq5.get('passed')), num(dq5.get('total'))))


def _t_adjustments(adjustments, dq6):
    abody = [[a.get('metric_id'), a.get('dimension_json'), a.get('adjustment_mode'),
              a.get('before_json'), a.get('after_json'), a.get('reason'),
              REVIEW_LABEL.get(a.get('review_status'), a.get('review_status')), a.get('created_by'),
              '本版生效' if a.get('applied') else '未生效'] for a in adjustments]
    return table('人工补充与调整',
                 ['指标', '维度', '方式', '原始值', '调整值', '原因', '审核', '填写人', '本版状态'],
                 abody, [ref('DQ-006', scope='global')],
                 '本月调整：已批准 %s、待审 %s、未命中指标 %s；'
                 '原始工单、原始排课与原始配件记录均未被修改。' % (
                     num(dq6.get('approved')), num(dq6.get('pending')),
                     num(dq6.get('unmatched'))))
