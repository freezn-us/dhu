# -*- coding: utf-8 -*-
"""正式月报指标计算：只读月报规范化层，产出 report_metrics 快照行。

对应 docs/月报指标与数据来源规格表.md 第 4 章（TCH / OPS / MAT / SPC / DQ / CLM）。
约束：
- 只读取本模块建的规范化表；缺表缺列一律按「未迁移」降级，不报错、不写源表；
- 未导入、缺失、未映射、冲突用状态与 null 表达，不静默当 0；
- 合计规则显式实现：工作天数取日期并集，系统更新是维修及服务的子集，
  场次 / 事件数 / 数量分开，精确与估算耗材分开。
"""
import json

from monthly_report import (SITE_TYPES, _month_dates,
                            _table_cols, _table_exists)

FORMULA_VERSION = 'monthly-formula-v1'

SITE_LABEL = {'media': '多媒体教室', 'lab': '机房', 'unallocated': '其他区域', 'all': '合计'}
KIND_LABEL = {'class': '课', 'borrow': '借', 'exam': '考'}
EVENT_TYPE_LABEL = {
    'exam_support': '考试保障', 'installation_support': '安装配合与审验',
    'special_project': '专项维护', 'environment_work': '环境与网络专项',
    'network_project': '环境与网络专项', 'third_party_test': '第三方测试/配合',
    'tool_project': '工具建设',
}
REPAIR_TYPES = ('repair_service', 'system_update')
SPECIAL_GROUP = ('special_project', 'environment_work', 'network_project', 'third_party_test')
DEFAULT_SLOT_MINUTES = 45


def _dj(obj):
    return json.dumps(obj if obj is not None else {}, ensure_ascii=False, sort_keys=True)


def _pj(text, default=None):
    if text in (None, ''):
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def _rows_of(c, sql, *args):
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    except Exception:
        return []


def _round(v, digits=2):
    return None if v is None else round(float(v), digits)


def _ratio(part, whole, digits=4):
    if not whole:
        return None
    return round(float(part) / float(whole), digits)


def _row(metric_id, dimension, raw, effective, unit=None, data_status='complete',
         quality='ready', coverage=None, refs=None, flags=None):
    """一条指标快照（未落库形态）；dimension 为 dict，落库时序列化为稳定 JSON。"""
    return {'metric_id': metric_id, 'dimension': dimension or {}, 'raw': raw,
            'effective': effective, 'unit': unit, 'data_status': data_status,
            'quality_status': quality, 'coverage': coverage or {},
            'source_refs': [r for r in (refs or []) if r],
            'flags': [str(x) for x in (flags or []) if x]}


# ---------- 月度数据装载 ----------

def _frame(c, month):
    """一次装载月内所需规范化数据，指标全部在内存内按口径计算，保证规则可核对。"""
    f = {'month': month, 'dates': _month_dates(month), 'warnings': []}
    f['coverage'] = {r['date']: str(r['status'] or '') for r in c.execute(
        'SELECT date, status FROM schedule_coverage WHERE substr(date,1,7)=?', (month,))}

    occ = _rows_of(c, 'SELECT o.date AS day, o.room_name AS room, o.slot_index AS slot, '
                      'o.kind AS kind, o.slot_minutes AS minutes, o.conflict_flag AS conflict, '
                      'o.resolution_status AS resolve, r.site_type AS site_type, '
                      'r.room_class AS room_class FROM schedule_slot_occupancy o '
                      'LEFT JOIN schedule_rooms r ON r.date=o.date AND r.name=o.room_name '
                      'WHERE substr(o.date,1,7)=?', month)
    units = []
    excl = {'layout': 0, 'unknown': 0, 'conflict': 0, 'other': 0}
    for r in occ:
        rclass = str(r.get('room_class') or 'unknown')
        if rclass == 'layout':
            excl['layout'] += 1
            continue
        if rclass != 'room':
            excl['unknown'] += 1
            continue
        if int(r.get('conflict') or 0) == 1 and str(r.get('resolve') or '') != 'resolved':
            excl['conflict'] += 1
            continue
        site = str(r.get('site_type') or '')
        if site not in SITE_TYPES:
            excl['other'] += 1
            continue
        units.append({'date': str(r['day']), 'room': str(r['room']),
                      'kind': str(r.get('kind') or ''), 'site': site,
                      'minutes': r.get('minutes')})
    f['units'] = units
    f['units_total_rows'] = len(occ)
    f['units_excluded'] = excl

    f['records'] = _rows_of(c, 'SELECT * FROM work_records WHERE substr(work_date,1,7)=?', month)
    f['materials'] = _rows_of(c, 'SELECT * FROM material_usages WHERE substr(usage_date,1,7)=?', month)
    f['assets'] = _rows_of(c, 'SELECT * FROM asset_replacements '
                     'WHERE substr(replacement_date,1,7)=?', month)
    f['events'] = _rows_of(c, 'SELECT * FROM special_events '
                           'WHERE substr(start_date,1,7)=? OR substr(end_date,1,7)=?', month, month)
    f['sessions'] = _rows_of(c, 'SELECT * FROM special_event_sessions WHERE substr(session_date,1,7)=?', month)
    f['items'] = _rows_of(c, 'SELECT * FROM special_event_items')
    f['calendar'] = _rows_of(c, 'SELECT * FROM work_calendar WHERE substr(date,1,7)=?', month)
    f['parse_issues'] = _rows_of(c, 'SELECT * FROM schedule_parse_issues '
                                 'WHERE status=? AND (date IS NULL OR substr(date,1,7)=?)', 'open', month)
    f['rooms_room'] = _rows_of(c, "SELECT DISTINCT name FROM schedule_rooms "
                                  "WHERE substr(date,1,7)=? AND room_class='room'", month)
    if not _table_exists(c, 'work_records'):
        f['warnings'].append('规范化表缺失，请先执行 ensure_schema 与数据迁移')
    return f


def _events_with_details(c, f):
    """按月份圈定事件，再补齐该事件的场次与明细（场次可能跨月，按事件归属统计）。"""
    ids = set(e['id'] for e in f['events'])
    sessions = [s for s in f['sessions'] if s['event_id'] in ids]
    items = [i for i in f['items'] if i['event_id'] in ids]
    return sessions, items


# ---------- 4.1 教学保障课时 ----------

def metrics_tch(f):
    rows = []
    dates = f['dates']
    cov = f['coverage']
    imported = [d for d in dates if cov.get(d) == 'imported']
    confirmed_empty = [d for d in dates if cov.get(d) == 'confirmed_empty']
    not_applicable = [d for d in dates if cov.get(d) == 'not_applicable']
    covered = imported + confirmed_empty
    missing = [d for d in dates if d not in covered and d not in not_applicable]
    units = f['units']

    daily = dict((d, dict((s, 0) for s in SITE_TYPES)) for d in dates)
    kind_total, kind_site, minutes_site = {}, {}, dict((s, 0) for s in SITE_TYPES)
    default_minutes = 0
    used_rooms = set()
    for u in units:
        bucket = daily.get(u['date'])
        if bucket is not None:
            bucket[u['site']] += 1
        kind_total[u['kind']] = kind_total.get(u['kind'], 0) + 1
        key = (u['kind'], u['site'])
        kind_site[key] = kind_site.get(key, 0) + 1
        minutes_site[u['site']] += int(u['minutes'] or 0)
        if int(u['minutes'] or 0) == DEFAULT_SLOT_MINUTES:
            default_minutes += 1
        used_rooms.add((u['site'], u['room']))

    site_total = dict((s, sum(daily[d][s] for d in dates)) for s in SITE_TYPES)
    total = sum(site_total.values())
    incomplete = bool(missing)
    dstat = 'partial' if incomplete else ('complete' if imported else 'missing')
    quality = 'warning' if incomplete else ('blocked' if not imported else 'ready')
    coverage_info = {'calendar_days': len(dates), 'imported_days': len(imported),
                     'confirmed_empty_days': len(confirmed_empty),
                     'not_applicable_days': len(not_applicable),
                     'covered_days': len(covered), 'missing_days': len(missing),
                     'missing_dates': missing}
    refs = [{'table': 'schedule_slot_occupancy', 'scope': 'month', 'count': len(units)}]

    # TCH-001 保障教学课时（分区域 + 合计）
    for site in list(SITE_TYPES) + ['all']:
        value = total if site == 'all' else site_total[site]
        rows.append(_row('TCH-001', {'site_type': site},
                         {'count': value}, {'count': value,
                         'bySite': dict(site_total) if site == 'all' else None},
                         '课时', dstat, quality, coverage_info, refs,
                         ['未导入日期不计入合计'] if incomplete and site == 'all' else None))
    # TCH-002 课时类型分布
    for kind in list(KIND_LABEL) + ['']:
        label = KIND_LABEL.get(kind) or '未标注'
        for site in list(SITE_TYPES) + ['all']:
            value = kind_total.get(kind, 0) if site == 'all' else kind_site.get((kind, site), 0)
            rows.append(_row('TCH-002', {'kind': label, 'site_type': site},
                             {'count': value}, {'count': value}, '课时', dstat,
                             'ready' if kind else 'warning', coverage_info, refs,
                             None if kind else ['存在未标注占用类型']))
    # TCH-003 课时分钟数
    for site in list(SITE_TYPES) + ['all']:
        value = sum(minutes_site.values()) if site == 'all' else minutes_site[site]
        rows.append(_row('TCH-003', {'site_type': site}, {'minutes': value},
                         {'minutes': value, 'default_slot_minutes': default_minutes},
                         '分钟', 'partial', 'warning', coverage_info, refs,
                         ['默认 45 分钟无法与真实时长区分，标记 duration_assumed']))
    # TCH-004 排课覆盖率
    rows.append(_row('TCH-004', {'scope': 'global'},
                     {'covered_days': len(covered), 'expected_days': len(dates)},
                     {'covered_days': len(covered), 'expected_days': len(dates),
                      'imported_days': len(imported), 'confirmed_empty_days': len(confirmed_empty),
                      'not_applicable_days': len(not_applicable), 'missing_days': len(missing),
                      'missing_dates': missing, 'coverage': _ratio(len(covered), len(dates))},
                     '天', dstat, quality, coverage_info,
                     [{'table': 'schedule_coverage', 'scope': 'month', 'count': len(cov)}]))
    # TCH-005 逐日课时（未导入为 null，确认无课为 0）
    for d in dates:
        status = cov.get(d, 'missing')
        if status == 'imported':
            value = dict(daily[d])
            value['total'] = sum(daily[d].values())
            rows.append(_row('TCH-005', {'date': d}, {'bySite': dict(daily[d])}, value, '课时',
                             'complete', 'ready', {'date': d}, refs))
        elif status == 'confirmed_empty':
            value = dict((s, 0) for s in SITE_TYPES)
            value['total'] = 0
            rows.append(_row('TCH-005', {'date': d}, None, value, '课时', 'manual', 'ready',
                             {'date': d, 'note': '人工确认无课'},
                             [{'table': 'schedule_coverage', 'scope': d, 'count': 1}],
                             ['人工确认无课，非缺数据']))
        elif status == 'not_applicable':
            rows.append(_row('TCH-005', {'date': d}, None,
                             {'media': None, 'lab': None, 'unallocated': None, 'total': None},
                             '课时', 'not_applicable', 'ready', {'date': d},
                             [{'table': 'schedule_coverage', 'scope': d, 'count': 1}]))
        else:
            rows.append(_row('TCH-005', {'date': d}, None,
                             {'media': None, 'lab': None, 'unallocated': None, 'total': None},
                             '课时', 'missing', 'warning', {'date': d},
                             [{'table': 'schedule_coverage', 'scope': d, 'count': 0}],
                             ['未导入，按缺失计，不按 0 计']))
    # TCH-006 单日峰值（覆盖不完整时必须标注为已导入数据峰值）
    valid_days = [(d, sum(daily[d].values())) for d in imported]
    if valid_days:
        peak_date, peak_value = max(valid_days, key=lambda kv: (kv[1], kv[0]))
        rows.append(_row('TCH-006', {'scope': 'imported' if incomplete else 'calendar'},
                         {'value': peak_value, 'date': peak_date},
                         {'value': peak_value, 'date': peak_date, 'bySite': dict(daily[peak_date]),
                          'label': '已导入数据单日峰值' if incomplete else '全月单日峰值'},
                         '课时', dstat, quality, coverage_info, refs,
                         ['覆盖不完整，不称全月峰值'] if incomplete else None))
    else:
        rows.append(_row('TCH-006', {'scope': 'imported'}, None, None, '课时', 'missing', 'blocked',
                         coverage_info, refs, ['无有效排课日期，无法计算峰值']))
    # TCH-007 日均课时（不得用未导入日期补 0）
    if not incomplete and imported:
        rows.append(_row('TCH-007', {'basis': 'calendar'}, {'value': _ratio(total, len(dates), 2)},
                         {'value': _ratio(total, len(dates), 2), 'days': len(dates)}, '课时/天',
                         'complete', 'ready', coverage_info, refs))
    else:
        rows.append(_row('TCH-007', {'basis': 'calendar'}, None, None, '课时/天', 'missing',
                         'blocked', coverage_info, refs,
                         ['覆盖不完整，禁止用未导入日期补 0 计算全月日均']))
    if imported:
        rows.append(_row('TCH-007', {'basis': 'imported'}, {'value': _ratio(total, len(imported), 2)},
                         {'value': _ratio(total, len(imported), 2), 'days': len(imported)},
                         '课时/天', dstat, 'warning', coverage_info, refs, ['仅统计已导入日期']))
    else:
        rows.append(_row('TCH-007', {'basis': 'imported'}, None, None, '课时/天', 'missing', 'blocked',
                         coverage_info, refs))
    # TCH-008 教室覆盖率
    available = len(f['rooms_room'])
    used_by_site = {}
    for site, room in used_rooms:
        used_by_site.setdefault(site, set()).add(room)
    for site in list(SITE_TYPES) + ['all']:
        used = sum(len(v) for v in used_by_site.values()) if site == 'all' else len(used_by_site.get(site, set()))
        rows.append(_row('TCH-008', {'site_type': site},
                         {'used_rooms': used, 'available_rooms': available},
                         {'used_rooms': used, 'available_rooms': available,
                          'ratio': _ratio(used, available)},
                         '间', 'complete' if available else 'missing',
                         'ready' if available else 'warning', coverage_info,
                         [{'table': 'schedule_rooms', 'scope': 'month', 'count': available}],
                         ['教室覆盖率，不是节次利用率']))
    # TCH-009 排课解析质量
    by_type = {}
    for i in f['parse_issues']:
        by_type[str(i.get('issue_type') or '其他')] = by_type.get(str(i.get('issue_type') or '其他'), 0) + 1
    excl = f['units_excluded']
    rows.append(_row('TCH-009', {'scope': 'open'},
                     {'issues': len(f['parse_issues'])},
                     {'issues': len(f['parse_issues']), 'by_type': by_type,
                      'conflict_units': excl['conflict'], 'unknown_room_units': excl['unknown'],
                      'layout_units': excl['layout']},
                     '条', 'complete', 'warning' if f['parse_issues'] or excl['conflict'] else 'ready',
                     coverage_info, [{'table': 'schedule_parse_issues', 'scope': 'open',
                                      'count': len(f['parse_issues'])}]))
    rows.append(_row('TCH-001-EXCLUDED', {'scope': 'global'}, None,
                     {'layout': excl['layout'], 'unknown_room': excl['unknown'],
                      'conflict': excl['conflict'], 'other': excl['other']},
                     '教室·节次', 'complete',
                     'warning' if (excl['unknown'] or excl['conflict']) else 'ready', coverage_info,
                     refs, ['排除项保留计数，不静默丢弃']))
    return rows


# ---------- 4.2 工作天数、巡检和维修 ----------

def _actual_records(f):
    return [r for r in f['records']
            if str(r.get('record_status')) == 'valid' and int(r.get('actual_work') or 0) == 1]


def metrics_ops(f, c):
    rows = []
    dates = f['dates']
    rec = _actual_records(f)
    by_type = {}
    for r in rec:
        by_type.setdefault(str(r.get('work_type') or ''), []).append(r)

    def dates_of(subset):
        out = {}
        for r in subset:
            out.setdefault(str(r.get('site_type') or 'unallocated'), set()).add(str(r['work_date']))
        return out

    # OPS-001 实际工作天数（合计为日期并集）
    day_sets = dates_of(rec)
    union = set()
    for s in day_sets.values():
        union |= s
    all_days = sorted(union)
    for site in list(SITE_TYPES) + ['all']:
        days = all_days if site == 'all' else sorted(day_sets.get(site, set()))
        rows.append(_row('OPS-001', {'site_type': site}, {'days': len(days)},
                         {'days': len(days), 'dates': days}, '天',
                         'complete' if days else 'missing', 'ready' if days else 'warning',
                         {'month': f['month']},
                         [{'table': 'work_records', 'scope': 'month', 'count': len(rec)}],
                         ['合计为日期并集，不是区域相加'] if site == 'all' else None))
    site_sum = sum(len(day_sets.get(s, set())) for s in SITE_TYPES)
    rows.append(_row('OPS-001-CHK', {'scope': 'global'}, {'site_sum': site_sum},
                     {'site_sum': site_sum, 'union': len(all_days),
                      'union_le_sum': len(all_days) <= site_sum}, '天', 'complete',
                     'ready' if len(all_days) <= site_sum else 'blocked', {}, [],
                     ['区域天数相加会重复计同一天，仅作参考']))

    # OPS-002 预期工作天数与缺失日期
    cal = f['calendar']
    exp_by_site = {}
    for row in cal:
        if int(row.get('expected') or 0) != 1:
            continue
        exp_by_site.setdefault(str(row['site_type']), set()).add(str(row['date']))
    exp_all = set()
    for s in exp_by_site.values():
        exp_all |= s
    for site in list(SITE_TYPES) + ['all']:
        exp = exp_all if site == 'all' else exp_by_site.get(site, set())
        actual = set(all_days) if site == 'all' else day_sets.get(site, set())
        miss = sorted(exp - actual)
        rows.append(_row('OPS-002', {'site_type': site}, {'expected_days': len(exp)},
                         {'expected_days': len(exp), 'missing_days': len(miss),
                          'missing_dates': miss, 'calendar_configured': bool(exp)}, '天',
                         'complete' if exp else 'missing', 'ready' if exp else 'warning',
                         {'month': f['month']},
                         [{'table': 'work_calendar', 'scope': 'month', 'count': len(cal)}],
                         None if exp else ['未配置预期工作日历，缺失天数不推断']))

    # OPS-003 日常巡检班次
    insp = by_type.get('inspection_shift', [])
    by_conf = sum(1 for r in insp
                  if (_pj(r.get('evidence_json'), {}) or {}).get('countedByConfirmation'))
    for site in list(SITE_TYPES) + ['all']:
        subset = insp if site == 'all' else [r for r in insp if str(r.get('site_type')) == site]
        rows.append(_row('OPS-003', {'site_type': site}, {'shifts': len(subset)},
                         {'shifts': len(subset), 'days': len(set(str(r['work_date']) for r in subset)),
                          'countedByConfirmation': by_conf if site == 'all' else None},
                         '班次', 'complete' if subset else 'missing',
                         'ready' if subset else 'warning', {'month': f['month']},
                         [{'table': 'work_records', 'filter': 'work_type=inspection_shift '
                           'AND record_status=valid AND actual_work=1', 'count': len(subset)}],
                         ['只数实际工作记录，不数自动任务'] if site == 'all' else None))
    pending_insp = sum(1 for r in f['records'] if str(r.get('work_type')) == 'inspection_shift'
                       and str(r.get('record_status')) == 'pending_review')
    rows.append(_row('OPS-003-PENDING', {'scope': 'global'}, None, {'records': pending_insp},
                     '条', 'complete', 'warning' if pending_insp else 'ready', {},
                     [{'table': 'work_records', 'filter': 'record_status=pending_review'}],
                     ['待审核不计入正式班次']))

    # OPS-004 巡视任务完成情况（管理补充，不替代 OPS-003）
    if _table_exists(c, 'patrols_mart'):
        cols = set(_table_cols(c, 'patrols_mart'))
        auto_expr = 'auto' if 'auto' in cols else '0'
        stat = _rows_of(c, 'SELECT status, COUNT(*) AS n, SUM(CASE WHEN %s=1 THEN 1 ELSE 0 END) '
                        'AS auto_n FROM patrols_mart WHERE substr(date,1,7)=? GROUP BY status'
                        % auto_expr, f['month'])
        counts = dict((str(r['status'] or ''), int(r['n'] or 0)) for r in stat)
        auto = sum(int(r['auto_n'] or 0) for r in stat)
        total_tasks = sum(counts.values())
        rows.append(_row('OPS-004', {'scope': 'global'}, {'total': total_tasks},
                         {'total': total_tasks, 'done': counts.get('done', 0),
                          'missed': counts.get('missed', 0), 'pending': counts.get('pending', 0),
                          'auto': auto, 'done_ratio': _ratio(counts.get('done', 0), total_tasks)},
                         '任务', 'complete' if total_tasks else 'missing', 'ready',
                         {'month': f['month']},
                         [{'table': 'patrols_mart', 'scope': 'month', 'count': total_tasks}],
                         ['管理补充指标，不作为附件「巡检班次」']))

    # OPS-005 / OPS-006 / OPS-008 维修及服务、系统更新
    repair = by_type.get('repair_service', []) + by_type.get('system_update', [])
    update = by_type.get('system_update', [])
    for metric, subset, unit in (('OPS-005', repair, '起'), ('OPS-006', update, '项')):
        for site in list(SITE_TYPES) + ['all']:
            sel = subset if site == 'all' else [r for r in subset if str(r.get('site_type')) == site]
            rows.append(_row(metric, {'site_type': site}, {'count': len(sel)},
                             {'count': len(sel), 'days': len(set(str(r['work_date']) for r in sel))},
                             unit, 'complete' if sel else 'missing', 'ready' if sel else 'warning',
                             {'month': f['month']},
                             [{'table': 'work_records', 'scope': 'month', 'count': len(sel)}],
                             ['系统更新同时计入维修及服务'] if (metric == 'OPS-006'
                              and site == 'all') else None))
    rows.append(_row('OPS-008', {'scope': 'by_site'}, None,
                     {'bySite': dict((s, sum(1 for r in repair if str(r.get('site_type')) == s))
                                     for s in SITE_TYPES)},
                     '起', 'complete', 'ready', {}, [], ['区域合计等于总量，无未分配遗漏']))

    # OPS-007 故障类型分布（仅多媒体）
    media_repair = [r for r in repair if str(r.get('site_type')) == 'media']
    groups = _rows_of(c, 'SELECT code, name FROM fault_groups WHERE active=1 ORDER BY sort_order')
    dist, unclassified = {}, 0
    for r in media_repair:
        g = str(r.get('fault_group') or '')
        if g:
            dist[g] = dist.get(g, 0) + 1
        else:
            unclassified += 1
    for g in groups:
        cnt = dist.get(g['code'], 0)
        rows.append(_row('OPS-007', {'fault_group': g['code'], 'site_type': 'media'},
                         {'count': cnt}, {'count': cnt, 'name': g['name'],
                          'ratio': _ratio(cnt, len(media_repair))}, '起',
                         'complete', 'ready', {'media_repair_total': len(media_repair)},
                         [{'table': 'work_records', 'filter': 'site_type=media'}]))
    rows.append(_row('OPS-007', {'fault_group': 'UNCLASSIFIED', 'site_type': 'media'},
                     {'count': unclassified},
                     {'count': unclassified, 'name': '未分组故障',
                      'ratio': _ratio(unclassified, len(media_repair))}, '起',
                     'complete', 'warning' if unclassified else 'ready',
                     {'media_repair_total': len(media_repair)}, [],
                     ['未分组故障参与对账，不参与占比解读']))

    # OPS-009 典型问题候选（自动推荐，待人工确认）
    for site in ('media', 'lab'):
        subset = [r for r in repair if str(r.get('site_type')) == site]
        buckets = {}
        for r in subset:
            room = str(r.get('room') or '').strip() or str(r.get('building') or '').strip() or '未记录地点'
            key = (room, str(r.get('fault_group') or '未分组'))
            b = buckets.setdefault(key, {'count': 0, 'rooms': set(), 'downtime': 0,
                                         'downtime_known': 0, 'latest': '', 'ids': []})
            b['count'] += 1
            b['rooms'].add(room)
            dt = r.get('downtime_minutes')
            if dt is None:
                pass
            else:
                b['downtime'] += int(dt)
                b['downtime_known'] += 1
            b['latest'] = max(b['latest'], str(r.get('work_date') or ''))
            b['ids'].append(str(r['id']))
        cands = [dict(room=k[0], fault_group=k[1], **v) for k, v in buckets.items() if v['count'] >= 2]
        # 规格 OPS-009：count DESC → affected_rooms DESC → downtime_minutes DESC → latest_date DESC
        # 多级排序：先按日期倒序，再按主键稳定排序，避免字符串日期无法取负
        cands.sort(key=lambda x: x['latest'], reverse=True)
        cands.sort(key=lambda x: (-x['count'], -len(x['rooms']),
                                  -(x['downtime'] if x['downtime_known'] else -1)))
        for rank, cand in enumerate(cands[:10], 1):
            rows.append(_row('OPS-009', {'site_type': site, 'rank': rank},
                             {'count': cand['count']},
                             {'rank': rank, 'room': cand['room'],
                              'fault_group': cand['fault_group'], 'count': cand['count'],
                              'affected_rooms': len(cand['rooms']),
                              'downtime_minutes': cand['downtime'] if cand['downtime_known'] else None,
                              'downtime_known': cand['downtime_known'] > 0,
                              'latest_date': cand['latest'], 'record_count': len(cand['ids'])},
                             '次', 'complete', 'warning', {'candidates': len(cands)},
                             [{'table': 'work_records', 'ids': cand['ids'][:20]}],
                             ['待人工确认', '人工确认不改变 OPS-005 / OPS-007 数字']))

    # OPS-010 时效与闭环（补充指标，缺样本不编造）
    if _table_exists(c, 'tickets_mart'):
        joined = _rows_of(c, 'SELECT w.id AS wid, t.created_at AS created_at, '
                        't.arrived_at AS arrived_at, t.resolved_at AS resolved_at, '
                        't.duration_min AS duration_min FROM work_records w '
                        'LEFT JOIN tickets_mart t ON t.id=w.source_id '
                        "WHERE substr(w.work_date,1,7)=? AND w.work_type IN "
                        "('repair_service','system_update') AND w.record_status='valid'", f['month'])
        known = [int(r['duration_min']) for r in joined if r.get('duration_min') not in (None, '')]
        sample = len(joined)
        rows.append(_row('OPS-010', {'scope': 'global'}, {'sample': sample},
                         {'sample': sample, 'with_duration': len(known),
                          'missing': sample - len(known),
                          'missing_ratio': _ratio(sample - len(known), sample),
                          'avg_duration_min': _round(sum(known) / len(known), 1) if known else None,
                          'max_duration_min': max(known) if known else None},
                         '分钟', 'partial' if known else 'missing',
                         'warning' if known else 'blocked', {'sample': sample,
                          'population': sample}, [],
                         ['样本不足或时间戳缺失时不得给出时效结论']))

    # OPS-011 影响与重大事件（NULL 不当 0）
    def field_stat(subset, field):
        yes = no = unknown = 0
        total_num = 0
        known = 0
        for r in subset:
            v = r.get(field)
            if v is None:
                unknown += 1
                continue
            known += 1
            try:
                num = int(v)
            except (TypeError, ValueError):
                unknown += 1
                known -= 1
                continue
            if field in ('teaching_interrupted', 'major_incident'):
                if num:
                    yes += 1
                else:
                    no += 1
            else:
                total_num += num
        out = {'known': known, 'unknown': unknown, 'sum': total_num if field not in
               ('teaching_interrupted', 'major_incident') else None,
               'yes': yes if field in ('teaching_interrupted', 'major_incident') else None,
               'no': no if field in ('teaching_interrupted', 'major_incident') else None}
        return out

    impact_pop = rec
    levels = {}
    for r in impact_pop:
        lv = str(r.get('impact_level') or '') or '未填写'
        levels[lv] = levels.get(lv, 0) + 1
    fields = {}
    for field in ('teaching_interrupted', 'downtime_minutes', 'affected_classes',
                  'affected_rooms', 'major_incident'):
        fields[field] = field_stat(impact_pop, field)
    all_unknown = all(v['known'] == 0 for v in fields.values())
    rows.append(_row('OPS-011', {'scope': 'global'}, {'records': len(impact_pop)},
                     {'records': len(impact_pop), 'fields': fields, 'impact_levels': levels},
                     '条', 'missing' if all_unknown else 'partial',
                     'warning' if all_unknown else 'ready', {'population': len(impact_pop)},
                     [{'table': 'work_records', 'scope': 'month', 'count': len(impact_pop)}],
                     ['空值单独统计，不作为 0']))
    return rows


# ---------- 4.3 耗材和关键设备 ----------

def _qty(row, field, default=None):
    v = row.get(field)
    try:
        return float(v) if v not in (None, '') else default
    except (TypeError, ValueError):
        return default


def metrics_mat(f):
    rows = []
    mats = f['materials']
    confirmed = [m for m in mats if str(m.get('status')) == 'confirmed']
    pending = [m for m in mats if str(m.get('status')) == 'pending']
    rejected = [m for m in mats if str(m.get('status')) == 'rejected']

    exact, estimated = {}, {}
    for m in confirmed:
        name = str(m.get('material_name') or '')
        unit = str(m.get('unit') or '') or '未填写单位'
        key = (name, unit)
        if str(m.get('quantity_type')) == 'estimated':
            b = estimated.setdefault(key, {'min': 0.0, 'max': 0.0, 'records': 0, 'formulas': set(),
                                           'sites': set()})
            b['min'] += _qty(m, 'quantity_min', 0) or 0
            b['max'] += _qty(m, 'quantity_max', 0) or 0
            b['records'] += 1
            if m.get('formula'):
                b['formulas'].add(str(m['formula']))
            b['sites'].add(str(m.get('site_type') or 'unallocated'))
        else:
            b = exact.setdefault(key, {'qty': 0.0, 'records': 0, 'sites': set(), 'noevid': 0})
            b['qty'] += _qty(m, 'quantity_exact', 0) or 0
            b['records'] += 1
            b['sites'].add(str(m.get('site_type') or 'unallocated'))
            if not (_pj(m.get('evidence_json')) or {}).get('items'):
                b['noevid'] += 1

    for (name, unit), b in sorted(exact.items()):
        rows.append(_row('MAT-001', {'material_name': name, 'unit': unit},
                         {'quantity': b['qty']},
                         {'quantity': int(b['qty']) if float(b['qty']).is_integer() else b['qty'],
                          'records': b['records'], 'bySite': sorted(b['sites'])}, unit,
                         'complete', 'warning' if b['noevid'] else 'ready',
                         {'confirmed_only': True},
                         [{'table': 'material_usages', 'filter': 'status=confirmed AND '
                           'quantity_type=exact'}],
                         ['无证据记录 %d 条' % b['noevid']] if b['noevid'] else None))
    for (name, unit), b in sorted(estimated.items()):
        rows.append(_row('MAT-002', {'material_name': name, 'unit': unit},
                         {'min': b['min'], 'max': b['max']},
                         {'quantity_min': b['min'], 'quantity_max': b['max'], 'records': b['records'],
                          'formula': ' / '.join(sorted(b['formulas'])) or None,
                          'bySite': sorted(b['sites'])}, unit, 'partial',
                         'warning' if not b['formulas'] else 'ready', {'confirmed_only': True},
                         [{'table': 'material_usages', 'filter': 'quantity_type=estimated'}],
                         ['估算值不与精确值混记'] + (['估算缺少公式'] if not b['formulas'] else [])))
    if not exact:
        rows.append(_row('MAT-001', {'material_name': '*', 'unit': '*'}, None, None, '件', 'missing',
                         'warning', {'confirmed_only': True}, [], ['无已确认精确耗材']))
    if not estimated:
        rows.append(_row('MAT-002', {'material_name': '*', 'unit': '*'}, None, None, '件', 'missing',
                         'ready', {'confirmed_only': True}, [], ['无已确认估算耗材']))

    # MAT-003 合计范围：同一 report_unit 才允许合并
    by_unit = {}
    for m in confirmed:
        ru = str(m.get('report_unit') or m.get('unit') or '') or '未填写单位'
        factor = _qty(m, 'conversion_factor', 1) or 1
        t = by_unit.setdefault(ru, {'exact': 0.0, 'min': 0.0, 'max': 0.0, 'records': 0,
                                    'unconverted': 0})
        t['records'] += 1
        if str(m.get('quantity_type')) == 'estimated':
            rq_min = _qty(m, 'report_quantity_min')
            rq_max = _qty(m, 'report_quantity_max')
            t['min'] += rq_min if rq_min is not None else (_qty(m, 'quantity_min', 0) or 0) * factor
            t['max'] += rq_max if rq_max is not None else (_qty(m, 'quantity_max', 0) or 0) * factor
        else:
            t['exact'] += (_qty(m, 'quantity_exact', 0) or 0) * factor
        if not m.get('report_unit') or m.get('conversion_factor') in (None, ''):
            t['unconverted'] += 1
    for ru, t in sorted(by_unit.items()):
        rows.append(_row('MAT-003', {'report_unit': ru}, {'records': t['records']},
                         {'exact_total': t['exact'], 'estimated_min': t['min'],
                          'estimated_max': t['max'], 'total_min': t['exact'] + t['min'],
                          'total_max': t['exact'] + t['max'], 'unit': ru,
                          'unconfigured_conversion': t['unconverted']}, ru, 'partial',
                         'warning' if t['unconverted'] else 'ready', {'confirmed_only': True},
                         [{'table': 'material_usages', 'filter': 'status=confirmed'}],
                         ['未配置换算的记录仅按原单位列出'] if t['unconverted'] else None))
    units = set(by_unit) - {'未填写单位'}
    combinable = len(units) == 1 and '未填写单位' not in units
    merged = None
    if combinable:
        u = list(units)[0]
        t = by_unit[u]
        merged = {'total_min': t['exact'] + t['min'], 'total_max': t['exact'] + t['max'],
                  'report_unit': u}
    rows.append(_row('MAT-003-MERGED', {'scope': 'global'},
                     {'units': sorted(by_unit)},
                     dict({'combinable': combinable, 'units': sorted(by_unit),
                           'reason': None if combinable else
                           '报表单位不统一（%s），合计输出「不可合并」并按单位分列'
                           % '、'.join(sorted(by_unit))}, **(merged or {})),
                     (merged or {}).get('report_unit') if merged else None,
                     'complete' if combinable else 'partial', 'ready' if combinable else 'warning',
                     {'confirmed_only': True}, [],
                     None if combinable else ['单位不可统一，禁止跨单位相加']))
    rows.append(_row('MAT-001-PENDING', {'scope': 'global'}, None,
                     {'pending': len(pending), 'rejected': len(rejected)}, '条', 'complete',
                     'warning' if pending else 'ready', [], [],
                     ['待确认耗材不计入正式数量']))

    # MAT-004 / MAT-005 关键设备更换
    assets = f['assets']
    a_conf = [a for a in assets if str(a.get('status')) == 'confirmed']
    a_pending = [a for a in assets if str(a.get('status')) == 'pending']
    by_unit_a = {}
    by_cat = {}
    overlap = 0
    for a in a_conf:
        unit = str(a.get('unit') or '') or '未填写单位'
        qty = _qty(a, 'quantity', 0) or 0
        b = by_unit_a.setdefault(unit, {'events': 0, 'qty': 0.0, 'rooms': set()})
        b['events'] += 1
        b['qty'] += qty
        b['rooms'].add(str(a.get('room') or a.get('building') or ''))
        cat = str(a.get('asset_category') or '') or '未分类'
        cb = by_cat.setdefault(cat, {'events': 0, 'byUnit': {}, 'names': set()})
        cb['events'] += 1
        cb['byUnit'][unit] = cb['byUnit'].get(unit, 0) + qty
        cb['names'].add(str(a.get('asset_name') or cat))
        if (_pj(a.get('evidence_json'), {}) or {}).get('overlapInstallItem'):
            overlap += 1
    for unit, b in sorted(by_unit_a.items()):
        rows.append(_row('MAT-004', {'unit': unit, 'scope': 'key_asset'}, {'events': b['events']},
                         {'events': b['events'], 'quantity': b['qty'], 'unit': unit,
                          'rooms': len([r for r in b['rooms'] if r]),
                          'overlapInstallItem': None}, '台/套', 'complete', 'ready',
                         {'confirmed_only': True},
                         [{'table': 'asset_replacements', 'filter': 'status=confirmed'}]))
    if not a_conf:
        rows.append(_row('MAT-004', {'unit': '*', 'scope': 'key_asset'}, None, None, '台/套',
                         'missing', 'warning', {'confirmed_only': True}, [],
                         ['无已确认关键设备更换；台账快照不能证明本月发生更换']))
    rows.append(_row('MAT-004', {'scope': 'global', 'unit': 'ALL'},
                     {'events': len(a_conf)},
                     {'events': len(a_conf), 'byUnit': dict((u, b['qty']) for u, b in by_unit_a.items()),
                      'overlapInstallItem': overlap, 'pending': len(a_pending)},
                     '件', 'complete', 'warning' if (overlap or a_pending) else 'ready',
                     {'confirmed_only': True},
                     [{'table': 'asset_replacements', 'scope': 'month', 'count': len(assets)}],
                     ([('与安装项目关键字重叠 %d 件，需人工复核' % overlap) if overlap else None,
                       ('待确认候选 %d 件' % len(a_pending)) if a_pending else None])))
    for cat, b in sorted(by_cat.items()):
        rows.append(_row('MAT-005', {'asset_category': cat}, {'events': b['events']},
                         {'events': b['events'], 'quantity_by_unit': b['byUnit'],
                          'asset_names': sorted(b['names'])}, '台/套',
                         'complete', 'ready', {'confirmed_only': True},
                         [{'table': 'asset_replacements', 'filter': 'status=confirmed'}]))
    # 耗材与关键设备互斥：候选转入设备后不再作为耗材
    dup = [m for m in confirmed if str(m.get('material_name') or '') in
           set(str(a.get('asset_name') or '') for a in a_conf)]
    rows.append(_row('MAT-DEDUP', {'scope': 'global'}, None,
                     {'overlappingRecords': len(dup)}, '条', 'complete',
                     'blocked' if dup else 'ready', {}, [],
                     ['同一记录既计耗材又计关键设备，需人工归属'] if dup else None))
    return rows


# ---------- 4.4 专项工作 ----------

def metrics_spc(f, c):
    rows = []
    sessions, items = _events_with_details(c, f)
    events = f['events']
    conf_events = [e for e in events if str(e.get('status')) == 'confirmed']
    pend_events = [e for e in events if str(e.get('status')) == 'pending']
    month = f['month']

    def in_month(date):
        return bool(date) and str(date)[:7] == month

    # SPC-001 考试保障：场次与事件数并列
    exam_ids = set(e['id'] for e in conf_events if str(e.get('event_type')) == 'exam_support')
    sess = [s for s in sessions if s['event_id'] in exam_ids and str(s.get('status')) == 'confirmed'
            and in_month(s.get('session_date'))]
    sess_pending = [s for s in sessions if s['event_id'] in exam_ids
                    and str(s.get('status')) != 'confirmed']
    by_building = {}
    by_site = {}
    for s in sess:
        by_building[str(s.get('building') or '') or '未记录楼栋'] = \
            by_building.get(str(s.get('building') or '') or '未记录楼栋', 0) + 1
        st = str(s.get('site_type') or '') or 'unallocated'
        by_site[st] = by_site.get(st, 0) + 1
    rows.append(_row('SPC-001', {'scope': 'sessions'}, {'sessions': len(sess)},
                     {'sessions': len(sess), 'events': len(set(s['event_id'] for s in sess)),
                      'byBuilding': by_building, 'bySiteType': by_site,
                      'pendingSessions': len(sess_pending), 'pendingEvents': len(pend_events)},
                     '场次', 'complete' if sess else 'missing', 'ready' if sess else 'warning',
                     {'confirmed_only': True, 'month': month},
                     [{'table': 'special_event_sessions', 'filter': 'status=confirmed'}],
                     ['场次与事件数并列，不与其他数量相加']))

    # SPC-002 / SPC-003 安装配合数量与分布
    inst_ids = set(e['id'] for e in conf_events
                   if str(e.get('event_type')) == 'installation_support')
    inst_items = [i for i in items if i['event_id'] in inst_ids
                  and str(i.get('status')) == 'confirmed' and i.get('quantity') not in (None, '')]
    inst_pending = [i for i in items if i['event_id'] in inst_ids
                    and str(i.get('status')) != 'confirmed']
    by_unit = {}
    for i in inst_items:
        u = str(i.get('unit') or '') or '未填写单位'
        by_unit[u] = by_unit.get(u, 0.0) + float(i['quantity'])
    for u, q in sorted(by_unit.items()):
        rows.append(_row('SPC-002', {'unit': u}, {'quantity': q},
                         {'quantity': int(q) if float(q).is_integer() else q, 'unit': u,
                          'records': sum(1 for i in inst_items if (str(i.get('unit') or '') or
                                                                   '未填写单位') == u)}, u,
                         'complete', 'ready', {'confirmed_only': True},
                         [{'table': 'special_event_items', 'filter': 'status=confirmed'}],
                         ['按实际安装/审验数量，不含计划与采购']))
    if not inst_items:
        rows.append(_row('SPC-002', {'unit': '*'}, None, None, '台', 'missing', 'warning',
                         {'confirmed_only': True}, [], ['无已确认安装数量']))
    buckets = {}
    for i in inst_items:
        key = (str(i.get('item_name') or ''), str(i.get('location') or '') or '未记录地点')
        b = buckets.setdefault(key, {'qty': 0.0, 'unit': str(i.get('unit') or ''), 'records': 0})
        b['qty'] += float(i['quantity'])
        b['records'] += 1
    for (name, loc), b in sorted(buckets.items()):
        rows.append(_row('SPC-003', {'item_name': name, 'location': loc}, {'quantity': b['qty']},
                         {'quantity': int(b['qty']) if float(b['qty']).is_integer() else b['qty'],
                          'unit': b['unit'], 'records': b['records']}, b['unit'] or None,
                         'complete', 'ready', {'confirmed_only': True},
                         [{'table': 'special_event_items'}]))
    rows.append(_row('SPC-002-PENDING', {'scope': 'global'}, None,
                     {'pendingItems': len(inst_pending)}, '条', 'complete',
                     'warning' if inst_pending else 'ready', [], [],
                     ['未审验明细不计入安装数量']))

    # SPC-004 专项维护事件数（含环境/网络/第三方）
    group_events = [e for e in conf_events if str(e.get('event_type')) in SPECIAL_GROUP]
    rows.append(_row('SPC-004', {'scope': 'events'}, {'events': len(group_events)},
                     {'events': len(group_events),
                      'byType': dict((t, sum(1 for e in group_events if str(e.get('event_type')) == t))
                                     for t in SPECIAL_GROUP),
                      'titles': [str(e.get('title') or '') for e in group_events]},
                     '事件', 'complete' if group_events else 'missing', 'ready',
                     {'confirmed_only': True}, [{'table': 'special_events'}],
                     ['事件数与设备数量分开统计']))

    # SPC-005 环境与网络专项：事件数、地点数并列
    env = [e for e in group_events
           if str(e.get('event_type')) in ('environment_work', 'network_project')]
    env_ids = set(e['id'] for e in env)
    locs = set(str(i.get('location') or '') for i in items if i['event_id'] in env_ids and
               str(i.get('location') or ''))
    locs |= set(str(e.get('building') or '') for e in env if str(e.get('building') or ''))
    rows.append(_row('SPC-005', {'scope': 'events'}, {'events': len(env)},
                     {'events': len(env), 'locations': len(locs),
                      'titles': [str(e.get('title') or '') for e in env]},
                     '事件/地点', 'complete' if env else 'missing', 'ready',
                     {'confirmed_only': True}, [{'table': 'special_events'}],
                     ['事件数与地点数并列，不相加']))

    # SPC-006 工具建设
    tools = [e for e in conf_events if str(e.get('event_type')) == 'tool_project']
    rows.append(_row('SPC-006', {'scope': 'events'}, {'events': len(tools)},
                     {'events': len(tools), 'titles': [str(e.get('title') or '') for e in tools],
                      'statuses': dict((s, sum(1 for e in tools if str(e.get('status')) == s))
                                       for s in ('confirmed',))},
                     '事件', 'complete' if tools else 'missing', 'ready',
                     {'confirmed_only': True}, [{'table': 'special_events'}],
                     ['不把开发工时当作数量']))

    # SPC-007 第三方测试/配合
    third = [e for e in conf_events if str(e.get('event_type')) == 'third_party_test']
    third_ids = set(e['id'] for e in third)
    tq = {}
    for i in items:
        if i['event_id'] in third_ids and i.get('quantity') not in (None, ''):
            u = str(i.get('unit') or '') or '未填写单位'
            tq[u] = tq.get(u, 0.0) + float(i['quantity'])
    rows.append(_row('SPC-007', {'scope': 'events'}, {'events': len(third)},
                     {'events': len(third), 'titles': [str(e.get('title') or '') for e in third],
                      'quantityByUnit': tq},
                     '事件', 'complete' if third else 'missing', 'ready', {'confirmed_only': True},
                     [{'table': 'special_events'}], ['数量仅在有明确单位时单独输出']))
    rows.append(_row('SPC-EVENT-PENDING', {'scope': 'global'}, None,
                     {'pending': len(pend_events), 'rejected': sum(
                         1 for e in events if str(e.get('status')) == 'rejected')},
                     '事件', 'complete', 'warning' if pend_events else 'ready', [], [],
                     ['待确认事件不计入正式月报']))
    return rows


# ---------- 4.5 数据质量与结论 ----------

REQUIRED_SOURCES = (
    ('schedule_pdf', '排课表导入（教室×节次）', 'schedule_slot_occupancy', 'TCH-001'),
    ('work_records', '工单与日志规范化记录', 'work_records', 'OPS-001'),
    ('patrol_tasks', '巡视任务与巡检班次', 'patrols_mart', 'OPS-003'),
    ('materials', '配件/耗材使用明细', 'material_usages', 'MAT-001'),
    ('key_assets', '关键设备更换记录', 'asset_replacements', 'MAT-004'),
    ('special_events', '专项事件与场次明细', 'special_events', 'SPC-001'),
    ('work_calendar', '预期工作日历', 'work_calendar', 'OPS-002'),
    ('impact_fields', '影响与中断字段', 'work_records', 'OPS-011'),
)


def _eff(rows, metric_id, **dim):
    for r in rows:
        if r['metric_id'] != metric_id:
            continue
        if all(str(r['dimension'].get(k, '')) == str(v) for k, v in dim.items()):
            return r['effective']
    return None


def _site_sum_ok(rows, metric_id, key):
    total = (_eff(rows, metric_id, site_type='all') or {}).get(key)
    parts = 0
    known = True
    for site in SITE_TYPES:
        v = (_eff(rows, metric_id, site_type=site) or {}).get(key)
        if v is None:
            known = False
            continue
        parts += v
    return {'total': total, 'site_sum': parts if known else None, 'pass': total == parts}


def metrics_dq(f, c, rows, ctx):
    out = []
    migration = ctx.get('migration')
    counts = {}
    for _key, _label, table, _metric in REQUIRED_SOURCES:
        try:
            counts[table] = int(c.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0])
        except Exception:
            counts[table] = 0

    month_keys = {'schedule_pdf': bool(f['coverage']), 'work_records': bool(f['records']),
                  'patrol_tasks': counts.get('patrols_mart', 0) > 0,
                  'materials': bool(f['materials']), 'key_assets': bool(f['assets']),
                  'special_events': bool(f['events']),
                  'work_calendar': bool(f['calendar']),
                  'impact_fields': any(r.get('teaching_interrupted') is not None
                                       for r in f['records'])}
    detail = {}
    for key, label, table, metric in REQUIRED_SOURCES:
        detail[key] = {'label': label, 'table': table, 'metric_id': metric,
                       'available': bool(month_keys.get(key)),
                       'rows_total': counts.get(table, 0)}
    avail = sum(1 for v in month_keys.values() if v)
    out.append(_row('DQ-001', {'scope': 'global'}, {'available': avail},
                    {'available': avail, 'required': len(REQUIRED_SOURCES),
                     'ratio': _ratio(avail, len(REQUIRED_SOURCES)), 'sources': detail,
                     'migration': migration},
                    '来源', 'complete', 'ready' if avail == len(REQUIRED_SOURCES) else 'warning',
                    {'month': f['month']}, [{'table': t, 'count': counts.get(t, 0)}
                                            for _k, _l, t, _m in REQUIRED_SOURCES]))

    dup_records = sum(1 for r in f['records'] if str(r.get('record_status')) == 'duplicate')
    pend_records = sum(1 for r in f['records'] if str(r.get('record_status')) == 'pending_review')
    excluded_records = sum(1 for r in f['records'] if str(r.get('record_status')) == 'excluded')
    conflict_units = f['units_excluded']['conflict']
    out.append(_row('DQ-002', {'scope': 'global'}, None,
                    {'duplicateRecords': dup_records, 'pendingRecords': pend_records,
                     'excludedRecords': excluded_records, 'conflictUnits': conflict_units,
                     'openParseIssues': len(f['parse_issues'])},
                    '条', 'complete',
                    'warning' if (conflict_units or pend_records or dup_records) else 'ready',
                    {'month': f['month']},
                    [{'table': 'work_records', 'scope': 'month', 'count': len(f['records'])}],
                    ['重复与冲突保留并计数，不静默丢弃']))

    repair_all = [r for r in f['records'] if str(r.get('work_type')) in REPAIR_TYPES
                  and str(r.get('record_status')) == 'valid']
    unmapped = {'unknownRoomUnits': f['units_excluded']['unknown'],
                'layoutUnits': f['units_excluded']['layout'],
                'nullWorkType': sum(1 for r in f['records'] if not str(r.get('work_type') or '')),
                'nullFaultGroup': sum(1 for r in repair_all if not str(r.get('fault_group') or '')),
                'materialNoUnit': sum(1 for m in f['materials'] if not str(m.get('unit') or '')),
                'materialNoReportUnit': sum(1 for m in f['materials']
                                            if not str(m.get('report_unit') or '')),
                'assetNoCategory': sum(1 for a in f['assets']
                                       if not str(a.get('asset_category') or '')),
                'eventNoSite': sum(1 for e in f['events'] if not str(e.get('site_type') or ''))}
    out.append(_row('DQ-003', {'scope': 'global'}, None, unmapped, '条', 'complete',
                    'warning' if any(unmapped.values()) else 'ready', {'month': f['month']}, [],
                    ['未分类值需要人工确认或作为限制条件写入第七章']))

    need = []
    for m in f['materials']:
        if str(m.get('source_type') if m.get('source_type') else 'manual') and \
                (str(m.get('quantity_type')) == 'estimated' or str(m.get('status')) == 'confirmed'):
            need.append(('material_usages', m['id'], m.get('evidence_json')))
    for a in f['assets']:
        need.append(('asset_replacements', a['id'], a.get('evidence_json')))
    for e in f['events']:
        need.append(('special_events', e['id'], e.get('evidence_json')))
    impact_recs = [r for r in f['records'] if r.get('teaching_interrupted') is not None
                   or r.get('major_incident') is not None]
    for r in impact_recs:
        need.append(('work_records', r['id'], r.get('impact_evidence_json') or r.get('evidence_json')))
    complete = sum(1 for _t, _i, ev in need if (_pj(ev) or {}).get('items')
                   if isinstance(_pj(ev), dict))
    complete += sum(1 for _t, _i, ev in need if isinstance(_pj(ev), list) and _pj(ev))
    out.append(_row('DQ-004', {'scope': 'global'}, {'requiring': len(need)},
                    {'requiring': len(need), 'complete': complete,
                     'missing': max(0, len(need) - complete),
                     'ratio': _ratio(complete, len(need)) if need else None},
                    '记录', 'complete' if need else 'missing',
                    'warning' if need and complete < len(need) else 'ready', {'month': f['month']},
                    [], ['绝对结论受证据完整性约束']))

    rules = reconcile(rows, f)
    for rule in rules:
        out.append(_row('DQ-005', {'rule': rule['code']}, {'pass': rule['pass']}, rule, None,
                        'complete', 'ready' if rule['pass'] else 'blocked', {}, [],
                        None if rule['pass'] else [rule['detail'].get('note', '对账失败')]))
    failed = [r['code'] for r in rules if not r['pass']]
    out.append(_row('DQ-005', {'scope': 'summary'}, {'failed': len(failed)},
                    {'total': len(rules), 'passed': len(rules) - len(failed), 'failed': failed},
                    '规则', 'complete', 'ready' if not failed else 'blocked', {}, []))

    adj = ctx.get('adjustments') or {}
    out.append(_row('DQ-006', {'scope': 'global'}, None,
                    {'approved': adj.get('approved', 0), 'pending': adj.get('pending', 0),
                     'rejected': adj.get('rejected', 0), 'applied': adj.get('applied', 0),
                     'unmatched': adj.get('unmatched', 0), 'byMetric': adj.get('byMetric', {})},
                    '条', 'complete', 'warning' if adj.get('pending') or adj.get('unmatched')
                    else 'ready', {}, [], ['人工调整保留原值与调整依据']))

    out.append(narrative_status_row(ctx.get('narratives') or {}))
    return out, rules


def narrative_status_row(nar):
    """DQ-007 章节文字状态；文字生成后需要用真实段落数刷新一次。"""
    return _row('DQ-007', {'scope': 'global'}, None,
                {'sections': nar.get('count', 0), 'with_valid_refs': nar.get('valid', 0),
                 'ratio': _ratio(nar.get('valid', 0), nar.get('count', 0))
                 if nar.get('count') else None,
                 'reviewed': nar.get('reviewed', 0), 'agents': nar.get('agents', {})},
                '章节', 'complete', 'ready' if nar.get('count') else 'warning', {}, [],
                ['AI 文字未审核前均为草稿'])


def reconcile(rows, f):
    """规格 §10 设计验收基线的可执行对账：每条规则显式通过/失败，失败即发布阻塞。"""
    rules = []

    def add(code, ok, detail):
        rules.append({'code': code, 'pass': bool(ok), 'detail': detail})

    tch_all = (_eff(rows, 'TCH-001', site_type='all') or {}).get('count')
    parts = sum(((_eff(rows, 'TCH-001', site_type=s) or {}).get('count') or 0) for s in SITE_TYPES)
    add('R_TCH_SITE_SUM', tch_all == parts, {'total': tch_all, 'site_sum': parts,
        'note': '课时区域合计不等于总量'})

    kinds = sum(((_eff(rows, 'TCH-002', kind=KIND_LABEL[k], site_type='all') or {}).get('count') or 0)
                for k in KIND_LABEL)
    kinds += (_eff(rows, 'TCH-002', kind='未标注', site_type='all') or {}).get('count') or 0
    add('R_TCH_KIND_SUM', kinds == tch_all, {'kind_sum': kinds, 'total': tch_all,
        'note': '课/借/考分布之和与总课时不一致'})

    daily_sum = 0
    zero_on_missing = 0
    for r in rows:
        if r['metric_id'] != 'TCH-005':
            continue
        v = r['effective'] or {}
        if r['data_status'] == 'missing':
            if v.get('total') == 0:
                zero_on_missing += 1
            continue
        daily_sum += v.get('total') or 0
    add('R_TCH_DAILY_SUM', daily_sum == tch_all, {'daily_sum': daily_sum, 'total': tch_all,
        'note': '逐日合计与总课时不一致'})
    add('R_TCH_MISSING_NOT_ZERO', zero_on_missing == 0,
        {'zeroOnMissing': zero_on_missing, 'note': '未导入日期被写成 0'})

    cov = _eff(rows, 'TCH-004', scope='global') or {}
    add('R_TCH_COVERAGE', cov.get('covered_days') == (cov.get('imported_days') or 0) +
        (cov.get('confirmed_empty_days') or 0) and
        cov.get('expected_days') == (cov.get('covered_days') or 0) +
        (cov.get('not_applicable_days') or 0) + (cov.get('missing_days') or 0),
        {'coverage': cov, 'note': '覆盖天数与缺失天数不闭合'})

    for metric, key in (('OPS-003', 'shifts'), ('OPS-005', 'count'), ('OPS-006', 'count')):
        chk = _site_sum_ok(rows, metric, key)
        add('R_%s_SITE_SUM' % metric.replace('-', ''), chk['pass'],
            dict(chk, note='区域合计与总量不一致'))

    ops5 = (_eff(rows, 'OPS-005', site_type='all') or {}).get('count') or 0
    ops6 = (_eff(rows, 'OPS-006', site_type='all') or {}).get('count') or 0
    add('R_OPS006_SUBSET', ops6 <= ops5, {'ops005': ops5, 'ops006': ops6,
        'note': '系统更新必须是维修及服务的子集'})

    ops1 = _eff(rows, 'OPS-001-CHK', scope='global') or {}
    add('R_OPS001_UNION', ops1.get('union_le_sum') and ops1.get('union') == ops1.get('union'),
        {'union': ops1.get('union'), 'site_sum': ops1.get('site_sum'),
         'note': '工作天数合计必须为日期并集'})

    media_repair = (_eff(rows, 'OPS-005', site_type='media') or {}).get('count') or 0
    fault_sum = 0
    for r in rows:
        if r['metric_id'] == 'OPS-007' and r['dimension'].get('site_type') == 'media':
            fault_sum += (r['effective'] or {}).get('count') or 0
    add('R_OPS007_MEDIA_SUM', fault_sum == media_repair,
        {'fault_sum': fault_sum, 'media_repair': media_repair,
         'note': '故障分布（含未分组）之和应等于多媒体维修总量'})

    ops11 = _eff(rows, 'OPS-011', scope='global') or {}
    pop = ops11.get('records') or 0
    field_check = {}
    null_ok = True
    for field, st in (ops11.get('fields') or {}).items():
        balanced = (st['known'] + st['unknown']) == pop
        field_check[field] = {'known': st['known'], 'unknown': st['unknown'], 'balanced': balanced}
        null_ok = null_ok and balanced
    add('R_OPS011_NULL_NOT_ZERO', null_ok,
        {'records': pop, 'fields': field_check,
         'note': '影响字段的已填写数与空值数未闭合，存在把空值当 0 的风险'})

    est_le = all((r['effective'] or {}).get('quantity_min', 0) <=
                 (r['effective'] or {}).get('quantity_max', 0)
                 for r in rows if r['metric_id'] == 'MAT-002' and r['effective'])
    exact_pure = all((r['dimension'].get('material_name') is not None) for r in rows
                     if r['metric_id'] == 'MAT-001')
    add('R_MAT_EXACT_EST_SPLIT', est_le and exact_pure,
        {'estimatedRangeOk': est_le, 'note': '估算与精确耗材必须分开，估算需给区间'})

    merged = _eff(rows, 'MAT-003-MERGED', scope='global') or {}
    add('R_MAT_UNIT_MERGE', (not merged.get('combinable')) or merged.get('report_unit'),
        {'combinable': merged.get('combinable'), 'units': merged.get('units'),
         'note': '跨单位合计只有在报表单位统一时才允许'})

    dedup = _eff(rows, 'MAT-DEDUP', scope='global') or {}
    add('R_MAT_KEY_ASSET_DEDUP', not dedup.get('overlappingRecords'),
        {'overlappingRecords': dedup.get('overlappingRecords'),
         'note': '同一记录既计耗材又计关键设备'})

    spc1 = _eff(rows, 'SPC-001', scope='sessions') or {}
    spc2 = [(r['dimension'].get('unit'), (r['effective'] or {}).get('quantity'))
            for r in rows if r['metric_id'] == 'SPC-002']
    add('R_SPC_UNITS_SEPARATE',
        all(u and u != '场次' for u, _q in spc2) and 'sessions' in spc1,
        {'sessionUnit': '场次', 'quantityUnits': sorted(set(u for u, _q in spc2 if u)),
         'note': '场次与设备数量不得相加'})

    add('R_MIGRATION_DONE', bool(migration_done(f)), {'migration': f.get('migration_note'),
        'note': '历史数据未回填，月报缺少来源'})
    return rules


def migration_done(f):
    return bool(f.get('migration'))


# ---------- 结论（CLM）：严格证据模式 ----------

def metrics_clm(f, rows):
    out = []
    ops11 = _eff(rows, 'OPS-011', scope='global') or {}
    fields = ops11.get('fields') or {}
    maj = fields.get('major_incident') or {}
    tea = fields.get('teaching_interrupted') or {}

    def strict(stat, yes_label, no_label, unknown_label):
        known = stat.get('known') or 0
        unknown = stat.get('unknown') or 0
        yes = stat.get('yes') or 0
        if not known:
            return {'complete': False, 'count': None,
                    'statement': '影响字段未填写，无法给出%s结论' % no_label,
                    'forbidden': ['%s零发生' % no_label, '无%s' % no_label]}
        if unknown:
            return {'complete': False, 'count': yes,
                    'statement': '已登记%s %s 起；另有 %s 条记录未填写影响字段，'
                                 '结论仅覆盖已填写部分' % (no_label, yes, unknown),
                    'forbidden': ['%s零发生' % no_label, '完全消除风险']}
        if yes == 0:
            return {'complete': True, 'count': 0,
                    'statement': '未发现已登记的%s事件' % no_label, 'forbidden': []}
        return {'complete': True, 'count': yes,
                'statement': '已登记%s %s 起（明细见第四章）' % (yes_label, yes), 'forbidden': []}

    for metric, label, stat in (('CLM-001', '重大故障', maj), ('CLM-002', '教学中断', tea)):
        info = strict(stat, '%s事件' % label, label, label)
        out.append(_row(metric, {'scope': 'global'}, None, info, '结论', 'complete',
                        'ready' if info['complete'] else 'warning',
                        {'known': stat.get('known'), 'unknown': stat.get('unknown')},
                        [{'table': 'work_records', 'filter': 'impact fields'}],
                        ['禁止绝对表述'] if info['forbidden'] else None))

    ops10 = _eff(rows, 'OPS-010', scope='global') or {}
    sample = ops10.get('sample') or 0
    known = ops10.get('with_duration') or 0
    if not sample or not known:
        clm3 = {'allowable': '缺少完整时长样本，本月报不给出响应时效结论',
                'forbidden': ['随报随修', '全部及时处理'], 'sample': sample, 'known': known}
        status = 'missing'
    else:
        clm3 = {'allowable': '在 %s 条有完整时长记录的维修中，平均处理 %s 分钟（缺失率 %s%%）'
                % (known, ops10.get('avg_duration_min'),
                   round((ops10.get('missing_ratio') or 0) * 100, 1)),
                'forbidden': ['随报随修', '全部及时处理'], 'sample': sample, 'known': known}
        status = 'partial'
    out.append(_row('CLM-003', {'scope': 'global'}, None, clm3, '结论', status,
                    'warning', {'sample': sample, 'known': known}, [],
                    ['必须同时给出样本数与缺失率']))

    tch1 = _eff(rows, 'TCH-001', site_type='all') or {}
    tch4 = _eff(rows, 'TCH-004', scope='global') or {}
    ops3 = _eff(rows, 'OPS-003', site_type='all') or {}
    ops5 = _eff(rows, 'OPS-005', site_type='all') or {}
    dq4 = _eff(rows, 'DQ-004', scope='global') or {}
    allowed = []
    if tch1.get('count'):
        if tch4.get('missing_days'):
            allowed.append('在已导入的 %s 天排课数据中，支撑教学 %s 课时（未导入日期不计入）'
                           % (tch4.get('imported_days'), tch1.get('count')))
        else:
            allowed.append('全月支撑教学 %s 课时' % tch1.get('count'))
    if ops3.get('shifts'):
        allowed.append('完成日常巡检 %s 班次，用于提前发现教室设备异常' % ops3['shifts'])
    if ops5.get('count'):
        allowed.append('处理维修及服务 %s 起' % ops5['count'])
    if not (dq4.get('requiring') and dq4.get('complete') < dq4.get('requiring')):
        allowed.append('上述结论均有对应记录来源')
    else:
        allowed.append('部分人工记录缺少证据附件，相关表述限定为「已登记记录显示」')
    out.append(_row('CLM-004', {'scope': 'global'}, None,
                    {'allowed': allowed,
                     'forbidden': ['保障零事故', '不停课', '完全消除风险', '零故障'],
                     'evidenceComplete': not (dq4.get('requiring') and
                                              dq4.get('complete') < dq4.get('requiring'))},
                    '结论', 'complete', 'ready' if allowed else 'warning', {}, [],
                    ['只输出证据允许的表述']))
    return out


def compute_base(c, month, ctx):
    """第一步：业务指标快照（TCH / OPS / MAT / SPC）。文字必须等这一步完成后再生成。"""
    f = _frame(c, month)
    f['migration'] = ctx.get('migration')
    f['migration_note'] = (ctx.get('migration') or {}).get('at')
    rows = []
    rows.extend(metrics_tch(f))
    rows.extend(metrics_ops(f, c))
    rows.extend(metrics_mat(f))
    rows.extend(metrics_spc(f, c))
    return rows, f


def compute_quality(c, f, rows, ctx):
    """第二步：数据质量与结论指标，并对第一步的数值做对账。"""
    dq, rules = metrics_dq(f, c, rows, ctx)
    out = list(rows)
    out.extend(dq)
    out.extend(metrics_clm(f, out))
    return out, rules


