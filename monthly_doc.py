# -*- coding: utf-8 -*-
"""正式月报快照读取、章节组装与文字生成（指标规格表 §6、§7）。

正式月报、看板、证据包一律读取同一 run_id 的 report_metrics 快照，
不再回到业务表重新查询，避免三套数字。
"""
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


# ---------- 六.2 文字生成：数字一律取自快照 ----------

def build_narratives(rows, month):
    """生成七个章节的说明文字草稿，全部由快照数值模板化拼装，不做任何重新计算。"""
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

    add('ch2.metrics', 'report-composer-agent',
        '实际工作天数 %s 天（合计为日期并集，不是区域相加）；预期工作天数 %s；'
        '考试保障 %s 场次（%s 个事件），安装配合数量按项目单位分别统计，'
        '耗材合计%s，关键设备更换 %s 件。'
        % (num(ops1.get('days')),
           ('%s 天（缺失 %s 天）' % (ops2.get('expected_days'), ops2.get('missing_days'))
            if ops2.get('calendar_configured') else '未配置预期工作日历'),
           num(spc1.get('sessions')), num(spc1.get('events')),
           ('可合并为 %s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                                   mat3.get('report_unit')) if mat3.get('combinable')
           else '不可合并（报表单位不统一，按单位分别列出）'),
           num(mat4.get('events'))),
        [ref('OPS-001', site_type='all'), ref('OPS-002', site_type='all'),
         ref('SPC-001', scope='sessions'), ref('MAT-003-MERGED', scope='global'),
         ref('MAT-004', scope='global', unit='ALL')])

    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    avg_imported = val(rows, 'TCH-007', basis='imported') or {}
    add('ch3.teaching', 'teaching-support-agent',
        '按 13 节次、教室×节次口径统计，课/借/考分别计 1 课时，座位数不计入。'
        '本月保障教学 %s 课时，其中课 %s、借 %s、考 %s；'
        '%s %s 课时（%s）；已导入日期日均 %s 课时。%s'
        % (num(tch1.get('count')),
           num((val(rows, 'TCH-002', kind='课', site_type='all') or {}).get('count')),
           num((val(rows, 'TCH-002', kind='借', site_type='all') or {}).get('count')),
           num((val(rows, 'TCH-002', kind='考', site_type='all') or {}).get('count')),
           peak.get('label') or '单日峰值', num(peak.get('value')), peak.get('date') or '无有效日期',
           num(avg_imported.get('value')), coverage_note),
        [ref('TCH-001', site_type='all'), ref('TCH-002', site_type='all'),
         ref('TCH-006'), ref('TCH-007', basis='imported'), ref('TCH-004', scope='global')])

    media = val(rows, 'OPS-005', site_type='media') or {}
    lab = val(rows, 'OPS-005', site_type='lab') or {}
    top = [r for r in rows if r['metric_id'] == 'OPS-009']
    add('ch4.repair', 'repair-analysis-agent',
        '维修及服务共 %s 起（多媒体 %s、机房 %s、其他区域 %s），其中系统/软件/网络更新 %s 项，'
        '更新计数包含在维修及服务之内。故障类型分布只对多媒体记录统计，占比最高的为 %s。'
        '典型问题候选由系统按出现次数、影响教室数、停机时长和最近日期自动推荐，共 %s 条，'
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

    exact_rows = [r for r in rows if r['metric_id'] == 'MAT-001']
    est_rows = [r for r in rows if r['metric_id'] == 'MAT-002']
    add('ch5.assets', 'asset-material-agent',
        '系统/软件/网络更新 %s 项。耗材按名称与单位分别列示：精确记录 %s 项、估算记录 %s 项，'
        '精确值与估算区间不混记；耗材合计%s。关键设备更换 %s 件，与安装项目关键字重叠 %s 件，'
        '重叠项需人工复核归属。采购量、库存量与安装支持数量不计入本章使用量。'
        % (num(ops6.get('count')), num(len(exact_rows)), num(len(est_rows)),
           ('可合并为 %s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                                   mat3.get('report_unit')) if mat3.get('combinable')
           else '因报表单位不统一不可合并'),
           num(mat4.get('events')), num(mat4.get('overlapInstallItem'))),
        [ref('OPS-006', site_type='all'), ref('MAT-001'), ref('MAT-002'),
         ref('MAT-003-MERGED', scope='global'), ref('MAT-004', scope='global', unit='ALL')])

    spc2 = [r for r in rows if r['metric_id'] == 'SPC-002' and r['effective']]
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
        '来源覆盖 %s/%s；重复记录 %s 条、待审核工作记录 %s 条、排课冲突单元 %s 个、'
        '未处理解析问题 %s 条，全部保留并计入本章说明。对账规则 %s 条，未通过：%s。'
        '本月人工调整 %s 条（待审 %s 条）。'
        % (num(dq1.get('available')), num(dq1.get('required')), num(dq2.get('duplicateRecords')),
           num(dq2.get('pendingRecords')), num(dq2.get('conflictUnits')),
           num(dq2.get('openParseIssues')), num(dq5.get('total')),
           ('无' if not dq5.get('failed') else '、'.join(dq5.get('failed'))),
           num((dq6.get('approved') or 0) + (dq6.get('pending') or 0)),
           num(dq6.get('pending'))),
        [ref('DQ-001', scope='global'), ref('DQ-002', scope='global'),
         ref('DQ-005', scope='summary'), ref('DQ-006', scope='global')])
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


def build_document(conn, run_id):
    c = conn.cursor()
    run = c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone()
    if not run:
        return None
    run = dict(run)
    rows = load_snapshot(c, run_id)
    issues = [dict(r) for r in c.execute(
        'SELECT * FROM report_issues WHERE run_id=? ORDER BY severity, issue_type', (run_id,))]
    narratives = [dict(r) for r in c.execute(
        'SELECT * FROM report_narratives WHERE run_id=? ORDER BY section_key', (run_id,))]
    adjustments = [dict(r) for r in c.execute(
        'SELECT a.* FROM report_adjustments a JOIN report_runs rr ON rr.id = a.run_id '
        'WHERE a.run_id=? OR (rr.month=? AND a.review_status=\'approved\') '
        'ORDER BY a.created_at', (run_id, run['month']))]
    applied_ids = set()
    for r in c.execute('SELECT adjustment_refs_json FROM report_metrics WHERE run_id=?', (run_id,)):
        applied_ids.update(_pj(r['adjustment_refs_json'], []) or [])
    for a in adjustments:
        a['applied'] = a['id'] in applied_ids
    sources = [dict(r) for r in c.execute(
        'SELECT * FROM report_sources WHERE run_id=? ORDER BY source_type', (run_id,))]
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
        _ch7(rows, month, nav, cite, sources, issues, adjustments, run),
    ]
    return {'run': run, 'month': month, 'status': run['status'],
            'caliberVersion': run['caliber_version'], 'templateVersion': run['template_version'],
            'formulaVersion': FORMULA_VERSION,
            'quality': {'status': 'blocked' if blockers else ('warning' if warnings else 'ready'),
                        'blockers': blockers, 'warnings': warnings[:40]},
            'metricCount': len(rows), 'approvals': approvals,
            'narrativeStatus': 'draft' if any(n['status'] == 'draft' for n in narratives)
            else 'reviewed',
            'chapters': chapters, 'adjustments': adjustments}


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
    ops1 = val(rows, 'OPS-001', site_type='all') or {}
    ops2 = val(rows, 'OPS-002', site_type='all') or {}
    ops3 = val(rows, 'OPS-003', site_type='all') or {}
    ops5 = val(rows, 'OPS-005', site_type='all') or {}
    ops6 = val(rows, 'OPS-006', site_type='all') or {}
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc2 = [r for r in rows if r['metric_id'] == 'SPC-002' and r['effective']]
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    clm = [val(rows, m, scope='global') or {} for m in ('CLM-001', 'CLM-002', 'CLM-003', 'CLM-004')]
    items = [
        item('统计周期', '%s-01 ~ %s（自然月 %s 天）；排课实际覆盖 %s 天，缺失 %s 天；'
             '实际工作 %s 天，预期工作 %s' % (
                 month, month + '-' + str(tch4.get('expected_days') or ''),
                 tch4.get('expected_days'), tch4.get('covered_days'), tch4.get('missing_days'),
                 ops1.get('days'),
                 ('%s 天' % ops2.get('expected_days')) if ops2.get('calendar_configured') else '未配置'),
             [ref('TCH-004', scope='global'), ref('OPS-001', site_type='all'),
              ref('OPS-002', site_type='all')]),
        item('教学保障',
             ('—（排课数据未导入，不按 0 课时计）'
              if (pick(rows, 'TCH-001', site_type='all') or {}).get('data_status') == 'missing'
              or not tch4.get('imported_days')
              else '支撑教学 %s 课时（多媒体 %s / 机房 %s / 其他区域 %s）' % (
                  num(tch1.get('count')), num(_site_val(rows, 'TCH-001', 'count', 'media')),
                  num(_site_val(rows, 'TCH-001', 'count', 'lab')),
                  num(_site_val(rows, 'TCH-001', 'count', 'unallocated')))) +
             '，数据状态：%s' % ((pick(rows, 'TCH-001', site_type='all') or {})
                              .get('data_status') or ''),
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
        ('保障教学课时', 'TCH-001', 'count', '课时'),
        ('实际工作天数', 'OPS-001', 'days', '天'),
        ('日常巡检班次', 'OPS-003', 'shifts', '班次'),
        ('维修及服务', 'OPS-005', 'count', '起'),
        ('系统/软件/网络更新', 'OPS-006', 'count', '项'),
        ('考试保障场次', 'SPC-001', 'sessions', '场次'),
        ('关键设备更换', 'MAT-004', 'events', '件'),
    ]
    body = []
    for label, mid, key, unit in core:
        row = pick(rows, mid, site_type='all') or pick(rows, mid, scope='global') \
            or pick(rows, mid, scope='sessions')
        v = (row or {}).get('effective') or {}
        body.append([label, num(v.get(key)), unit, status_label(row), quality_label(row),
                     mid])
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    body.append(['耗材合计范围',
                 '%s—%s %s' % (num(mat3.get('total_min')), num(mat3.get('total_max')),
                               mat3.get('report_unit')) if mat3.get('combinable') else '不可合并',
                 mat3.get('report_unit') or '多单位',
                 'complete' if mat3.get('combinable') else 'partial',
                 '可用' if mat3.get('combinable') else '注意', 'MAT-003'])
    peak = val(rows, 'TCH-006', scope='imported') or val(rows, 'TCH-006', scope='calendar') or {}
    body.append([peak.get('label') or '单日峰值', num(peak.get('value')), '课时',
                 (pick(rows, 'TCH-006') or {}).get('data_status') or 'missing', '注意', 'TCH-006'])
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    if tch1.get('count') and tch4.get('imported_days'):
        body.append(['已导入日期日均课时', num((val(rows, 'TCH-007', basis='imported') or {}).get('value')),
                     '课时/天', 'partial', '注意', 'TCH-007'])
    else:
        body.append(['全月日均课时', '—（覆盖不完整，不按补 0 计算）', '课时/天', 'missing', '阻塞',
                     'TCH-007'])

    detail = []
    for site in list(SITE_TYPES) + ['all']:
        r_tch = val(rows, 'TCH-001', site_type=site) or {}
        r_ops1 = val(rows, 'OPS-001', site_type=site) or {}
        r_ops2 = val(rows, 'OPS-002', site_type=site) or {}
        r3 = val(rows, 'OPS-003', site_type=site) or {}
        r5 = val(rows, 'OPS-005', site_type=site) or {}
        r6 = val(rows, 'OPS-006', site_type=site) or {}
        st = (pick(rows, 'OPS-005', site_type=site) or {}).get('data_status')
        detail.append([SITE_LABEL[site], num(r_ops1.get('days')),
                       num(r_ops2.get('expected_days')) if r_ops2.get('calendar_configured') else '—',
                       num(r_ops2.get('missing_days')) if r_ops2.get('calendar_configured') else '—',
                       num(r_tch.get('count')), num(r3.get('shifts')), num(r5.get('count')),
                       num(r6.get('count')),
                       '部分（排课未导入 %s 天）' % tch4.get('missing_days')
                       if (tch4.get('missing_days') and site in ('all', 'media'))
                       else ('完整' if st == 'complete' else '缺失/待确认')])
    tables = [
        table('核心指标表', ['指标', '数值', '单位', '数据状态', '质量', '指标 ID'], body,
              [ref('TCH-001', site_type='all'), ref('OPS-001', site_type='all')]),
        table('区域明细表', ['区域', '实际工作天数', '预期天数', '缺失天数', '保障课时', '巡检班次',
                       '维修及服务', '系统更新', '数据状态'], detail,
              [ref('OPS-001'), ref('OPS-002'), ref('TCH-001'), ref('OPS-003'), ref('OPS-005'),
               ref('OPS-006')],
              '工作天数合计为日期并集；课时、巡检、维修、更新可按区域相加，'
              '并保留「其他区域」行以证明未分配值；任一区域缺失时合计标记为部分。'),
    ]
    return _chapter('ch2', [], tables, _narrs(nav, cite, 'ch2'))


def _ch3(rows, month, nav, cite):
    tch1 = val(rows, 'TCH-001', site_type='all') or {}
    tch3 = val(rows, 'TCH-003', site_type='all') or {}
    tch4 = val(rows, 'TCH-004', scope='global') or {}
    tch8 = val(rows, 'TCH-008', site_type='all') or {}
    excl = val(rows, 'TCH-001-EXCLUDED', scope='global') or {}
    items = [
        item('统计口径', '13 节次；按「教室 × 节次」计 1 课时；类型分为课 / 借 / 考；'
             '座位数不计入；版式行与未映射教室不参与课时，剔除数量见下。',
             [ref('TCH-001', site_type='all')]),
        item('总体情况', '保障教学 %s 课时；已导入 %s 天，确认无课 %s 天，未导入 %s 天' % (
            num(tch1.get('count')), tch4.get('imported_days'), tch4.get('confirmed_empty_days'),
            tch4.get('missing_days')), [ref('TCH-001', site_type='all'),
                                        ref('TCH-004', scope='global')]),
        item('类型分布', ' / '.join('%s %s 课时' % (KIND_LABEL[k], num(
            (val(rows, 'TCH-002', kind=KIND_LABEL[k], site_type='all') or {}).get('count')))
            for k in KIND_LABEL), [ref('TCH-002', site_type='all')]),
        item('分钟口径', '课时分钟数合计 %s（按导入节次时长求和；默认 45 分钟与真实时长无法区分，'
             '涉及 %s 个占用单元）' % (num(tch3.get('minutes')), num(tch3.get('default_slot_minutes'))),
             [ref('TCH-003', site_type='all')]),
        item('教室覆盖', '本月有课教室 %s 间 / 已导入教室 %s 间' % (
            num(tch8.get('used_rooms')), num(tch8.get('available_rooms'))),
             [ref('TCH-008', site_type='all')]),
        item('剔除单元', '版式行 %s、未映射教室 %s、未处理冲突 %s、其他 %s' % (
            num(excl.get('layout')), num(excl.get('unknown_room')), num(excl.get('conflict')),
            num(excl.get('other'))), [ref('TCH-001-EXCLUDED', scope='global')]),
    ]
    dates = sorted(set(r['dimension'].get('date') for r in rows if r['metric_id'] == 'TCH-005'))
    body = []
    for d in dates:
        v = val(rows, 'TCH-005', date=d) or {}
        r = pick(rows, 'TCH-005', date=d)
        body.append([d, num(v.get('media')), num(v.get('lab')), num(v.get('unallocated')),
                     num(v.get('total')), status_label(r)])
    tables = [table('逐日课时表', ['日期', '多媒体', '机房', '其他区域', '合计', '数据状态'], body,
                    [ref('TCH-005')],
                    '「—」表示排课未导入（缺失），不是 0 课时；「0 + 人工确认」表示已确认无课。')]
    return _chapter('ch3', items, tables, _narrs(nav, cite, 'ch3'))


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
    ]
    fault_rows = [r for r in rows if r['metric_id'] == 'OPS-007'
                  and r['dimension'].get('site_type') == 'media']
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
    cand_rows = [r for r in rows if r['metric_id'] == 'OPS-009']
    cbody = []
    for r in cand_rows:
        e = r['effective'] or {}
        cbody.append([SITE_LABEL.get(r['dimension'].get('site_type')), e.get('rank'), e.get('room'),
                      e.get('fault_group'), num(e.get('count')), num(e.get('affected_rooms')),
                      num(e.get('downtime_minutes')) + ('' if e.get('downtime_known') else '（未记录）'),
                      e.get('latest_date'), '待人工确认'])
    tables.append(table('典型问题候选', ['区域', '排名', '教室/地点', '故障组', '次数', '涉及教室',
                                   '停机时长(分)', '最近日期', '确认状态'], cbody,
                        [ref('OPS-009')],
                        '由系统按次数 → 涉及教室 → 停机时长 → 最近日期自动推荐，'
                        '人工确认或替换不改变 OPS-005 / OPS-007 的数字。'))
    ops11 = val(rows, 'OPS-011', scope='global') or {}
    fields = ops11.get('fields') or {}
    ibody = []
    for field, label in (('teaching_interrupted', '教学中断'), ('downtime_minutes', '停机时长'),
                         ('affected_classes', '影响班级'), ('affected_rooms', '影响教室'),
                         ('major_incident', '重大事件')):
        st = fields.get(field) or {}
        ibody.append([label, num(st.get('known')), num(st.get('unknown')),
                      num(st.get('yes')) if st.get('yes') is not None else '—',
                      num(st.get('sum')) if st.get('sum') is not None else '—'])
    tables.append(table('影响字段完整性', ['字段', '已填写', '未填写', '发生次数', '合计'], ibody,
                        [ref('OPS-011', scope='global')], '未填写不为 0，合计仅统计已填写记录。'))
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
    mbody = []
    for r in sorted((x for x in rows if x['metric_id'] == 'MAT-001'),
                    key=lambda x: -(x['effective'] or {}).get('quantity', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), num(e.get('quantity')), '—',
                      r['dimension'].get('unit'), '%s 条' % num(e.get('records')),
                      '已确认（精确）'])
    for r in sorted((x for x in rows if x['metric_id'] == 'MAT-002'),
                    key=lambda x: -(x['effective'] or {}).get('quantity_max', 0)):
        e = r['effective'] or {}
        mbody.append([r['dimension'].get('material_name'), '—',
                      '%s — %s' % (num(e.get('quantity_min')), num(e.get('quantity_max'))),
                      r['dimension'].get('unit'), '%s 条' % num(e.get('records')),
                      ('估算：' + (e.get('formula') or '未填写公式'))])
    tables = [table('耗材明细（仅已确认记录）', ['名称', '精确数量', '估算范围', '单位', '记录数', '依据/状态'],
                    mbody, [ref('MAT-001'), ref('MAT-002')],
                    '精确值与估算区间分列，不把估算写成精确。')]
    mat3 = val(rows, 'MAT-003-MERGED', scope='global') or {}
    if mat3.get('combinable'):
        items.append(item('耗材合计范围', '%s — %s %s' % (num(mat3.get('total_min')),
                       num(mat3.get('total_max')), mat3.get('report_unit')),
                          [ref('MAT-003-MERGED', scope='global')]))
    ubody = []
    for r in [x for x in rows if x['metric_id'] == 'MAT-003' and x['effective']]:
        e = r['effective'] or {}
        ubody.append([r['dimension'].get('report_unit'), num(e.get('exact_total')),
                      '%s — %s' % (num(e.get('estimated_min')), num(e.get('estimated_max'))),
                      '%s — %s' % (num(e.get('total_min')), num(e.get('total_max'))),
                      '未配置换算 %s 条' % num(e.get('unconfigured_conversion'))
                      if e.get('unconfigured_conversion') else '换算已配置'])
    tables.append(table('耗材按报表单位分组', ['报表单位', '精确合计', '估算区间', '合计范围', '换算状态'],
                        ubody, [ref('MAT-003')],
                        mat3.get('reason') or '单位统一，可给出合计范围。'))
    abody = []
    for r in [x for x in rows if x['metric_id'] == 'MAT-005']:
        e = r['effective'] or {}
        abody.append([r['dimension'].get('asset_category'), num(e.get('events')),
                      '；'.join('%s %s' % (num(q), u) for u, q in
                                sorted((e.get('quantity_by_unit') or {}).items()))])
    mat4 = val(rows, 'MAT-004', scope='global', unit='ALL') or {}
    items.append(item('关键设备更换', '已确认 %s 件；待确认候选 %s 件；与安装项目关键字重叠 %s 件' % (
        num(mat4.get('events')), num(mat4.get('pending')), num(mat4.get('overlapInstallItem'))),
        [ref('MAT-004', scope='global', unit='ALL')]))
    tables.append(table('关键设备更换分类', ['设备类别', '更换事件', '数量（按单位）'], abody,
                        [ref('MAT-005')],
                        '关键设备清单由「关键字字典」维护（15 项）；台账快照不能证明本月发生更换，'
                        '只有已确认的更换记录计入。'))
    items.append(item('明确排除', '采购数量、库存备件、安装支持设备、第三方测试设备不计入耗材与关键设备使用量。',
                      [ref('MAT-004', scope='global', unit='ALL'), ref('SPC-002')]))
    return _chapter('ch5', items, tables, _narrs(nav, cite, 'ch5'))


def _ch6(rows, month, nav, cite):
    spc1 = val(rows, 'SPC-001', scope='sessions') or {}
    spc2 = [r for r in rows if r['metric_id'] == 'SPC-002' and r['effective']]
    spc4 = val(rows, 'SPC-004', scope='events') or {}
    spc5 = val(rows, 'SPC-005', scope='events') or {}
    spc6 = val(rows, 'SPC-006', scope='events') or {}
    spc7 = val(rows, 'SPC-007', scope='events') or {}
    ibody = []
    for r in [x for x in rows if x['metric_id'] == 'SPC-003']:
        e = r['effective'] or {}
        ibody.append([r['dimension'].get('item_name'), r['dimension'].get('location'),
                      num(e.get('quantity')), e.get('unit'), '%s 条' % num(e.get('records'))])
    tables = [table('安装项目分布明细', ['设备/项目', '地点', '数量', '单位', '明细条数'], ibody,
                    [ref('SPC-003')], '数量为实际安装并审验通过的数量。')]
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


def _ch7(rows, month, nav, cite, sources, issues, adjustments, run):
    dq1 = val(rows, 'DQ-001', scope='global') or {}
    dq2 = val(rows, 'DQ-002', scope='global') or {}
    dq3 = val(rows, 'DQ-003', scope='global') or {}
    dq4 = val(rows, 'DQ-004', scope='global') or {}
    dq5 = val(rows, 'DQ-005', scope='summary') or {}
    dq6 = val(rows, 'DQ-006', scope='global') or {}
    dq7 = val(rows, 'DQ-007', scope='global') or {}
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
        item('证据完整性', '需证据记录 %s 条，证据完整 %s 条' % (num(dq4.get('requiring')),
             num(dq4.get('complete'))), [ref('DQ-004', scope='global')]),
        item('AI 文字状态', '章节文字 %s 段，引用有效 %s 段；审核状态：%s' % (
            num(dq7.get('sections')), num(dq7.get('with_valid_refs')),
            '草稿待审' if not dq7.get('reviewed') else '已审核'), [ref('DQ-007', scope='global')]),
    ]
    sbody = [[s.get('source_type'), s.get('source_name'), s.get('imported_at'),
              s.get('parser_version') or '—', num(s.get('row_count')), num(s.get('skipped_count')),
              num(s.get('failed_count')), s.get('min_date'), s.get('max_date')]
             for s in sources]
    tables = [table('数据来源与导入批次', ['来源类型', '文件/来源', '导入时间', '解析器版本', '行数',
                                     '跳过', '失败', '最早日期', '最晚日期'], sbody, [],
                    '来源清单在生成时固化，导出与证据包读取同一快照。')]
    ibody = [[i.get('severity'), i.get('issue_type'), i.get('metric_id') or '—',
              (i.get('detail') or '')[:120], i.get('status')] for i in issues]
    tables.append(table('缺失、重复、未分类与冲突', ['级别', '类型', '关联指标', '说明', '状态'], ibody,
                        [ref('DQ-002', scope='global'), ref('DQ-003', scope='global')],
                        '未分类明细：' + '、'.join('%s %s' % (k, v) for k, v in
                                                  sorted((dq3 or {}).items()) if v)))
    rbody = [[r['metric_id'], r['dimension'].get('rule'), '通过' if (r['effective'] or {}).get('pass')
              else '未通过', json.dumps((r['effective'] or {}).get('detail'), ensure_ascii=False)[:160]]
             for r in rows if r['metric_id'] == 'DQ-005' and r['dimension'].get('rule')]
    tables.append(table('对账结果', ['指标', '规则', '结果', '明细'], rbody,
                        [ref('DQ-005', scope='summary')],
                        '通过 %s / 共 %s；未通过规则为发布阻塞项。' % (
                            num(dq5.get('passed')), num(dq5.get('total')))))
    abody = [[a.get('metric_id'), a.get('dimension_json'), a.get('adjustment_mode'),
              a.get('before_json'), a.get('after_json'), a.get('reason'),
              REVIEW_LABEL.get(a.get('review_status'), a.get('review_status')), a.get('created_by'),
              '本版生效' if a.get('applied') else '未生效'] for a in adjustments]
    tables.append(table('人工补充与调整',
                        ['指标', '维度', '方式', '原始值', '调整值', '原因', '审核', '填写人',
                         '本版状态'],
                        abody, [ref('DQ-006', scope='global')],
                        '本月调整：已批准 %s、待审 %s、未命中指标 %s；'
                        '原始工单、原始排课与原始配件记录均未被修改。' % (
                            num(dq6.get('approved')), num(dq6.get('pending')),
                            num(dq6.get('unmatched')))))
    return _chapter('ch7', items, tables, _narrs(nav, cite, 'ch7'))
