# -*- coding: utf-8 -*-
"""每日挂账确认 / 处置流水 / 并发写事务化 集成测试（临时库 + 临时端口）。

运行：python tests/test_daily_ack.py
不触碰正式数据与授权文件；临时目录自带有效试用授权。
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


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_acktest_')
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)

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
                               method=method)
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except Exception:
            return e.code, None


def ticket(no, days, status, result, action='上次处理记录'):
    return {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': result, 'solved': status == 'closed',
        'assignee': '张三', 'action': action, 'desc': '开机无信号',
        'summary': '开机无信号', 'detail': '', 'parts': '', 'helpers': '',
        'period': 'morning', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规',
        'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
        'resolvedAt': D(days) + 'T09:20:00',
        'closedAt': D(days) + 'T09:20:00' if status == 'closed' else '',
        'unfixedSince': D(days) if status != 'closed' else '',
        'timeline': [{'at': D(days) + 'T09:00:00', 'text': '日志填报', 'by': '张三', 'type': 'create'}],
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
    deadline = time.time() + 20
    up = False
    while time.time() < deadline:
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            up = True
            break
        except Exception:
            time.sleep(0.2)
    check('服务启动', up)
    if not up:
        raise SystemExit(1)

    code, d = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
    check('管理员登录', code == 200 and bool(d.get('token')), code)
    admin = d['token']

    seed = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True},
                          {'name': '李四', 'active': True},
                          {'name': '王五', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [], 'rooms': [],
        },
        'tickets': [
            ticket('A-001', 3, 'unfixed', 'unfixed'),
            ticket('A-002', 5, 'waiting', 'unfixed'),   # 旧数据兼容
            ticket('A-003', 1, 'closed', 'fixed'),       # 已修复不进清单
            ticket('A-004', 0, 'unfixed', 'unfixed'),    # 当天新建不进遗留
        ],
        'patrols': [], 'assets': [], 'kb': [],
        'baseRev': 0,
    }
    code, d = req('/api/state', token=admin, data=seed)
    check('初始化 state', code == 200 and d.get('rev') == 1, d)

    code, l = req('/api/daily-acks', token=admin, method='GET')
    items = (l or {}).get('items') or []
    check('遗留清单恰好 2 条', code == 200 and len(items) == 2, l)
    check('挂账天数正确（5 / 3）', sorted(i['days'] for i in items) == [3, 5],
          [i['days'] for i in items])
    check('已修复与当天新建均不在清单',
          all(i['no'] not in ('A-003', 'A-004') for i in items), [i['no'] for i in items])
    check('当班来源为排班', (l or {}).get('dutySource') == 'schedule', l.get('dutySource'))
    check('未确认计数 = 2', (l or {}).get('pending') == 2, l.get('pending'))

    for name, display, perms in [('duty1', '张三', ['daily-log']),
                                 ('outsider', '王五', ['daily-log'])]:
        code, d = req('/api/users', token=admin, method='POST',
                      data={'name': name, 'pwd': 'Test@12345678',
                            'display_name': display, 'role': '工程师'})
        check('创建用户 ' + name, code == 200 and d.get('ok') is True, d)
        code, d = req('/api/users/%s/permissions' % name, token=admin, method='PUT',
                      data={'permissions': perms})
        check('设置权限 ' + name, code == 200, d)

    code, d = req('/api/login', data={'name': 'duty1', 'pwd': 'Test@12345678'})
    duty1 = d.get('token', '')
    code, d = req('/api/login', data={'name': 'outsider', 'pwd': 'Test@12345678'})
    outsider = d.get('token', '')

    code, d = req('/api/daily-acks/ack', token=duty1, method='POST', data={'items': ['A-001']})
    check('未绑定工程师 → 403', code == 403, d)

    code, d = req('/api/users/duty1/engineer', token=admin, method='PUT',
                  data={'engineerName': '张三'})
    check('绑定工程师（张三）', code == 200, d)
    code, d = req('/api/users/outsider/engineer', token=admin, method='PUT',
                  data={'engineerName': '王五'})
    check('绑定工程师（王五）', code == 200, d)
    code, d = req('/api/users/outsider/engineer', token=admin, method='PUT',
                  data={'engineerName': '不存在的人'})
    check('绑定名单外姓名 → 400', code == 400, d)

    code, d = req('/api/daily-acks/ack', token=outsider, method='POST', data={'items': ['A-001']})
    check('非当班人员 → 403', code == 403, d)

    code, d = req('/api/daily-acks/ack', token=duty1, method='POST', data={'items': ['A-001']})
    check('当班人员确认 1 条', code == 200 and d.get('inserted') == 1, d)
    code, d = req('/api/daily-acks/ack', token=duty1, method='POST', data={'items': ['A-001']})
    check('重复确认幂等', code == 200 and d.get('inserted') == 0 and d.get('skipped') == 1, d)
    code, l = req('/api/daily-acks', token=admin, method='GET')
    check('确认后计数 1 / 1', (l or {}).get('pending') == 1 and (l or {}).get('confirmed') == 1, l)

    code, d = req('/api/daily-acks/ack', token=duty1, method='POST',
                  data={'items': ['A-001', 'A-002']})
    check('批量确认逐条落库', code == 200 and d.get('inserted') == 1 and d.get('skipped') == 1, d)
    code, d = req('/api/daily-acks/ack', token=admin, method='POST',
                  data={'items': ['NOT-EXIST']})
    check('清单外编号 → 400', code == 400, d)
    code, d = req('/api/daily-acks/ack', token=admin, method='POST',
                  data={'date': D(1), 'items': ['A-001']})
    check('普通用户不可补签昨日 → 400', code == 400, d)
    code, d = req('/api/daily-acks/late', token=admin, method='POST',
                  data={'date': D(1), 'no': 'A-001', 'reason': '值班交接遗漏'})
    check('管理员补录昨日 → 200', code == 200 and d.get('late') is True, d)

    code, d = req('/api/daily-acks/late', token=duty1, method='POST',
                  data={'no': 'A-001', 'reason': '测试'})
    check('普通用户不可补录 → 403', code == 403, d)
    code, d = req('/api/daily-acks/late', token=admin, method='POST',
                  data={'no': 'A-001', 'reason': ''})
    check('补录缺原因 → 400', code == 400, d)

    code, st = req('/api/state', token=admin, method='GET')
    before = next(t for t in st['tickets'] if t['no'] == 'A-001')
    since_before = before.get('unfixedSince')
    code, d = req('/api/tickets/A-001/handling', token=duty1, method='POST',
                  data={'result': 'unfixed', 'action': '仍未修好，需厂商',
                        'assignee': '张三', 'baseRev': st.get('rev')})
    check('再次处置为未解决', code == 200 and d.get('handlingSeq') == 1, d)
    code, st = req('/api/state', token=admin, method='GET')
    after = next(t for t in st['tickets'] if t['no'] == 'A-001')
    check('处置流水只追加 1 条', len(after.get('handlingRecords') or []) == 1,
          len(after.get('handlingRecords') or []))
    check('挂账起始日未重置', after.get('unfixedSince') == since_before, after.get('unfixedSince'))
    check('上一轮处理记录保留（不覆盖）',
          (after['handlingRecords'][0].get('action') == '仍未修好，需厂商'), '')
    check('状态保持 unfixed 且未锁定',
          after.get('status') == 'unfixed' and not after.get('locked'), after.get('status'))

    code, d = req('/api/tickets/A-001/handling', token=duty1, method='POST',
                  data={'result': 'follow'})
    check('待跟进缺预计跟进日 → 400', code == 400, d)
    code, d = req('/api/tickets/A-001/handling', token=duty1, method='POST',
                  data={'result': 'follow', 'followUpDate': D(-3),
                        'followUpPlan': '等配件', 'action': '已报配件'})
    check('待跟进带计划 → 200', code == 200 and d.get('status') == 'follow', d)

    code, d = req('/api/tickets/A-001/handling', token=duty1, method='POST',
                  data={'result': 'fixed', 'action': '更换主板后恢复'})
    check('填报已修复', code == 200 and d.get('status') == 'closed', d)
    code, d = req('/api/tickets/A-001/handling', token=duty1, method='POST',
                  data={'result': 'unfixed', 'action': '想改回去'})
    check('已修复后锁定 → 403', code == 403, d)
    code, l = req('/api/daily-acks', token=admin, method='GET')
    check('已修复退出遗留清单', all(i['no'] != 'A-001' for i in (l or {}).get('items', [])),
          [i['no'] for i in (l or {}).get('items', [])])
    code, st = req('/api/state', token=admin, method='GET')
    fin = next(t for t in st['tickets'] if t['no'] == 'A-001')
    check('结案后历史流水完整（3 条）', len(fin.get('handlingRecords') or []) == 3,
          len(fin.get('handlingRecords') or []))

    code, d = req('/api/daily-acks/stats', token=admin, method='GET')
    check('值守统计接口', code == 200 and 'byDate' in (d or {}), d if code != 200 else 'ok')
    code, d = req('/api/daily-acks/bindings', token=admin, method='GET')
    check('绑定情况接口', code == 200 and len((d or {}).get('users') or []) >= 3,
          d if code != 200 else 'ok')

    # 并发写：12 个客户端携带同一 baseRev 提交，必须只有 1 个成功
    code, st = req('/api/state', token=admin, method='GET')
    base = st.get('rev')
    payload = json.loads(json.dumps(st))
    payload.pop('rev', None)
    payload['baseRev'] = base
    payload['tickets'][0]['room'] = '2999'

    def parallel_state(_):
        return req('/api/state', token=admin, method='POST', data=payload)[0]

    with ThreadPoolExecutor(max_workers=12) as ex:
        codes = list(ex.map(parallel_state, range(12)))
    ok = codes.count(200)
    conflict = codes.count(409)
    check('12 并发写 = 1×200 + 11×409', ok == 1 and conflict == 11,
          '200=%d 409=%d other=%s' % (ok, conflict, [c for c in codes if c not in (200, 409)]))
    code, st2 = req('/api/state', token=admin, method='GET')
    check('并发写后 rev 只 +1', st2.get('rev') == base + 1, (base, st2.get('rev')))

    # 并发确认：先植入一条全新的未确认记录，12 个客户端同时确认，唯一索引保证只有 1 条
    code, st = req('/api/state', token=admin, method='GET')
    cur_rev = st.get('rev')
    payload2 = json.loads(json.dumps(st))
    payload2.pop('rev', None)
    payload2['baseRev'] = cur_rev
    payload2['tickets'].append(ticket('A-005', 2, 'unfixed', 'unfixed'))
    code, d = req('/api/state', token=admin, method='POST', data=payload2)
    check('植入并发确认目标记录', code == 200, d)

    def parallel_ack(_):
        return req('/api/daily-acks/ack', token=duty1, method='POST', data={'items': ['A-005']})

    with ThreadPoolExecutor(max_workers=12) as ex:
        acks = list(ex.map(parallel_ack, range(12)))
    total_inserted = sum((r[1] or {}).get('inserted', 0) for r in acks)
    check('12 并发确认只落库 1 条', total_inserted == 1,
          'inserted=%d codes=%s' % (total_inserted, [r[0] for r in acks]))

finally:
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    log.close()

passed = sum(results)
print('\n结果：%d/%d 通过' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
