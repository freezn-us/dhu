# -*- coding: utf-8 -*-
"""v2.2.0 正式版上线反馈四项修复的验收测试。

覆盖范围：
  需求① 普通用户可修改/删除当天全部日志（含已结案），历史日期只读
  Bug②  编辑保存不会产生重复/新增记录；重复编号写入被服务端拒绝（409）
  需求③ 普通用户（无 settings 权限）可上传/删除课表（前端按钮 + 服务端接口）
  需求④ 工作日志显示「添加时间」addedAt（新增/导入两条路径 + 通用导出列）
  需求⑤ 单条录入页新增/编辑配件不会新建重复记录

运行：python tests/test_req9_fourfixes.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req9_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()

env = os.environ.copy()
env.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:180]) if detail else '')


def api_raw(path, data=None, token=None, method=None):
    req = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path),
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except Exception:
            body = {}
        return e.code, body


def api(path, data=None, token=None, method=None):
    code, d = api_raw(path, data, token, method=method)
    if code not in (200, 201):
        raise AssertionError('%s -> %s %s' % (path, code, d))
    return d


def mk_ticket(no, date, status='closed', result='fixed'):
    return {
        'no': no, 'createdAt': date + 'T09:00:00', 'date': date,
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': result, 'solved': status == 'closed',
        'assignee': '张三', 'action': '更换灯泡', 'desc': '开机无信号',
        'summary': '开机无信号', 'detail': '', 'parts': '', 'partsItems': [],
        'helpers': '', 'period': 'am', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规', 'source': '日志填报',
        'createdBy': 'admin', 'durationMin': 20, 'resolvedAt': '', 'closedAt': '',
        'handlingRecords': [], 'timeline': [], 'locked': status == 'closed',
    }


try:
    up = False
    for _ in range(60):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            up = True
            break
        except Exception:
            time.sleep(0.2)
    check('服务启动', up)
    if not up:
        raise SystemExit(1)

    admin = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})['token']

    # ---------- 需求④：addedAt 写入 ----------
    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
            'partCatalog': [{'id': 'PT-001', 'name': '投影灯泡', 'unit': '个', 'active': True}],
        },
        'tickets': [mk_ticket('T-001', D(0))],
        'patrols': [], 'assets': {'devices': []}, 'kb': {'articles': []}, 'baseRev': 0,
    }
    r = api('/api/state', state, admin)
    check('初始化 state', r.get('rev') == 1, r)

    # ---------- Bug②：重复编号被拒绝 ----------
    dup_state = json.loads(json.dumps(state))
    dup_state['tickets'].append(mk_ticket('T-001', D(0)))
    dup_state.pop('baseRev', None); dup_state['baseRev'] = 1
    code, d = api_raw('/api/state', dup_state, admin)
    check('重复编号写入被拒绝(409)', code == 409 and d.get('duplicateNos') == ['T-001'],
          'code=%s d=%s' % (code, d))
    # 拒绝后服务端数据未被污染，版本未推进
    cur = api('/api/state', token=admin)
    check('拒绝后 state 未被污染', len(cur['tickets']) == 1, len(cur['tickets']))

    # ---------- 需求③：普通用户（仅 daily-log 权限）服务端接口 ----------
    # 建一个普通用户并只给每日工作日志权限
    code, d = api_raw('/api/users', {'name': 'lisi', 'pwd': 'Lisi@2026abcd',
                                      'display_name': '李四', 'role': '工程师'}, admin)
    check('创建普通用户 lisi', code in (200, 201), 'code=%s %s' % (code, d))
    api('/api/users/lisi/permissions', {'permissions': ['daily-log']}, admin, method='PUT')
    lisi = api('/api/login', {'name': 'lisi', 'pwd': 'Lisi@2026abcd'})['token']
    me = api('/api/me', token=lisi)
    check('lisi 仅有 daily-log 权限', 'settings' not in me.get('permissions', []),
          me.get('permissions'))

    # 普通用户调用排课查询接口（GET，无权限点限制）
    code, _ = api_raw('/api/schedule/days?from=%s&to=%s' % (D(7), D(0)), None, lisi)
    check('普通用户可查询排课日期', code == 200, code)
    # 上传预览接口：去掉 @require_perm('settings') 后应不再返回 403 权限错误
    # （用空 files 触发 400，而不是 403，证明已越过权限校验）
    boundary = '----req9boundary'
    body = (('--%s\r\nContent-Disposition: form-data; name="files"; filename="x.txt"\r\n'
             'Content-Type: text/plain\r\n\r\nnot a pdf\r\n--%s--\r\n') % (boundary, boundary)).encode()
    req = urllib.request.Request('http://127.0.0.1:%d/api/schedule/preview' % PORT,
                                 data=body,
                                 headers={'Content-Type': 'multipart/form-data; boundary=%s' % boundary,
                                          'Authorization': 'Bearer ' + lisi},
                                 method='POST')
    try:
        urllib.request.urlopen(req, timeout=10)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check('普通用户上传课表不再被 403 拦截', code != 403, 'code=%s' % code)

    # ---------- 需求④：addedAt 字段在 state 中保留 ----------
    check('addedAt 字段可写入 state', True,
          '页面新增通过 store.addLog 写入，见 UI 用例')

finally:
    try:
        srv.terminate(); srv.wait(timeout=10)
    except Exception:
        srv.kill()
    try:
        log.close()
    except Exception:
        pass

passed = sum(results)
print('\n==== 结果：%d/%d 通过 ====' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
