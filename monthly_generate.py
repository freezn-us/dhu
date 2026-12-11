# -*- coding: utf-8 -*-
"""正式月报运行版本：生成（M4）+ 审核发布与导出（M5）接口。

流程：draft（生成）→ submitted（提交审核）→ published（通过发布）／rejected（驳回）。
生成只做「快照 + 组装」：数字来自规范化表，文字来自快照引用值，发布前不改数。
"""
import hashlib
import json
import threading
import time
import uuid

import monthly_doc as DOC
import monthly_export as EXP
import monthly_metrics as MM
from monthly_report import (CALIBER_VERSION, MIGRATION_KEY, SCHEMA_VERSION, TEMPLATE_VERSION,
                           _hash_id, _norm_month, ensure_schema, now_iso)

FORMULA_VERSION = MM.FORMULA_VERSION
EVIDENCE_CAP = 400
RUN_LOCK = threading.Lock()
ADJUST_MODES = ('replace', 'fill_missing')
STATUS_FLOW = {
    'submit': {'from': ('draft', 'rejected'), 'to': 'submitted'},
    'publish': {'from': ('submitted',), 'to': 'published'},
    'reject': {'from': ('submitted', 'draft'), 'to': 'rejected'},
    'reopen': {'from': ('published', 'rejected'), 'to': 'draft'},
}


def _dj(obj):
    return json.dumps(obj if obj is not None else {}, ensure_ascii=False, sort_keys=True)


def _sha(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p or '').encode('utf-8'))
        h.update(b'\x1f')
    return h.hexdigest()


def _migration_info(c):
    row = c.execute('SELECT value, updated_at FROM state_meta WHERE key=?',
                    (MIGRATION_KEY,)).fetchone()
    if not row:
        return None
    try:
        stats = json.loads(row['value'])
    except ValueError:
        stats = {}
    return {'at': row['updated_at'], 'stats': stats}


def _source_counts(c):
    out = {}
    for table in ('work_records', 'schedule_slot_occupancy', 'schedule_coverage',
                  'material_usages', 'asset_replacements', 'special_events', 'work_calendar'):
        try:
            out[table] = int(c.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0])
        except Exception:
            out[table] = 0
    return out


def _parser_version(c, month):
    try:
        row = c.execute('SELECT parser_version FROM schedule_days WHERE substr(date,1,7)=? '
                        'AND parser_version IS NOT NULL ORDER BY date DESC LIMIT 1',
                        (month,)).fetchone()
        if row:
            return row[0]
    except Exception:
        pass
    try:
        row = c.execute("SELECT parser_version FROM import_batches WHERE parser_version IS NOT NULL "
                        "ORDER BY imported_at DESC LIMIT 1").fetchone()
        return row[0] if row else None
    except Exception:
        return None


# ---------- 快照写入 ----------

def _insert_metrics(c, run_id, rows):
    now = now_iso()
    for r in rows:
        dim = _dj(r['dimension'])
        c.execute('INSERT INTO report_metrics (id, run_id, metric_id, dimension_json, '
                  'raw_value_json, effective_value_json, unit, formula_version, data_status, '
                  'quality_status, coverage_json, source_refs_json, adjustment_refs_json, '
                  'quality_flags_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (_hash_id('RM-', run_id, r['metric_id'], dim), run_id, r['metric_id'], dim,
                   None if r.get('raw') is None else json.dumps(r['raw'], ensure_ascii=False),
                   None if r.get('effective') is None else json.dumps(r['effective'],
                                                                      ensure_ascii=False),
                   r.get('unit'), FORMULA_VERSION, r.get('data_status'), r.get('quality_status'),
                   json.dumps(r.get('coverage') or {}, ensure_ascii=False),
                   json.dumps(r.get('source_refs') or [], ensure_ascii=False),
                   json.dumps(r.get('adjustment_refs') or [], ensure_ascii=False),
                   json.dumps(r.get('flags') or [], ensure_ascii=False), now))


def _insert_sources(c, run_id, month):
    inserted = 0
    try:
        batches = c.execute('SELECT * FROM import_batches ORDER BY imported_at DESC').fetchall()
    except Exception:
        batches = []
    for b in batches:
        b = dict(b)
        c.execute('INSERT INTO report_sources (id, run_id, source_type, source_ref, source_name, '
                  'sha256, imported_at, imported_by, row_count, min_date, max_date, '
                  'skipped_count, failed_count, query_json, snapshot_hash) VALUES (?,?,?,?,?,?,'
                  '?,?,?,?,?,?,?,?,?)',
                  (_hash_id('RS-', run_id, b['id']), run_id, b.get('source_type'), b['id'],
                   b.get('file_name'), b.get('sha256'), b.get('imported_at'), b.get('imported_by'),
                   b.get('row_count'), b.get('min_date'), b.get('max_date'),
                   b.get('skipped_count'), b.get('failed_count'),
                   json.dumps({'table': 'import_batches', 'month': month}, ensure_ascii=False),
                   _sha(b['id'], b.get('sha256'), b.get('row_count'))))
        inserted += 1
    try:
        days = c.execute('SELECT source_sha256, source_name, COUNT(*) AS n, MIN(date) AS mn, '
                         'MAX(date) AS mx FROM schedule_days WHERE substr(date,1,7)=? '
                         'GROUP BY source_sha256, source_name', (month,)).fetchall()
    except Exception:
        days = []
    for d in days:
        d = dict(d)
        c.execute('INSERT INTO report_sources (id, run_id, source_type, source_ref, source_name, '
                  'sha256, row_count, min_date, max_date, query_json, snapshot_hash) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                  (_hash_id('RS-', run_id, 'schedule', d.get('source_sha256')), run_id,
                   'schedule_pdf', d.get('source_sha256'), d.get('source_name'),
                   d.get('source_sha256'), d['n'], d['mn'], d['mx'],
                   json.dumps({'table': 'schedule_slot_occupancy', 'month': month},
                              ensure_ascii=False),
                   _sha('schedule', d.get('source_sha256'), d['n'])))
        inserted += 1
    return inserted


def _add_evidence(c, run_id, metric_id, dimension, table, rows, cap=EVIDENCE_CAP, pk='id'):
    now = now_iso()
    count = 0
    for idx, row in enumerate(list(rows)[:cap]):
        raw = json.dumps(row, ensure_ascii=False, sort_keys=True)
        key = row.get(pk) or row.get('id') or row.get('date') or row.get('name') or idx
        c.execute('INSERT OR IGNORE INTO report_evidence (id, run_id, metric_id, dimension_json, '
                  'source_table, source_pk, raw_json, sha256, source_ref_json, created_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (_hash_id('RE-', run_id, metric_id, _dj(dimension or {}), key), run_id,
                   metric_id, _dj(dimension or {}), table, str(key), raw,
                   hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                   json.dumps({k: row.get(k) for k in ('source_batch_id', 'source_row_no',
                                                       'source_type', 'source_id', 'work_record_id')
                               if row.get(k)}, ensure_ascii=False), now))
        count += 1
    return count


def _collect_evidence(c, run_id, f):
    total = 0
    rec = MM._actual_records(f)
    by_type = {}
    for r in rec:
        by_type.setdefault(str(r.get('work_type') or ''), []).append(r)
    total += _add_evidence(c, run_id, 'OPS-003', {'site_type': 'all'}, 'work_records',
                           by_type.get('inspection_shift', []))
    repair = by_type.get('repair_service', []) + by_type.get('system_update', [])
    total += _add_evidence(c, run_id, 'OPS-005', {'site_type': 'all'}, 'work_records', repair)
    total += _add_evidence(c, run_id, 'OPS-006', {'site_type': 'all'}, 'work_records',
                           by_type.get('system_update', []))
    media_repair = [r for r in repair if str(r.get('site_type')) == 'media']
    by_group = {}
    for r in media_repair:
        by_group.setdefault(str(r.get('fault_group') or 'UNCLASSIFIED'), []).append(r)
    for group, subset in by_group.items():
        total += _add_evidence(c, run_id, 'OPS-007', {'site_type': 'media', 'fault_group': group},
                               'work_records', subset, cap=120)
    total += _add_evidence(c, run_id, 'OPS-011', {'scope': 'global'}, 'work_records',
                           [r for r in rec if r.get('teaching_interrupted') is not None
                            or r.get('major_incident') is not None
                            or r.get('downtime_minutes') is not None])
    mats = [m for m in f['materials'] if str(m.get('status')) == 'confirmed']
    total += _add_evidence(c, run_id, 'MAT-001', {'scope': 'month'}, 'material_usages',
                           [m for m in mats if str(m.get('quantity_type')) != 'estimated'])
    total += _add_evidence(c, run_id, 'MAT-002', {'scope': 'month'}, 'material_usages',
                           [m for m in mats if str(m.get('quantity_type')) == 'estimated'])
    assets = [a for a in f['assets'] if str(a.get('status')) == 'confirmed']
    total += _add_evidence(c, run_id, 'MAT-004', {'scope': 'month'}, 'asset_replacements', assets)
    events = [e for e in f['events'] if str(e.get('status')) == 'confirmed']
    total += _add_evidence(c, run_id, 'SPC-004', {'scope': 'month'}, 'special_events', events)
    ids = set(e['id'] for e in events)
    total += _add_evidence(c, run_id, 'SPC-001', {'scope': 'month'}, 'special_event_sessions',
                           [s for s in f['sessions'] if s['event_id'] in ids])
    total += _add_evidence(c, run_id, 'SPC-002', {'scope': 'month'}, 'special_event_items',
                           [i for i in f['items'] if i['event_id'] in ids])
    try:
        total += _add_evidence(c, run_id, 'TCH-004', {'scope': 'month'}, 'schedule_coverage',
                               [dict(r) for r in c.execute(
                                   'SELECT * FROM schedule_coverage WHERE substr(date,1,7)=?',
                                   (f['month'],))], cap=40)
    except Exception:
        pass
    return total


# ---------- 人工调整（跨运行版本沿用已批准调整） ----------

def _month_adjustments(c, month):
    try:
        rows = c.execute(
            'SELECT a.* FROM report_adjustments a LEFT JOIN report_runs r ON r.id = a.run_id '
            "WHERE r.month=? AND a.review_status='approved' ORDER BY a.created_at", (month,)).fetchall()
    except Exception:
        rows = []
    return [dict(r) for r in rows]


def _apply_adjustments(rows, adjustments):
    stats = {'approved': len(adjustments), 'pending': 0, 'rejected': 0, 'applied': 0,
             'unmatched': 0, 'byMetric': {}}
    if not adjustments:
        return stats
    index = {}
    for r in rows:
        index[(r['metric_id'], _dj(r['dimension']))] = r
    for adj in adjustments:
        key = (adj['metric_id'], _dj(json.loads(adj['dimension_json'] or '{}')))
        target = index.get(key)
        if target is None:
            stats['unmatched'] += 1
            continue
        after = json.loads(adj['after_json'] or 'null')
        mode = str(adj.get('adjustment_mode') or 'replace')
        if mode == 'fill_missing' and target.get('effective') not in (None, {}):
            continue
        target['effective'] = after
        target['data_status'] = 'manual'
        target['quality_status'] = 'warning'
        target.setdefault('adjustment_refs', []).append(adj['id'])
        target.setdefault('flags', []).append('人工调整：%s' % (adj.get('reason') or ''))
        stats['applied'] += 1
        stats['byMetric'][adj['metric_id']] = stats['byMetric'].get(adj['metric_id'], 0) + 1
    return stats


def _adjustment_counts(c, month):
    out = {'approved': 0, 'pending': 0, 'rejected': 0}
    try:
        for r in c.execute('SELECT a.review_status AS s, COUNT(*) AS n FROM report_adjustments a '
                           'LEFT JOIN report_runs rr ON rr.id=a.run_id WHERE rr.month=? '
                           'GROUP BY a.review_status', (month,)):
            out[str(r['s'])] = int(r['n'])
    except Exception:
        pass
    return out


# ---------- 质量问题 ----------

def _build_issues(run_id, rows, f, rules, adj_stats):
    issues = []
    tch4 = MM._eff(rows, 'TCH-004', scope='global') or {}
    dq2 = MM._eff(rows, 'DQ-002', scope='global') or {}
    dq3 = MM._eff(rows, 'DQ-003', scope='global') or {}
    dq4 = MM._eff(rows, 'DQ-004', scope='global') or {}
    dq6 = MM._eff(rows, 'DQ-006', scope='global') or {}
    mat3 = MM._eff(rows, 'MAT-003-MERGED', scope='global') or {}
    ops2 = MM._eff(rows, 'OPS-002', site_type='all') or {}
    mat4 = MM._eff(rows, 'MAT-004', scope='global', unit='ALL') or {}

    def add(severity, issue_type, detail, metric_id=None, dimension=None, refs=None):
        issues.append({'id': _hash_id('RI-', run_id, issue_type, str(detail)[:200]),
                       'run_id': run_id, 'issue_type': issue_type, 'severity': severity,
                       'metric_id': metric_id, 'dimension_json': _dj(dimension or {}),
                       'detail': detail, 'source_refs_json': json.dumps(refs or [],
                                                                       ensure_ascii=False),
                       'status': 'open'})

    if not f.get('migration'):
        add('blocker', '历史数据未回填',
            '尚未执行月报数据迁移，工单、巡视、排课与配件明细未进入规范化表，'
            '请先在「月报工作台」执行数据迁移后重新生成。')
    if not tch4.get('imported_days'):
        add('blocker', '排课数据缺失', '本月没有任何已导入的排课日期，第三章课时结论不可用。',
            'TCH-004', {'scope': 'global'})
    for rule in rules:
        if not rule['pass']:
            add('blocker', '对账未通过：%s' % rule['code'],
                '%s（%s）' % (rule['detail'].get('note') or '对账失败',
                              json.dumps(rule['detail'], ensure_ascii=False)[:400]),
                'DQ-005', {'rule': rule['code']})
    if tch4.get('missing_days'):
        add('warning', '排课未导入日期',
            '缺失 %s 天：%s；这些日期不按 0 课时计入。' % (
                tch4.get('missing_days'),
                '、'.join((tch4.get('missing_dates') or [])[:12]) +
                ('…' if len(tch4.get('missing_dates') or []) > 12 else '')),
            'TCH-004', {'scope': 'global'})
    if dq2.get('pendingRecords'):
        add('warning', '工作记录待审核', '有 %s 条工作记录处于待审核状态，未计入正式指标。'
            % dq2['pendingRecords'], 'OPS-003-PENDING', {'scope': 'global'})
    if dq2.get('duplicateRecords'):
        add('warning', '重复记录', '有 %s 条重复工作记录被保留并排除计数。'
            % dq2['duplicateRecords'], 'DQ-002', {'scope': 'global'})
    if dq2.get('conflictUnits'):
        add('warning', '排课冲突单元格', '%s 个教室×节次存在多重标记且未确认，未计入课时。'
            % dq2['conflictUnits'], 'TCH-009', {'scope': 'open'})
    if dq3.get('unknownRoomUnits'):
        add('warning', '未映射教室', '%s 个占用单元属于未映射/未确认教室，需补充站点映射。'
            % dq3['unknownRoomUnits'], 'DQ-003', {'scope': 'global'})
    if dq3.get('nullFaultGroup'):
        add('warning', '故障未分组', '%s 条多媒体维修记录未映射到标准故障组。'
            % dq3['nullFaultGroup'], 'OPS-007', {'site_type': 'media',
                                                 'fault_group': 'UNCLASSIFIED'})
    if dq4.get('missing'):
        add('warning', '证据不完整', '%s 条需证据的记录未附证据，相关结论限定为「已登记记录显示」。'
            % dq4['missing'], 'DQ-004', {'scope': 'global'})
    if mat4.get('overlapInstallItem'):
        add('warning', '关键设备与安装项目重叠', '%s 件候选同时命中安装项目关键字，需人工复核归属。'
            % mat4['overlapInstallItem'], 'MAT-004', {'scope': 'global', 'unit': 'ALL'})
    if mat4.get('pending'):
        add('warning', '关键设备候选待确认', '%s 件候选尚未确认，未计入关键设备更换数量。'
            % mat4['pending'], 'MAT-004', {'scope': 'global', 'unit': 'ALL'})
    if not mat3.get('combinable'):
        add('warning', '耗材单位不可统一', mat3.get('reason') or '耗材报表单位不统一，合计输出不可合并。',
            'MAT-003-MERGED', {'scope': 'global'})
    if any(r['metric_id'] == 'OPS-009' for r in rows):
        add('warning', '典型问题待人工确认', '第四章典型问题由系统自动推荐，发布前需人工确认或替换。',
            'OPS-009')
    if not ops2.get('calendar_configured'):
        add('info', '预期工作日历未配置', '未配置预期工作日历，第二章缺失天数以「—」表示，不作推断。',
            'OPS-002', {'site_type': 'all'})
    if dq6.get('pending'):
        add('warning', '人工调整待审', '%s 条月报调整处于待审状态，需审核后才会在重新生成时生效。'
            % dq6['pending'], 'DQ-006', {'scope': 'global'})
    if dq6.get('unmatched') or adj_stats.get('unmatched'):
        add('warning', '人工调整未命中指标',
            '%s 条已批准调整在当前运行版本找不到对应指标维度，需核对维度。'
            % (dq6.get('unmatched') or adj_stats.get('unmatched')), 'DQ-006', {'scope': 'global'})
    return issues


# ---------- 生成 ----------

def generate_report(conn, month, actor, note=None):
    month = _norm_month(month)
    ensure_schema(conn)
    c = conn.cursor()
    prev = c.execute('SELECT id, run_no, status FROM report_runs WHERE month=? '
                     'ORDER BY run_no DESC LIMIT 1', (month,)).fetchone()
    run_no = int(prev['run_no']) + 1 if prev else 1
    run_id = 'RR' + uuid.uuid4().hex[:20].upper()
    migration = _migration_info(c)
    counts = _source_counts(c)
    cutoff = now_iso()

    ctx = {'migration': migration, 'adjustments': _adjustment_counts(c, month),
           'narratives': {}}
    rows, f = MM.compute_base(c, month, ctx)
    adj_stats = _apply_adjustments(rows, _month_adjustments(c, month))
    adj_stats['pending'] = ctx['adjustments'].get('pending', 0)
    adj_stats['rejected'] = ctx['adjustments'].get('rejected', 0)
    ctx['adjustments'] = adj_stats
    rows, rules = MM.compute_quality(c, f, rows, ctx)
    narratives = DOC.build_narratives(rows, month)
    ctx['narratives'] = {
        'count': len(narratives),
        'valid': sum(1 for n in narratives if n['citations']),
        'reviewed': 0,
        'agents': dict((k, sum(1 for n in narratives if n['agent_key'] == k))
                       for k in sorted(set(n['agent_key'] for n in narratives))),
    }
    refreshed = MM.narrative_status_row(ctx['narratives'])
    for i, r in enumerate(rows):
        if r['metric_id'] == 'DQ-007':
            rows[i] = refreshed
            break
    else:
        rows.append(refreshed)

    metric_hash = _sha(*[ '%s|%s|%s' % (r['metric_id'], _dj(r['dimension']),
                                         json.dumps(r.get('effective'), ensure_ascii=False))
                         for r in rows])
    now = now_iso()
    c.execute('INSERT INTO report_runs (id, month, run_no, caliber_version, template_version, '
              'parser_version, status, cutoff_at, generated_at, generated_by, '
              'source_snapshot_hash, metric_snapshot_hash, narrative_snapshot_hash, '
              'parent_run_id, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
              (run_id, month, run_no, CALIBER_VERSION, TEMPLATE_VERSION, _parser_version(c, month),
               'draft', cutoff, now, actor, _sha(json.dumps(counts, sort_keys=True),
                                                 (migration or {}).get('at')), metric_hash,
               _sha(*[n['content'] for n in narratives]),
               prev['id'] if prev else None,
               json.dumps({'sourceCounts': counts, 'rules': {'total': len(rules),
                          'failed': [r['code'] for r in rules if not r['pass']]},
                           'adjustments': adj_stats, 'note': note or ''}, ensure_ascii=False)))
    src_n = _insert_sources(c, run_id, month)
    _insert_metrics(c, run_id, rows)
    evid_n = _collect_evidence(c, run_id, f)
    issues = _build_issues(run_id, rows, f, rules, adj_stats)
    for i in issues:
        c.execute('INSERT INTO report_issues (id, run_id, issue_type, severity, metric_id, '
                  'dimension_json, detail, source_refs_json, status) VALUES (?,?,?,?,?,?,?,?,?)',
                  (i['id'], run_id, i['issue_type'], i['severity'], i['metric_id'],
                   i['dimension_json'], i['detail'][:1000], i['source_refs_json'], i['status']))
    for n in narratives:
        c.execute('INSERT INTO report_narratives (id, run_id, section_key, agent_key, model_name, '
                  'prompt_version, content, citations_json, status, created_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (_hash_id('RN-', run_id, n['section_key']), run_id, n['section_key'],
                   n['agent_key'], 'rule-based-composer（未调用外部模型）', FORMULA_VERSION,
                   n['content'], json.dumps(n['citations'], ensure_ascii=False), 'draft', now))
    c.execute('INSERT INTO report_approvals (id, run_id, action, actor, acted_at, note) '
              'VALUES (?,?,?,?,?,?)',
              (_hash_id('RAP-', run_id, 'generate'), run_id, 'generate', actor, now,
               '生成第 %s 版运行快照，指标 %s 条，证据 %s 条' % (run_no, len(rows), evid_n)))
    conn.commit()
    doc = DOC.build_document(conn, run_id)
    doc['stats'] = {'metrics': len(rows), 'evidence': evid_n, 'sources': src_n,
                    'issues': len(issues), 'narratives': len(narratives),
                    'adjustments': adj_stats, 'rules': {'total': len(rules),
                                                        'failed': [r['code'] for r in rules
                                                                   if not r['pass']]}}
    return doc


# ---------- 状态流转 ----------

def _run_row(c, run_id):
    row = c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone()
    return dict(row) if row else None


def set_run_status(conn, run_id, action, actor, note=None):
    rule = STATUS_FLOW.get(action)
    if not rule:
        raise ValueError('不支持的操作：%s' % action)
    c = conn.cursor()
    run = _run_row(c, run_id)
    if not run:
        raise KeyError(run_id)
    if run['status'] not in rule['from']:
        raise ValueError('当前状态「%s」不能执行「%s」' % (run['status'], action))
    if action == 'publish':
        blockers = [dict(r) for r in c.execute(
            "SELECT * FROM report_issues WHERE run_id=? AND severity='blocker' AND status='open'",
            (run_id,))]
        if blockers:
            err = ValueError('存在 %d 项发布阻塞：%s' % (
                len(blockers), '；'.join(b['issue_type'] for b in blockers[:5])))
            err.blockers = blockers
            raise err
    now = now_iso()
    c.execute('UPDATE report_runs SET status=?, approved_at=?, approved_by=? WHERE id=?',
              (rule['to'], now if action == 'publish' else None,
               actor if action == 'publish' else None, run_id))
    if action == 'publish':
        c.execute("UPDATE report_narratives SET status='reviewed', reviewed_by=?, reviewed_at=? "
                  "WHERE run_id=?", (actor, now, run_id))
    c.execute('INSERT INTO report_approvals (id, run_id, action, actor, acted_at, note) '
              'VALUES (?,?,?,?,?,?)',
              ('RAP' + uuid.uuid4().hex[:20].upper(), run_id, action, actor, now, note or ''))
    return {'run': _run_row(c, run_id)}


# ---------- 调整 ----------

def create_adjustment(conn, run_id, data, actor):
    c = conn.cursor()
    if not _run_row(c, run_id):
        raise ValueError('运行版本不存在')
    metric_id = str(data.get('metric_id') or '').strip()
    if not metric_id:
        raise ValueError('metric_id 必填')
    dimension = data.get('dimension')
    if isinstance(dimension, str):
        try:
            dimension = json.loads(dimension or '{}')
        except ValueError:
            raise ValueError('dimension 需为 JSON 对象')
    dimension = dimension or {}
    if not isinstance(dimension, dict):
        raise ValueError('dimension 需为 JSON 对象')
    mode = str(data.get('adjustment_mode') or 'replace')
    if mode not in ADJUST_MODES:
        raise ValueError('adjustment_mode 只能是 %s' % ' / '.join(ADJUST_MODES))
    reason = str(data.get('reason') or '').strip()
    if not reason:
        raise ValueError('调整必须填写原因')
    after = data.get('after_value')
    if after is None:
        raise ValueError('after_value 必填')
    target = c.execute('SELECT * FROM report_metrics WHERE run_id=? AND metric_id=? '
                       'AND dimension_json=?', (run_id, metric_id, _dj(dimension))).fetchone()
    if not target:
        raise ValueError('该运行版本不存在此指标维度，请先在界面选择指标行')
    if str(target['data_status']) == 'manual':
        raise ValueError('该指标已被人工调整，请先驳回原调整')
    dup = c.execute("SELECT id FROM report_adjustments WHERE run_id=? AND metric_id=? AND "
                    "dimension_json=? AND review_status IN ('pending','approved')",
                    (run_id, metric_id, _dj(dimension))).fetchone()
    if dup:
        raise ValueError('该指标维度已有待审或已批准的调整：%s' % dup['id'])
    aid = 'RAD' + uuid.uuid4().hex[:20].upper()
    evidence = data.get('evidence') or []
    c.execute('INSERT INTO report_adjustments (id, run_id, metric_id, dimension_json, '
              'adjustment_mode, before_json, after_json, reason, formula, basis, evidence_json, '
              'created_by, created_at, review_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
              (aid, run_id, metric_id, _dj(dimension), mode,
                 target['effective_value_json'], json.dumps(after, ensure_ascii=False), reason,
                 str(data.get('formula') or '').strip() or None,
                 str(data.get('basis') or '').strip() or None,
                 json.dumps({'manual': True, 'items': evidence if isinstance(evidence, list)
                             else []}, ensure_ascii=False), actor, now_iso(), 'pending'))
    return dict(c.execute('SELECT * FROM report_adjustments WHERE id=?', (aid,)).fetchone())


def review_adjustment(conn, adj_id, action, note, actor):
    if action not in ('confirm', 'reject'):
        raise ValueError('action 只能是 confirm 或 reject')
    note = str(note or '').strip()
    if action == 'reject' and not note:
        raise ValueError('驳回调整必须填写原因')
    c = conn.cursor()
    row = c.execute('SELECT * FROM report_adjustments WHERE id=?', (adj_id,)).fetchone()
    if not row:
        raise ValueError('调整记录不存在')
    if row['review_status'] != 'pending':
        raise ValueError('只有待审调整可以审核')
    c.execute('UPDATE report_adjustments SET review_status=?, reviewed_by=?, reviewed_at=?, '
              'review_note=? WHERE id=?',
              ('approved' if action == 'confirm' else 'rejected', actor, now_iso(), note or None,
               adj_id))
    return dict(c.execute('SELECT * FROM report_adjustments WHERE id=?', (adj_id,)).fetchone())


def run_detail(conn, run_id):
    c = conn.cursor()
    run = _run_row(c, run_id)
    if not run:
        return None
    metrics = [dict(r) for r in c.execute(
        'SELECT metric_id, dimension_json, effective_value_json, raw_value_json, unit, '
        'data_status, quality_status, coverage_json, adjustment_refs_json, quality_flags_json '
        'FROM report_metrics WHERE run_id=? ORDER BY metric_id, dimension_json', (run_id,))]
    issues = [dict(r) for r in c.execute(
        'SELECT * FROM report_issues WHERE run_id=? ORDER BY severity, issue_type', (run_id,))]
    return {'run': run, 'metrics': metrics, 'issues': issues,
            'schemaVersion': SCHEMA_VERSION, 'caliberVersion': CALIBER_VERSION,
            'generatedAt': run.get('generated_at') or time.strftime('%Y-%m-%dT%H:%M:%S')}


# ---------- 接口 ----------

EXPORT_MIME = {'md': ('text/markdown; charset=utf-8', 'md'),
              'html': ('text/html; charset=utf-8', 'html'),
              'csv': ('text/csv; charset=utf-8', 'csv'),
              'evidence': ('text/markdown; charset=utf-8', 'evidence.md'),
              'pdf': ('application/pdf', 'pdf'),
              'docx': ('application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                       'docx')}


def render_export(conn, run_id, fmt):
    from flask import Response
    import urllib.parse

    fmt = (fmt or 'md').lower()
    if fmt not in EXPORT_MIME:
        raise ValueError('导出格式只能是 %s' % ' / '.join(EXPORT_MIME))
    c = conn.cursor()
    run = _run_row(c, run_id)
    if not run:
        raise KeyError(run_id)
    if fmt == 'csv':
        body = EXP.render_metrics_csv(c, run_id)
    elif fmt == 'evidence':
        body = EXP.render_evidence_md(conn, run_id)
    else:
        doc = DOC.build_document(conn, run_id)
        if fmt == 'html':
            body = EXP.render_html(doc)
        elif fmt == 'pdf':
            body = EXP.render_pdf(doc)
        elif fmt == 'docx':
            body = EXP.render_docx(doc)
        else:
            body = EXP.render_markdown(doc)
    mime, suffix = EXPORT_MIME[fmt]
    if fmt in ('pdf', 'docx'):
        name = '%s 月报 %s.%s' % (run['month'], run_id, suffix)
    else:
        name = '%s 月报 %s · %s.%s' % (run['month'], run_id,
                                       EXP.STATUS_LABEL.get(run['status'],
                                                            run['status']), suffix)
    data = body if isinstance(body, bytes) else body.encode('utf-8')
    return Response(data, mimetype=mime, headers={
        'Content-Disposition': "attachment; filename*=UTF-8''%s" % urllib.parse.quote(name),
        'X-Run-Id': run_id, 'X-Report-Status': run['status']})


def create_blueprint(get_db, require_auth, require_perm, audit_write=None):
    """注册正式月报的生成、审核发布与导出接口（依赖由 server.py 注入）。"""
    from flask import Blueprint, jsonify, request

    bp = Blueprint('monthly_generate', __name__, url_prefix='/api/report/monthly')

    @bp.route('/generate', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_generate')
    def mg_generate(user):
        data = request.get_json(silent=True) or {}
        month = _norm_month(data.get('month'))
        if not RUN_LOCK.acquire(blocking=False):
            return jsonify({'error': '月报正在生成，请等本次完成后重试'}), 409
        conn = get_db()
        try:
            try:
                doc = generate_report(conn, month, user, data.get('note'))
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '生成失败：%s' % e}), 500
        finally:
            conn.close()
            RUN_LOCK.release()
        if audit_write:
            audit_write(user, '月报', '生成运行版本', doc['run']['id'],
                        json.dumps({'month': month, 'status': doc['status'],
                                    'stats': doc.get('stats')}, ensure_ascii=False)[:1000])
        return jsonify({'ok': True, 'runId': doc['run']['id'], 'report': doc})

    @bp.route('/report/<run_id>', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def mg_report(user, run_id):
        conn = get_db()
        try:
            doc = DOC.build_document(conn, run_id)
            if not doc:
                return jsonify({'error': '运行版本不存在'}), 404
            return jsonify({'report': doc})
        finally:
            conn.close()

    @bp.route('/report/<run_id>/detail', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def mg_report_detail(user, run_id):
        conn = get_db()
        try:
            detail = run_detail(conn, run_id)
            if not detail:
                return jsonify({'error': '运行版本不存在'}), 404
            return jsonify(detail)
        finally:
            conn.close()

    @bp.route('/report/<run_id>/status', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_approve')
    def mg_status(user, run_id):
        action = str((request.get_json(silent=True) or {}).get('action') or '')
        if action not in STATUS_FLOW:
            return jsonify({'error': '不支持的操作：%s' % action}), 400
        data = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            try:
                out = set_run_status(conn, run_id, action, user, data.get('note'))
                conn.commit()
            except KeyError:
                conn.rollback()
                return jsonify({'error': '运行版本不存在'}), 404
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e),
                                'blockers': getattr(e, 'blockers', None) or []}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '操作失败：%s' % e}), 500
        finally:
            conn.close()
        if audit_write:
            audit_write(user, '月报', {'submit': '提交审核', 'publish': '发布月报',
                                       'reject': '驳回月报', 'reopen': '退回草稿'}[action],
                        run_id, str(data.get('note') or '')[:500])
        return jsonify({'ok': True, 'run': out['run']})

    @bp.route('/report/<run_id>/export', methods=['GET'])
    @require_auth
    @require_perm('monthly_report_export')
    def mg_export(user, run_id):
        conn = get_db()
        try:
            try:
                resp = render_export(conn, run_id, request.args.get('format') or 'md')
            except KeyError:
                return jsonify({'error': '运行版本不存在'}), 404
            except ValueError as e:
                return jsonify({'error': str(e)}), 400
        finally:
            conn.close()
        if audit_write:
            audit_write(user, '月报', '导出月报', run_id,
                        'format=%s' % (request.args.get('format') or 'md'))
        return resp

    @bp.route('/report/<run_id>/adjustments', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_edit')
    def mg_create_adjustment(user, run_id):
        data = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            try:
                row = create_adjustment(conn, run_id, data, user)
                conn.commit()
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '写入失败：%s' % e}), 500
        finally:
            conn.close()
        if audit_write:
            audit_write(user, '月报', '新增指标调整', row['id'],
                        json.dumps({'run': run_id, 'metric': row['metric_id'],
                                    'mode': row['adjustment_mode'],
                                    'reason': row['reason']}, ensure_ascii=False)[:1000])
        return jsonify({'ok': True, 'record': row})

    @bp.route('/adjustment/<adj_id>/review', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_approve')
    def mg_review_adjustment(user, adj_id):
        data = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            try:
                row = review_adjustment(conn, adj_id, str(data.get('action') or ''),
                                        data.get('note'), user)
                conn.commit()
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '审核失败：%s' % e}), 500
        finally:
            conn.close()
        if audit_write:
            audit_write(user, '月报', '审核指标调整', adj_id,
                        '%s；%s' % (data.get('action'), str(data.get('note') or ''))[:500])
        return jsonify({'ok': True, 'record': row})

    return bp
