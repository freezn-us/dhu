# -*- coding: utf-8 -*-
"""月报改造 M2 验收：人工补充录入与审核（耗材、关键设备、专项事件、工作日历）。

运行：.build-venv/Scripts/python.exe tests/test_monthly_m2_manual.py
使用临时数据库和试用授权，不触碰生产库。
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_manual_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:300]) if detail else '')


def req(path, token=None, data=None, method=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path), data=body,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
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


def main():
    proc = start_server()
    try:
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        admin = login.get('token')
        check('管理员登录', code == 200 and bool(admin), login)

        state = {'v': 2, 'tickets': [], 'patrols': [], 'assets': {'devices': []},
                 'kb': {'articles': []},
                 'settings': {'engineers': [{'name': '张工'}, {'name': '李工'}, {'name': '王工'}],
                              'rooms': [{'no': '1101', 'building': '一教', 'roomType': '多媒体教室'}]}}
        state['baseRev'] = 0
        code, r = req('/api/state', admin, state)
        check('写入基础配置', code == 200, r)

        tokens = {}
        for name, display, perms in (('editor', '张工', ['reports', 'monthly_report_edit']),
                                     ('approver', '李工', ['reports', 'monthly_report_approve']),
                                     ('viewer', '王工', ['reports'])):
            code, r = req('/api/users', admin, {'name': name, 'pwd': 'Test@12345',
                                                'display_name': display, 'role': '工程师'})
            check('创建用户 ' + name, code == 200, r)
            code, r = req('/api/users/%s/permissions' % name, admin, {'permissions': perms}, 'PUT')
            check('设置权限 ' + name, code == 200, r)
            code, r = req('/api/login', data={'name': name, 'pwd': 'Test@12345'})
            tokens[name] = r.get('token')
            check('登录 ' + name, code == 200 and bool(tokens[name]), r)

        # ---------- 权限分离 ----------
        body = {'material_name': '9号电池', 'usage_date': '2026-11-03', 'unit': '节',
                'quantity_type': 'exact', 'quantity_exact': 168, 'basis': '值班记录'}
        code, r = req('/api/report/monthly/manual/materials', tokens['viewer'], body)
        check('只读账号不能录入', code == 403, r)
        code, r = req('/api/report/monthly/manual/materials', tokens['approver'], body)
        check('审核账号不能录入', code == 403, r)
        code, r = req('/api/report/monthly/manual/materials', tokens['editor'], body)
        check('编辑账号可以录入', code == 200 and r['record']['status'] == 'pending', r)
        mat_id = (r.get('record') or {}).get('id')

        # ---------- 耗材校验 ----------
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '电池', 'usage_date': '2026-11-03', 'unit': '节',
                       'quantity_type': 'estimated', 'quantity_min': 10, 'quantity_max': 20,
                       'basis': '估算'})
        check('估算缺公式被拒绝', code == 400 and 'formula' in r.get('error', ''), r)
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '电池', 'usage_date': '2026-11-03', 'unit': '节',
                       'quantity_type': 'estimated', 'quantity_min': 30, 'quantity_max': 20,
                       'formula': 'x', 'basis': '估算'})
        check('最小值大于最大值被拒绝', code == 400, r)
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '电池', 'usage_date': '2026-11-03', 'unit': '节',
                       'quantity_type': 'exact', 'quantity_exact': 5})
        check('缺依据被拒绝', code == 400 and 'basis' in r.get('error', ''), r)
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '电池', 'usage_date': '2026-11-03', 'unit': '节',
                       'quantity_type': 'estimated', 'quantity_min': 168, 'quantity_max': 210,
                       'formula': '正常上课日 × 每日 8—10 节', 'basis': '工作日历与现场补充记录',
                       'report_unit': '件', 'conversion_factor': 1})
        check('估算记录保留最小/最大值且不写精确值',
              code == 200 and r['record']['quantity_exact'] is None
              and r['record']['quantity_min'] == 168 and r['record']['quantity_max'] == 210, r)

        # ---------- 关键设备与专项事件 ----------
        code, r = req('/api/report/monthly/manual/assets', admin,
                      {'asset_name': '功放', 'asset_category': '功放', 'replacement_date': '2026-11-05',
                       'quantity': 1, 'unit': '台', 'basis': '更换工单', 'room': '1101',
                       'building': '一教'})
        check('关键设备更换录入并按映射判定区域',
              code == 200 and r['record']['status'] == 'pending'
              and r['record']['site_type'] == 'media', r)
        asset_id = (r.get('record') or {}).get('id')

        code, r = req('/api/report/monthly/manual/events', admin,
                      {'event_type': 'exam_support', 'title': '期中考试保障',
                       'start_date': '2026-11-08', 'end_date': '2026-11-09', 'basis': '考试通知',
                       'sessions': [{'session_date': '2026-11-08', 'session_label': '上午场'},
                                    {'session_date': '2026-11-09', 'session_label': '下午场'}],
                       'items': [{'item_type': 'device', 'item_name': '屏蔽仪', 'quantity': 12,
                                  'unit': '台'}]})
        check('专项事件录入并保留场次与明细',
              code == 200 and len(r['record']['sessions']) == 2
              and len(r['record']['items']) == 1, r)
        event = r.get('record') or {}
        code, r = req('/api/report/monthly/manual/events', admin,
                      {'event_type': 'unknown_type', 'title': 'x', 'start_date': '2026-11-08',
                       'basis': 'y'})
        check('非法事件类型被拒绝', code == 400, r)

        # ---------- 工作日历 ----------
        code, r = req('/api/report/monthly/manual/calendar', admin,
                      {'date': '2026-11-08', 'site_type': 'media', 'expected': 0})
        check('非预期日期缺原因被拒绝', code == 400, r)
        code, r = req('/api/report/monthly/manual/calendar', admin,
                      {'date': '2026-11-08', 'site_type': 'media', 'expected': 0,
                       'reason': '校运会停课'})
        check('工作日历写入并记录确认人',
              code == 200 and r['record']['expected'] == 0
              and r['record']['confirmed_by'] == 'admin', r)

        # ---------- 审核 ----------
        code, r = req('/api/report/monthly/review', tokens['editor'],
                      {'target': 'material_usages', 'id': mat_id, 'action': 'confirm'})
        check('编辑账号不能审核', code == 403, r)
        code, r = req('/api/report/monthly/review', tokens['approver'],
                      {'target': 'material_usages', 'id': mat_id, 'action': 'confirm'})
        check('审核通过后状态为已确认',
              code == 200 and r['record']['status'] == 'confirmed'
              and r['record']['approved_by'] == 'approver', r)
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'material_usages', 'id': mat_id, 'action': 'confirm'})
        check('已审核记录不能重复审核', code == 400, r)
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'asset_replacements', 'id': asset_id, 'action': 'reject'})
        check('排除必须填写原因', code == 400, r)
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'asset_replacements', 'id': asset_id, 'action': 'reject',
                       'note': '实为耗材领用'})
        check('排除后保留记录与原因',
              code == 200 and r['record']['status'] == 'rejected', r)

        sid = event['sessions'][0]['id']
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'special_event_sessions', 'id': sid, 'action': 'confirm'})
        check('场次可单独审核',
              code == 200 and r['record']['status'] == 'confirmed'
              and json.loads(r['record']['evidence_json'])['review']['by'] == 'admin', r)

        # 待审核工作记录
        con = sqlite3.connect(DB)
        con.execute('INSERT INTO work_records (id, work_date, site_type, work_type, record_status, '
                    'actual_work, source_type, source_id, exclusion_reason, created_at, updated_at) '
                    "VALUES ('WR-TEST-1','2026-11-06','media','system_update','pending_review',1,"
                    "'legacy','T9','系统更新分类需人工确认','2026-11-06T00:00:00','2026-11-06T00:00:00')")
        con.commit()
        con.close()
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'work_records', 'id': 'WR-TEST-1', 'action': 'confirm'})
        check('待审核工作记录确认后计入实际工作',
              code == 200 and r['record']['record_status'] == 'valid'
              and r['record']['actual_work'] == 1 and r['record']['reviewed_by'] == 'admin', r)

        # ---------- 列表 ----------
        code, r = req('/api/report/monthly/manual?month=2026-11', admin)
        check('人工补充列表返回各类记录',
              code == 200 and len(r['materials']) == 2 and len(r['assetReplacements']) == 1
              and len(r['specialEvents']) == 1 and len(r['workCalendar']) == 1
              and len(r['specialEvents'][0]['sessions']) == 2,
              {k: (len(v) if isinstance(v, list) else v) for k, v in r.items()})

        con = sqlite3.connect(DB)
        n = con.execute("SELECT COUNT(*) FROM audit_logs WHERE category='月报'").fetchone()[0]
        con.close()
        check('录入与审核写入审计日志', n >= 5, n)
    finally:
        stop_server(proc)

    bad = [i for i, ok in enumerate(results) if not ok]
    print('\n%d/%d 通过' % (len(results) - len(bad), len(results)))
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
