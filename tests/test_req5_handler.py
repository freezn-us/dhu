# -*- coding: utf-8 -*-
"""B15 · 二次处理人下拉 服务端测试（TC-55~TC-68）。

隔离临时库 + 临时端口，不碰生产。验证：
  handlerName 排班校验、非当日排班保留项、byUser 反伪造、
  只覆盖本次流水、历史不动、主档 assignee 不动、老客户端混版兼容、
  无排班兜底、反复处置、并发不退化。

运行：python tests/test_req5_handler.py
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
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req5handler_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()
DAY = TODAY.isoformat()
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


def ticket(no, days, status, assignee, last_by, hist):
    return {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': status, 'solved': False,
        'assignee': assignee, 'lastHandledBy': last_by,
        'action': '首轮处理', 'desc': '开机无信号', 'summary': '开机无信号',
        'detail': '', 'parts': '', 'helpers': '', 'period': 'morning',
        'stage': '', 'logType': 'repair', 'caller': '现场记录', 'phone': '',
        'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin',
        'durationMin': 20, 'closedAt': '', 'unfixedSince': D(days),
        'handlingRecords': hist, 'handlingSeq': len(hist),
        'timeline': [{'at': D(days) + 'T09:00:00', 'text': '日志填报',
                      'by': assignee, 'type': 'create'}],
    }


old_rec = {'seq': 1, 'at': D(2) + 'T10:00:00', 'date': D(2), 'byUser': 'seed',
           'byName': '周佳辉', 'handlerName': '周佳辉', 'handlerFromDuty': True,
           'result': 'unfixed', 'action': '首轮未解决', 'type': 'handling', 'migrated': False}

ENGINEERS = ['周佳辉', '周围伟', '李四', '赵六', '王五']
DUTY = ['周佳辉', '周围伟', '李四']


def state():
    c, s = req('/api/state', token=admin)
    return s


def find(st, no):
    return next(t for t in st['tickets'] if t['no'] == no)


env = os.environ.copy()
env.update({'DHU_OPS_PORT': str(PORT), 'DHU_OPS_DB': DB,
            'DHU_OPS_INITIAL_ADMIN_PWD': 'admin123', 'DHU_OPS_HOST': '127.0.0.1'})
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

try:
    up = False
    for _ in range(80):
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
        'settings': {'engineers': [{'name': n, 'active': True} for n in ENGINEERS],
                     'schedule': {DAY: DUTY[:]}, 'faultTypes': [], 'rooms': []},
        'tickets': [
            ticket('H-001', 3, 'unfixed', '周佳辉', '周佳辉', [dict(old_rec)]),
            ticket('H-002', 5, 'follow', '李四', '李四', []),
            ticket('H-003', 4, 'unfixed', '王五', '王五', []),  # 不在排班
            ticket('H-004', 2, 'unfixed', '周佳辉', '周佳辉', []),
        ],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    code, d = req('/api/state', token=admin, data=seed)
    check('初始化 state', code == 200 and d.get('rev') == 1, d)

    # 建账号：绑定「周围伟」的普通用户；登录人 ≠ 所选处理人，验证反伪造
    code, d = req('/api/users', token=admin,
                  data={'name': 'handler1', 'pwd': 'Test@12345678',
                        'display_name': '周围伟', 'role': '工程师'})
    check('创建账号 handler1', code == 200 and d.get('ok') is True, d)
    req('/api/users/handler1/permissions', token=admin, method='PUT',
        data={'permissions': ['daily-log', 'reports']})
    code, d = req('/api/users/handler1/engineer', token=admin, method='PUT',
                  data={'engineerName': '周围伟'})
    check('绑定 handler1 → 周围伟', code == 200, (code, d))
    code, d = req('/api/login', data={'name': 'handler1', 'pwd': 'Test@12345678'})
    h1 = d.get('token', '')
    check('普通账号登录', code == 200 and bool(h1), code)

    # ---- TC-55 从排班中选人（登录人 ≠ 处理人）----
    st0 = state(); t0 = find(st0, 'H-001')
    assignee0 = t0['assignee']; hist0 = len(t0['handlingRecords'])
    code, d = req('/api/tickets/H-001/handling', token=h1,
                  data={'result': 'follow', 'action': '换李四跟进',
                        'followUpDate': D(-3), 'followUpPlan': '等主板',
                        'handlerName': '李四', 'byName': '伪造者', 'byUser': 'hacker',
                        'baseRev': st0['rev']})
    check('TC-55 选排班人员处置 200', code == 200, (code, d))
    st1 = state(); t1 = find(st1, 'H-001')
    rec1 = t1['handlingRecords'][-1]
    check('TC-55 byName/handlerName = 所选人',
          rec1.get('byName') == '李四' and rec1.get('handlerName') == '李四', rec1.get('byName'))
    check('TC-55 handlerFromDuty = True', rec1.get('handlerFromDuty') is True,
          rec1.get('handlerFromDuty'))
    check('TC-56 byUser 仍为真实登录账号（伪造无效）',
          rec1.get('byUser') == 'handler1' and rec1.get('loginName') == '周围伟',
          (rec1.get('byUser'), rec1.get('loginName')))
    check('TC-57 只覆盖本次流水，历史一条不动',
          len(t1['handlingRecords']) == hist0 + 1 and
          t1['handlingRecords'][0].get('byName') == '周佳辉' and
          t1['handlingRecords'][0].get('action') == '首轮未解决',
          len(t1['handlingRecords']))
    check('TC-57 主档 assignee 逐字节不变', t1['assignee'] == assignee0,
          (assignee0, t1['assignee']))
    check('TC-58 lastHandledBy 覆盖为本次所选人', t1.get('lastHandledBy') == '李四',
          t1.get('lastHandledBy'))
    check('TC-59 timeline 记录处理人',
          '处理人：李四' in (t1['timeline'][-1].get('text') or ''), t1['timeline'][-1])

    # ---- TC-60 非排班人员被拒 ----
    st2 = state()
    code, d = req('/api/tickets/H-002/handling', token=h1,
                  data={'result': 'unfixed', 'action': '赵六不在排班',
                        'handlerName': '赵六', 'baseRev': st2['rev']})
    check('TC-60 非当天排班人员返回 400', code == 400, (code, d))
    check('TC-60 返回错误码 HANDLER_NOT_IN_DUTY',
          (d or {}).get('code') == 'HANDLER_NOT_IN_DUTY', d)
    check('TC-60 返回当天排班名单',
          set((d or {}).get('duty') or []) == set(DUTY), (d or {}).get('duty'))
    st2b = state()
    check('TC-60 拒绝后 state.rev 不变', st2b['rev'] == st2['rev'], (st2['rev'], st2b['rev']))

    # ---- TC-61 非当日排班的当前处理人保留项可用 ----
    st3 = state()
    code, d = req('/api/tickets/H-003/handling', token=h1,
                  data={'result': 'unfixed', 'action': '原处理人继续跟进',
                        'handlerName': '王五', 'baseRev': st3['rev']})
    check('TC-61 当前处理人（非排班）保留项可用', code == 200, (code, d))
    st3b = state(); rec3 = find(st3b, 'H-003')['handlingRecords'][-1]
    check('TC-61 handlerFromDuty = False', rec3.get('handlerFromDuty') is False,
          rec3.get('handlerFromDuty'))

    # ---- TC-62 老客户端不传 handlerName → 混版兼容 ----
    st4 = state()
    code, d = req('/api/tickets/H-004/handling', token=h1,
                  data={'result': 'unfixed', 'action': '老客户端提交',
                        'baseRev': st4['rev']})
    check('TC-62 老客户端（不传 handlerName）仍可提交', code == 200, (code, d))
    st4b = state(); rec4 = find(st4b, 'H-004')['handlingRecords'][-1]
    check('TC-62 回落登录态处理人', rec4.get('byName') == '周围伟', rec4.get('byName'))

    # ---- TC-63 反复二次处置（Q-A=A）----
    st5 = state()
    code, d = req('/api/tickets/H-001/handling', token=h1,
                  data={'result': 'unfixed', 'action': '第三次处置',
                        'handlerName': '周佳辉', 'baseRev': st5['rev']})
    check('TC-63 同一单可反复处置', code == 200, (code, d))
    st5b = state(); t5 = find(st5b, 'H-001')
    check('TC-63 流水累计数 = 3', len(t5['handlingRecords']) == 3,
          len(t5['handlingRecords']))
    check('TC-63 三次处理人各不相同且历史未改',
          [r.get('byName') for r in t5['handlingRecords']] == ['周佳辉', '李四', '周佳辉'],
          [r.get('byName') for r in t5['handlingRecords']])

    # ---- TC-64 当天无排班 → 全部启用工程师兜底 ----
    st6 = state()
    cleared = json.loads(json.dumps(st6)); cleared.pop('rev', None)
    cleared['baseRev'] = st6['rev']; cleared['settings']['schedule'] = {}
    code, d = req('/api/state', token=admin, data=cleared)
    check('TC-64 清空当天排班', code == 200, (code, d))
    st6b = state()
    code, d = req('/api/tickets/H-002/handling', token=h1,
                  data={'result': 'unfixed', 'action': '无排班兜底',
                        'handlerName': '赵六', 'baseRev': st6b['rev']})
    check('TC-64 无排班时可选全部启用工程师', code == 200, (code, d))
    st6c = state(); rec6 = find(st6c, 'H-002')['handlingRecords'][-1]
    check('TC-64 兜底选中 handlerFromDuty = True', rec6.get('handlerFromDuty') is True,
          rec6.get('handlerFromDuty'))

    # ---- TC-65 待跟进必填校验未退化 ----
    st7 = state()
    code, d = req('/api/tickets/H-003/handling', token=h1,
                  data={'result': 'follow', 'action': '缺跟进日',
                        'handlerName': '王五', 'baseRev': st7['rev']})
    check('TC-65 待跟进缺日期仍被拒', code == 400, (code, d))

    # ---- TC-66 12 并发写不退化 ----
    st8 = state()
    payload = {'result': 'unfixed', 'action': '并发', 'handlerName': '李四',
               'baseRev': st8['rev']}
    def parallel(_):
        return req('/api/tickets/H-001/handling', token=h1, data=payload)[0]
    with ThreadPoolExecutor(max_workers=12) as ex:
        codes = list(ex.map(parallel, range(12)))
    ok, conflict = codes.count(200), codes.count(409)
    check('TC-66 12 并发 = 1×200 + 11×409', ok == 1 and conflict == 11,
          (ok, conflict, codes[:14]))

    # ---- TC-67 审计留痕含处理人 ----
    code, logs = req('/api/audit?limit=20', token=admin)
    items = (logs or {}).get('items') or []
    hit = [x for x in items if '处理人：李四' in str(x.get('detail') or '')]
    check('TC-67 审计日志含业务处理人', bool(hit), (code, len(items)))

finally:
    try:
        proc.terminate(); proc.wait(timeout=5)
    except Exception:
        proc.kill()
    log.close()

passed = sum(results)
print('\n结果：%d/%d 通过' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
