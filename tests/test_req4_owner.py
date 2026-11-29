# -*- coding: utf-8 -*-
"""四需求① · 责任人双轨模型测试（TC-29~TC-32、TC-34）。

隔离临时库 + 临时端口。验证：
  主档 assignee 永久锁定、本次处理人由服务端按登录态强制生成、
  前端伪造无效、未绑定账号兜底、改派只进流水、报表工作量口径不变。
TC-33（迁移对账）在 B13 由 tools/migrate_daily_ack.py 的 dry-run 验证。

运行：python tests/test_req4_owner.py
"""
import datetime
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req4owner_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()
results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:180]) if detail else '')


def req(path, token=None, data=None, method=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path), data=body,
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
            return e.code, None


def ticket(no, days, status, assignee, action):
    return {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': status, 'solved': False,
        'assignee': assignee, 'action': action, 'desc': '开机无信号',
        'summary': '开机无信号', 'detail': '', 'parts': '', 'helpers': '',
        'period': 'morning', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规',
        'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
        'resolvedAt': D(days) + 'T09:20:00', 'closedAt': '',
        'unfixedSince': D(days), 'handlingRecords': [], 'handlingSeq': 0,
        'timeline': [{'at': D(days) + 'T09:00:00', 'text': '日志填报', 'by': assignee, 'type': 'create'}],
    }


env = os.environ.copy()
env['DHU_OPS_PORT'] = str(PORT)
env['DHU_OPS_DB'] = DB
env['DHU_OPS_INITIAL_ADMIN_PWD'] = 'admin123'
env['DHU_OPS_HOST'] = '127.0.0.1'
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

try:
    up = False
    for _ in range(60):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            up = True; break
        except Exception:
            time.sleep(0.2)
    check('服务启动', up)
    if not up:
        raise SystemExit(1)

    code, d = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
    admin = d.get('token', '')
    check('管理员登录', code == 200 and bool(admin), code)

    seed = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {'engineers': [{'name': '周佳辉', 'active': True},
                                   {'name': '周围伟', 'active': True},
                                   {'name': '李四', 'active': True},
                                   {'name': '赵六', 'active': True}],
                     'schedule': {TODAY.isoformat(): ['周佳辉', '周围伟', '李四']},
                     'faultTypes': [], 'rooms': []},
        'tickets': [
            ticket('O-001', 3, 'unfixed', '周佳辉', '重启后恢复正常，但是没有修复'),
            ticket('O-002', 5, 'follow', '周佳辉', '等待厂商寄送主板'),
        ],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    code, d = req('/api/state', token=admin, data=seed)
    check('初始化 state', code == 200 and d.get('rev') == 1, d)

    # 报表工作量基线（Q1-4：仍按主档 assignee 统计）
    q = '?from=%s&to=%s' % (D(10), D(0))
    code, rep_before = req('/api/report/summary' + q, token=admin)
    eng_before = {e.get('name'): e.get('total') for e in (rep_before or {}).get('engineers', [])}
    check('报表 summary 可读', code == 200 and 'engineers' in (rep_before or {}), code)

    # 建两个账号：一个绑定工程师姓名，一个故意不绑定
    for name, display in [('handler1', '周围伟'), ('unbound', '赵六')]:
        code, d = req('/api/users', token=admin,
                      data={'name': name, 'pwd': 'Test@12345678',
                            'display_name': display, 'role': '工程师'})
        check('创建账号 ' + name, code == 200 and d.get('ok') is True, d)
        code, d = req('/api/users/%s/permissions' % name, token=admin, method='PUT',
                      data={'permissions': ['daily-log', 'reports']})
        check('授权 ' + name, code == 200, d)
    code, d = req('/api/users/handler1/engineer', token=admin, method='PUT',
                  data={'engineerName': '周围伟'})
    check('绑定 handler1 → 周围伟', code == 200, (code, d))

    code, d = req('/api/login', data={'name': 'handler1', 'pwd': 'Test@12345678'})
    h1 = d.get('token', '')
    code, d = req('/api/login', data={'name': 'unbound', 'pwd': 'Test@12345678'})
    ub = d.get('token', '')
    check('两个普通账号登录', bool(h1) and bool(ub), (bool(h1), bool(ub)))

    def state():
        c, s = req('/api/state', token=admin)
        return s

    def find(st, no):
        return next(t for t in st['tickets'] if t['no'] == no)

    # ---- TC-29 / TC-30 ----
    st0 = state()
    t0 = find(st0, 'O-001')
    orig_assignee = t0['assignee']
    orig_action = t0['action']
    code, d = req('/api/tickets/O-001/handling', token=h1,
                  data={'result': 'follow', 'action': '还没有处理好',
                        'followUpDate': D(-4), 'followUpPlan': '等配件',
                        'assignee': '李四',                 # 旧字段名（改派）
                        'byName': '伪造的处理人', 'byUser': 'hacker',  # 伪造身份
                        'baseRev': st0['rev']})
    check('TC-29 再次处置 200', code == 200, (code, d))
    st1 = state()
    t1 = find(st1, 'O-001')
    rec = (t1.get('handlingRecords') or [])[-1]
    check('TC-29 主档 assignee 逐字节不变', t1['assignee'] == orig_assignee,
          (orig_assignee, t1['assignee']))
    check('TC-29 处置流水 +1', len(t1.get('handlingRecords') or []) == 1,
          len(t1.get('handlingRecords') or []))
    check('TC-29 流水 byUser = 登录账号', rec.get('byUser') == 'handler1', rec.get('byUser'))
    check('TC-30 伪造 byName/byUser 无效',
          rec.get('byName') != '伪造的处理人' and rec.get('byUser') != 'hacker' and
          rec.get('byName') == '周围伟', (rec.get('byName'), rec.get('byUser')))
    check('TC-29 新一轮结论为当前态，上一轮内容仍在原记录可追溯',
          t1['action'] == '还没有处理好' and orig_action == '重启后恢复正常，但是没有修复',
          t1['action'])
    check('TC-30 身份字段齐全（byDisplayName / bound）',
          rec.get('byDisplayName') == '周围伟' and rec.get('bound') is True,
          (rec.get('byDisplayName'), rec.get('bound')))

    # ---- TC-32 改派只进流水 ----
    code, d = req('/api/tickets/O-001/handling', token=h1,
                  data={'result': 'unfixed', 'action': '仍未解决',
                        'nextAssignee': '李四', 'baseRev': st1['rev']})
    check('TC-32 第二次处置 200', code == 200, (code, d))
    st2 = state()
    t2 = find(st2, 'O-001')
    rec2 = (t2.get('handlingRecords') or [])[-1]
    check('TC-32 改派只写流水 nextAssignee',
          rec2.get('nextAssignee') == '李四' and t2['assignee'] == orig_assignee,
          (rec2.get('nextAssignee'), t2['assignee']))
    check('TC-32 流水只追加不覆盖', len(t2.get('handlingRecords') or []) == 2,
          len(t2.get('handlingRecords') or []))

    # ---- TC-31 未绑定账号兜底 ----
    code, d = req('/api/tickets/O-002/handling', token=ub,
                  data={'result': 'unfixed', 'action': '未绑定账号处置',
                        'baseRev': st2['rev']})
    check('TC-31 未绑定账号处置不被拦截', code == 200, (code, d))
    st3 = state()
    t3 = find(st3, 'O-002')
    rec3 = (t3.get('handlingRecords') or [])[-1]
    check('TC-31 bound=false / byDisplayName 兜底',
          rec3.get('bound') is False and rec3.get('byDisplayName') == '赵六',
          (rec3.get('bound'), rec3.get('byDisplayName')))
    check('TC-31 原责任人仍不变', t3['assignee'] == '周佳辉', t3['assignee'])

    # ---- TC-34 报表工作量口径不变 ----
    code, rep_after = req('/api/report/summary' + q, token=admin)
    eng_after = {e.get('name'): e.get('total') for e in (rep_after or {}).get('engineers', [])}
    check('TC-34 工程师工作量按主档 assignee，数值不变',
          eng_before.get('周佳辉') == eng_after.get('周佳辉') and
          '周围伟' not in eng_after and '赵六' not in eng_after,
          (eng_before, eng_after))

    # 并发保护未退化
    check('处置后 rev 单调递增', st3['rev'] > st0['rev'], (st0['rev'], st3['rev']))
finally:
    try:
        proc.terminate(); proc.wait(timeout=5)
    except Exception:
        proc.kill()
    log.close()

passed = sum(results)
print('\n结果：%d/%d 通过' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
