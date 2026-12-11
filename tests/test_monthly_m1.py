# -*- coding: utf-8 -*-
"""月报改造 M0/M1 验收：规范化表、字典、迁移幂等、只读接口。

运行：python tests/test_monthly_m1.py
使用临时数据库和试用授权，不触碰生产库、生产授权和任何生产凭据。
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

results = []
ADMIN = None


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:300]) if detail else '')


def api(path, data=None, token=None, method=None):
    req = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path),
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def start_server():
    log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                            cwd=ROOT, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            return proc
        except Exception:
            time.sleep(0.25)
    return proc


def stop_server(proc):
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def seed_legacy_data():
    """直接写隔离库的 mart 表和 state，模拟历史数据。"""
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    settings = {
        'rooms': [
            {'no': '1101', 'building': '一教', 'roomType': '多媒体教室'},
            {'no': '2201', 'building': '二教', 'roomType': '多媒体教室'},
        ],
        'scheduleScope': {'zones': [
            {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$',
             'zone': '多媒体教室', 'enabled': True},
            {'id': 'z_lab', 'name': '机房', 'match': '机房', 'zone': '机房', 'enabled': True},
        ]},
        'partCatalog': [{'id': 'pc1', 'name': '电池', 'unit': '个'}],
    }
    state = {'v': 1, 'settings': settings, 'tickets': [], 'patrols': [],
             'assets': {'devices': []}, 'kb': {'articles': []}}
    con.execute('INSERT OR REPLACE INTO state (id, json, updated_at, rev) VALUES (1,?,?,0)',
                (json.dumps(state, ensure_ascii=False), '2026-12-01T00:00:00'))

    ticket_cols = ('id, created_at, caller, phone, room, building, device, devices, fault, urgency, '
                   'status, source, period, stage, log_type, assignee, assigned_at, accepted_at, '
                   'arrived_at, resolved_at, closed_at, duration_min, solved, satisfaction, parts, '
                   'helpers, remark, updated_at')
    tickets = [
        # 有效维修：故障可映射、站点可映射
        ('T1', '2026-11-03T09:00', '', '', '1101', '一教', '', '', '中控/开机故障', '常规',
         'closed', '', '', '', 'repair', '周杨', '', '', '', '', '', 30, 1, 5, '', '', '', ''),
        # 故障为空：待审核
        ('T2', '2026-11-03T10:00', '', '', '1101', '一教', '', '', '', '常规',
         'closed', '', '', '', 'repair', '周杨', '', '', '', '', '', 20, 1, 5, '', '', '', ''),
        # 巡检日志，已被任务 PT1 覆盖：应判重复
        ('T3', '2026-11-03T08:00', '', '', '', '一教', '', '', '服务类', '常规',
         'closed', '', '', '', 'patrol', '周杨', '', '', '', '', '', 20, 1, 5, '', '', '', ''),
        # 巡检日志，无任务关联：按业务确认计入正式班次
        ('T4', '2026-11-04T08:00', '', '', '', '二教', '', '', '服务类', '常规',
         'closed', '', '', '', 'patrol', '刘丽', '', '', '', '', '', 20, 1, 5, '', '', '', ''),
        # 巡检日志，关联的巡视任务未完成：冲突待审核
        ('T7', '2026-11-04T20:00', '', '', '', '二教', '', '', '服务类', '常规',
         'closed', '', '', '', 'patrol', '刘丽', '', '', '', '', '', 20, 1, 5, '', '', '', ''),
        # 系统更新分类：待审核
        ('T5', '2026-11-05T09:00', '', '', '2201', '二教', '', '', '网络/软件', '常规',
         'closed', '', '', '系统软件更新', 'repair', '刘丽', '', '', '', '', '', 30, 1, 5,
         '', '', '', ''),
        # 站点未映射：unallocated，但记录有效
        ('T6', '2026-11-05T11:00', '', '', '', '其他', '', '', '投影仪问题', '常规',
         'closed', '', '', '', 'repair', '刘丽', '', '', '', '', '', 30, 1, 5, '', '', '', ''),
    ]
    for t in tickets:
        con.execute('INSERT OR REPLACE INTO tickets_mart (%s) VALUES (%s)'
                    % (ticket_cols, ','.join(['?'] * len(t))), t)

    patrol_cols = ('id, date, period, name, plan, building, assignee, status, at, by, remark, '
                   'abnormal, log_no, repair_no, fail_count, total_count, results_json, auto, updated_at')
    patrols = [
        ('PT1', '2026-11-03', 'am', '上午巡检', '全校', '一教', '周杨', 'done',
         '2026-11-03T08:05', '周杨', '', '', 'T3', '', 0, 5, '{}', 0, '2026-11-03T08:05'),
        ('PT2', '2026-11-03', 'pm', '下午巡检', '全校', '一教', '周杨', 'done',
         '2026-11-03T19:53', '当班工程师', '超时自动完成', '', '', '', 0, 5, '{}', 1,
         '2026-11-03T19:53'),
        ('PT3', '2026-11-04', 'am', '上午巡检', '全校', '二教', '刘丽', 'missed',
         '', '', '', '', '', '', 0, 5, '{}', 0, '2026-11-04T12:00'),
        ('PT4', '2026-11-04', 'ev', '晚间巡检', '全校', '二教', '刘丽', 'missed',
         '', '', '', '', 'T7', '', 0, 5, '{}', 0, '2026-11-04T20:30'),
    ]
    for p in patrols:
        con.execute('INSERT OR REPLACE INTO patrols_mart (%s) VALUES (%s)'
                    % (patrol_cols, ','.join(['?'] * len(p))), p)

    part_cols = ('id, ticket_no, part_name, qty, unit, custom, date, room, building, assignee, '
                 'fault, stage, updated_at')
    parts = [
        ('T1#1', 'T1', '电池', 2, '个', 0, '2026-11-03', '1101', '一教', '周杨', '中控/开机故障', '', ''),
        ('T1#2', 'T1', '功放', 1, '', 0, '2026-11-03', '1101', '一教', '周杨', '中控/开机故障', '', ''),
        ('T1#3', 'T1', '屏蔽仪', 1, '', 0, '2026-11-03', '1101', '一教', '周杨', '中控/开机故障', '', ''),
        ('T1#4', 'T1', '监控摄像机', 1, '', 0, '2026-11-03', '1101', '一教', '周杨', '中控/开机故障', '', ''),
        ('T5#1', 'T5', '投影仪', 1, '台', 0, '2026-11-05', '2201', '二教', '刘丽', '网络/软件', '', ''),
    ]
    for p in parts:
        con.execute('INSERT OR REPLACE INTO part_usage_mart (%s) VALUES (%s)'
                    % (part_cols, ','.join(['?'] * len(p))), p)

    slots = [{'index': i, 'start': '08:00', 'end': '08:45', 'minutes': 45} for i in range(1, 14)]
    for d in ('2026-11-03', '2026-11-05'):
        con.execute('INSERT OR REPLACE INTO schedule_days '
                    '(date, weekday, slots_json, source_name, source_sha256, imported_at, '
                    'imported_by, room_count, regular_rooms, class_count, borrow_count, exam_count) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                    (d, '周一', json.dumps(slots), 'test.pdf', 'sha-' + d, '2026-11-06T10:00:00',
                     'admin', 5, 4, 0, 0, 0))
        rooms = [
            ('松1101', '一教', '1101', 0, 0b111, 0, 0),
            ('图文1号机房', '图文', '', 1, 0b1111, 0, 0),
            ('机房', '图文', '', 1, 0b1, 0, 0),
            ('待定', '', '', 1, 0b1, 0, 0),
            ('松2201', '二教', '2201', 0, 0b1, 0b1, 0),   # 同一节同时课和借：冲突
        ]
        for name, building, digits, special, cmask, bmask, emask in rooms:
            con.execute('INSERT OR REPLACE INTO schedule_rooms '
                        '(date, name, building, digits, capacity, special, class_mask, borrow_mask, '
                        'exam_mask) VALUES (?,?,?,?,?,?,?,?,?)',
                        (d, name, building, digits, 50, special, cmask, bmask, emask))
    con.commit()
    con.close()


def main():
    global ADMIN
    proc = start_server()
    try:
        code, r = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})
        ADMIN = r.get('token')
        check('登录成功', code == 200 and ADMIN, r)

        code, r = api('/api/report/monthly?month=2026-11', token=ADMIN)
        check('月报概览接口可用', code == 200 and r.get('caliberVersion') == 'monthly-v2', r)
        check('空库时工作记录为 0 且未伪造快照',
              code == 200 and r.get('readiness', {}).get('workRecords', {}).get('total') == 0)

        code, perms = api('/api/permissions', token=ADMIN)
        keys = [p['key'] for p in perms.get('permissions', [])]
        check('新增 4 个月报权限点',
              all(k in keys for k in ('monthly_report_generate', 'monthly_report_edit',
                                      'monthly_report_approve', 'monthly_report_export')), keys)
    finally:
        stop_server(proc)

    seed_legacy_data()

    import monthly_report
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    state_obj = json.loads(con.execute('SELECT json FROM state WHERE id=1').fetchone()['json'])
    stats1 = monthly_report.migrate(con, state_obj, actor='test')
    con.commit()
    stats2 = monthly_report.migrate(con, state_obj, actor='test')
    con.commit()

    def q(sql, args=()):
        return con.execute(sql, args).fetchall()

    check('迁移可重复执行且不产生重复工作记录',
          q('SELECT COUNT(*) FROM work_records')[0][0] ==
          q('SELECT COUNT(DISTINCT id) FROM work_records')[0][0] and
          stats1['tickets']['total'] == stats2['tickets']['total'],
          (stats1.get('tickets'), stats2.get('tickets')))

    rows = {r['legacy_ticket_no']: r for r in q(
        'SELECT * FROM work_records WHERE legacy_ticket_no IS NOT NULL')}
    check('有效维修记录：故障组和站点均已判定',
          rows['T1']['record_status'] == 'valid' and rows['T1']['fault_group'] == 'FG_ZK'
          and rows['T1']['site_type'] == 'media', dict(rows['T1']))
    check('故障未映射的记录进入待审核',
          rows['T2']['record_status'] == 'pending_review' and rows['T2']['fault_group'] is None)
    check('已被巡视任务覆盖的巡检日志判为重复且不计入实际工作',
          rows['T3']['record_status'] == 'duplicate' and rows['T3']['actual_work'] == 0)
    check('无任务关联的历史巡检日志计入正式班次',
          rows['T4']['record_status'] == 'valid' and rows['T4']['actual_work'] == 1
          and rows['T4']['work_type'] == 'inspection_shift', dict(rows['T4']))
    check('关联任务未完成的巡检日志判为冲突待审核',
          rows['T7']['record_status'] == 'pending_review' and rows['T7']['actual_work'] == 1,
          dict(rows['T7']))
    check('按业务确认计入的日志在证据中留痕',
          json.loads(rows['T4']['evidence_json']).get('countedByConfirmation') is True,
          rows['T4']['evidence_json'])
    check('系统更新分类只作候选，不直接认定',
          rows['T5']['work_type'] == 'system_update' and rows['T5']['record_status'] == 'pending_review')
    check('未映射站点进入 unallocated 而不是被丢弃',
          rows['T6']['site_type'] == 'unallocated' and rows['T6']['record_status'] == 'valid')

    check('影响字段迁移后保持 NULL，未被推断为 0',
          all(r['teaching_interrupted'] is None and r['downtime_minutes'] is None
              and r['major_incident'] is None for r in q('SELECT * FROM work_records')))

    pt = {r['patrol_task_id']: r for r in q(
        "SELECT * FROM work_records WHERE source_type='patrol'")}
    check('人工完成的巡视任务生成有效班次',
          pt['PT1']['record_status'] == 'valid' and pt['PT1']['actual_work'] == 1)
    check('超时自动补录任务不计入实际班次',
          pt['PT2']['record_status'] == 'excluded' and pt['PT2']['actual_work'] == 0)
    check('未完成任务不生成工作记录', 'PT3' not in pt)

    check('关键设备名称进入更换候选而不是耗材',
          q("SELECT COUNT(*) FROM asset_replacements WHERE asset_name='功放'")[0][0] == 1 and
          q("SELECT COUNT(*) FROM material_usages WHERE material_name='功放'")[0][0] == 0)
    check('关键设备候选带出字典类别',
          q("SELECT asset_category FROM asset_replacements WHERE asset_name='功放'")[0][0] == '功放')
    check('扩充关键字已全部启用并参与判定',
          q("SELECT COUNT(*) FROM keyword_defs WHERE kind='key_asset' AND active=0")[0][0] == 0 and
          q("SELECT COUNT(*) FROM keyword_defs WHERE kind='key_asset' AND active=1")[0][0] == 15 and
          q("SELECT COUNT(*) FROM asset_replacements WHERE asset_name='投影仪'")[0][0] == 1 and
          q("SELECT COUNT(*) FROM material_usages WHERE material_name='投影仪'")[0][0] == 0)
    check('与安装项目重叠的关键设备按关键设备判定并留痕',
          q("SELECT COUNT(*) FROM asset_replacements WHERE asset_name='屏蔽仪'")[0][0] == 1 and
          q("SELECT COUNT(*) FROM material_usages WHERE material_name='屏蔽仪'")[0][0] == 0 and
          json.loads(q("SELECT evidence_json FROM asset_replacements "
                       "WHERE asset_name='屏蔽仪'")[0][0]).get('overlapInstallItem') == ['屏蔽仪'])
    check('纯安装项目设备仍不进入耗材也不进入关键设备',
          q("SELECT COUNT(*) FROM material_usages WHERE material_name='监控摄像机'")[0][0] == 0 and
          q("SELECT COUNT(*) FROM asset_replacements WHERE asset_name='监控摄像机'")[0][0] == 0)
    check('普通耗材进入待确认使用记录',
          q("SELECT COUNT(*) FROM material_usages WHERE material_name='电池' AND status='pending'")[0][0] == 1)

    cov = dict((r['date'], r['status']) for r in q('SELECT date, status FROM schedule_coverage'))
    check('未导入课表日期标记为 missing 而不是 0',
          cov.get('2026-11-04') == 'missing' and cov.get('2026-11-03') == 'imported', cov)
    rooms = {(r['date'], r['name']): r for r in q(
        'SELECT date, name, site_type, room_class FROM schedule_rooms')}
    check('机房显式映射为 lab',
          rooms[('2026-11-03', '图文1号机房')]['site_type'] == 'lab')
    check('版式行判为 layout 且不产生课时占用',
          rooms[('2026-11-03', '待定')]['room_class'] == 'layout' and
          q("SELECT COUNT(*) FROM schedule_slot_occupancy WHERE room_name='待定'")[0][0] == 0)
    check('仅写「机房」的行按分组标题判为 layout',
          rooms[('2026-11-03', '机房')]['room_class'] == 'layout' and
          q("SELECT COUNT(*) FROM schedule_slot_occupancy WHERE room_name='机房'")[0][0] == 0 and
          q("SELECT COUNT(*) FROM schedule_parse_issues WHERE detail LIKE '%机房%'")[0][0] >= 1,
          dict(rooms[('2026-11-03', '机房')]))
    sm = q("SELECT site_type, source, confirmed_by FROM site_mappings "
           "WHERE match_pattern='1号学院楼同传室'")
    check('人工确认的教室归属写入映射并标记来源',
          len(sm) == 1 and sm[0]['site_type'] == 'unallocated' and sm[0]['source'] == 'manual'
          and sm[0]['confirmed_by'] == '业务确认', [dict(r) for r in sm])
    check('同一节多种标记保留冲突并标记待处理',
          q("SELECT COUNT(*) FROM schedule_slot_occupancy WHERE conflict_flag=1 "
            "AND resolution_status='pending'")[0][0] >= 1)

    check('mart 投影回填工作记录关联',
          q("SELECT work_record_id, record_status FROM tickets_mart WHERE id='T1'")[0][0] is not None)
    check('导入批次和行级血缘已记录',
          q('SELECT COUNT(*) FROM import_batches')[0][0] == 4 and
          q('SELECT COUNT(*) FROM import_rows')[0][0] > 0)

    rd = monthly_report.readiness(con, '2026-11')
    check('完整性概览按自然月计算预期与缺失',
          rd['schedule']['expectedDays'] == 30 and rd['schedule']['importedDays'] == 2
          and rd['schedule']['missingDays'] == 28
          and rd['schedule']['coverage'].get('missing') == 28, rd['schedule'])
    check('缺失日期清单与自然月一致',
          rd['schedule']['missingDates'][:2] == ['2026-11-01', '2026-11-02']
          and len(rd['schedule']['missingDates']) == 28, rd['schedule']['missingDates'][:5])
    rd12 = monthly_report.readiness(con, '2026-12')
    check('未导入的月份也按自然月给出缺失而不是 0',
          rd12['schedule']['expectedDays'] == 31 and rd12['schedule']['importedDays'] == 0
          and rd12['schedule']['missingDays'] == 31, rd12['schedule'])
    con.close()

    proc = start_server()
    try:
        code, r = api('/api/report/monthly?month=2026-11', token=ADMIN)
        check('迁移后接口返回工作记录与覆盖情况',
              code == 200 and r['readiness']['workRecords']['total'] > 0
              and r['readiness']['monthRecords']['month'] == '2026-11', r.get('readiness'))
        code, src = api('/api/report/monthly/sources?month=2026-11', token=ADMIN)
        check('来源血缘接口返回导入批次',
              code == 200 and len(src.get('batches', [])) == 4, src.get('batches'))
        code, r = api('/api/report/monthly/runs/RUN-NONE', token=ADMIN)
        check('未生成的运行版本返回 404 而不是伪造数据', code == 404, r)
        code, r = api('/api/report/monthly')
        check('未登录访问被拒绝', code == 401, r)

        # ---------- 界面触发的数据迁移入口 ----------
        code, r = api('/api/report/monthly/migrate', {})
        check('未登录执行迁移被拒绝', code == 401, r)
        total_before = api('/api/report/monthly?month=2026-11', token=ADMIN)[1][
            'readiness']['workRecords']['total']
        code, r = api('/api/report/monthly/migrate', {}, token=ADMIN)
        check('管理员可在界面触发迁移并拿到统计',
              code == 200 and r.get('ok')
              and r.get('stats', {}).get('caliberVersion') == 'monthly-v2', r)
        total_after = api('/api/report/monthly?month=2026-11', token=ADMIN)[1][
            'readiness']['workRecords']['total']
        check('界面迁移与命令行迁移结果一致（记录数不变）',
              total_after == total_before, (total_before, total_after))
        code, r = api('/api/report/monthly?month=2026-11', token=ADMIN)
        mig = r['readiness']['migration'] or {}
        check('迁移留痕写入执行人与时间',
              mig.get('stats', {}).get('actor') == 'admin' and bool(mig.get('at')), mig)
    finally:
        stop_server(proc)

    bad = [i for i, ok in enumerate(results) if not ok]
    print('\n%d/%d 通过' % (len(results) - len(bad), len(results)))
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
