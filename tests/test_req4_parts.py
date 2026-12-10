# -*- coding: utf-8 -*-
"""四需求④ · 配件字典 / 明细 / mart 同步 / 报表统计测试（TC-43~TC-46、TC-48~TC-52）。

隔离临时库 + 临时端口。验证服务端校验规则、字典命中与未登记标记、
part_usage_mart 与 state 同事务、处置接口追加配件、CSV 导出、F-01 状态枚举、
12 并发写不退化。

运行：python tests/test_req4_parts.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req4parts_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()
results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:200]) if detail else '')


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


def raw(path, token):
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                               headers={'Authorization': 'Bearer ' + token})
    resp = urllib.request.urlopen(r, timeout=20)
    return resp.getcode(), resp.read()


def ticket(no, days, status='closed', parts_items=None, parts_text=''):
    t = {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': 'fixed' if status == 'closed' else status,
        'solved': status == 'closed', 'assignee': '张三', 'action': '已处理',
        'desc': '开机无信号', 'summary': '开机无信号', 'detail': '',
        'parts': parts_text, 'helpers': '', 'period': 'morning', 'stage': '上课',
        'logType': 'repair', 'caller': '现场记录', 'phone': '', 'urgency': '常规',
        'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
        'resolvedAt': D(days) + 'T09:20:00', 'closedAt': '', 'timeline': [],
        'handlingRecords': [], 'handlingSeq': 0,
    }
    if parts_items is not None:
        t['partsItems'] = parts_items
    return t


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

    catalog = [
        {'id': 'p1', 'name': '投影灯泡', 'unit': '个', 'active': True},
        {'id': 'p2', 'name': 'HDMI线', 'unit': '根', 'active': True},
        {'id': 'p3', 'name': '停用配件', 'unit': '块', 'active': False},
    ]
    seed = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {'engineers': [{'name': '张三', 'active': True}],
                     'schedule': {}, 'faultTypes': [], 'rooms': [],
                     'partCatalog': catalog},
        'tickets': [
            ticket('P-001', 3, 'unfixed', [
                {'name': '投影灯泡', 'qty': 2, 'unit': ''},
                {'name': 'HDMI线', 'qty': '1', 'unit': '根'},
            ]),
            ticket('P-002', 2, 'follow', [
                {'name': '临时采购件', 'qty': 3, 'unit': '块'},
            ]),
            ticket('P-003', 1, 'closed', None, '历史自由文本：灯泡 1 个'),
        ],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    code, d = req('/api/state', token=admin, data=seed)
    check('初始化 state（含配件明细）', code == 200 and d.get('rev') == 1, (code, d))

    st = req('/api/state', token=admin)[1]
    t1 = next(t for t in st['tickets'] if t['no'] == 'P-001')
    t2 = next(t for t in st['tickets'] if t['no'] == 'P-002')
    t3 = next(t for t in st['tickets'] if t['no'] == 'P-003')

    # ---- TC-43 字典命中 / 文本镜像 / mart 同步 ----
    check('TC-43 partsItems 2 条且字典回填 catalogId + 默认单位',
          len(t1['partsItems']) == 2 and
          t1['partsItems'][0]['catalogId'] == 'p1' and
          t1['partsItems'][0]['unit'] == '个' and
          t1['partsItems'][1]['catalogId'] == 'p2', t1['partsItems'])
    check('TC-43 qty 字符串数字规范化为正整数',
          t1['partsItems'][1]['qty'] == 1 and isinstance(t1['partsItems'][1]['qty'], int),
          t1['partsItems'][1])
    check('TC-43 parts 生成文本镜像',
          '投影灯泡 ×2个' in t1['parts'] and 'HDMI线 ×1根' in t1['parts'], t1['parts'])
    code, rep = req('/api/report/parts', token=admin)
    check('TC-43 part_usage_mart 明细行数 = 3',
          code == 200 and len(rep.get('detail') or []) == 3, (code, len(rep.get('detail') or [])))
    check('TC-43 汇总 totalQty / totalTickets 可对账',
          rep.get('totalQty') == 6 and rep.get('totalTickets') == 2,
          (rep.get('totalQty'), rep.get('totalTickets')))

    # ---- TC-45 / TC-46 字典外名称与停用项 ----
    check('TC-45 字典外名称标记 custom=1 且不拦截',
          t2['partsItems'][0]['custom'] == 1, t2['partsItems'])
    check('TC-45 报表单列「未登记配件」',
          any(x['name'] == '临时采购件' and x['qty'] == 3
              for x in rep.get('unregistered', [])), rep.get('unregistered'))
    check('TC-46 停用字典项同样按未登记处理',
          all(p['catalogId'] != 'p3' for p in (t1['partsItems'] + t2['partsItems'])), '')
    check('TC-46 停用项仍在字典中（前端可显示但不参与命中）',
          any(p['id'] == 'p3' for p in st['settings']['partCatalog']), '')

    # ---- TC-52 历史自由文本不自动解析 ----
    check('TC-52 历史 parts 文本原值保留',
          t3['parts'] == '历史自由文本：灯泡 1 个', t3['parts'])
    check('TC-52 历史文本不产生配件明细行',
          not any(x['ticketNo'] == 'P-003' for x in rep.get('detail', [])), '')

    # ---- TC-44 非法数量 → 400 且数据零变化 ----
    rev_before = st['rev']
    for bad in (0, -1, 1.5, 'abc', '2.0', True):
        bad_state = json.loads(json.dumps(st))
        bad_state.pop('rev', None)
        bad_state['baseRev'] = st['rev']   # 已有数据必须带版本号
        next(t for t in bad_state['tickets'] if t['no'] == 'P-001')['partsItems'][0]['qty'] = bad
        code, d = req('/api/state', token=admin, data=bad_state)
        check('TC-44 qty=%r → 400' % bad, code == 400, (code, d))
    check('TC-44 非法写入零变化（rev 未增）',
          req('/api/state', token=admin)[1]['rev'] == rev_before, rev_before)

    # 明细超 20 条 → 400
    bad_state = json.loads(json.dumps(st)); bad_state.pop('rev', None)
    bad_state['baseRev'] = st['rev']   # 已有数据必须带版本号
    next(t for t in bad_state['tickets'] if t['no'] == 'P-001')['partsItems'] = [
        {'name': '配件%d' % i, 'qty': 1} for i in range(21)]
    code, d = req('/api/state', token=admin, data=bad_state)
    check('TC-44 明细超 20 条 → 400', code == 400, (code, d))

    # ---- TC-49 报表按日期 / 阶段筛选 ----
    code, rep_day = req('/api/report/parts?from=%s&to=%s' % (D(3), D(3)), token=admin)
    check('TC-49 日期筛选只返回 P-001',
          code == 200 and all(x['ticketNo'] == 'P-001' for x in rep_day.get('detail', [])),
          [x['ticketNo'] for x in rep_day.get('detail', [])])
    code, rep_stage = req('/api/report/parts?stage=%s' % urllib.request.quote('不存在阶段'), token=admin)
    check('TC-49 阶段筛选无匹配时返回空明细',
          code == 200 and (rep_stage.get('detail') or []) == [], rep_stage.get('detail'))
    check('TC-49 byPart / byDate / byRoom 均可对账',
          sum(x['qty'] for x in rep['byPart']) == rep['totalQty'] and
          sum(x['qty'] for x in rep['byDate']) == rep['totalQty'] and
          sum(x['qty'] for x in rep['byRoom']) == rep['totalQty'],
          (rep['byPart'], rep['byDate'], rep['byRoom']))

    # ---- TC-50 CSV 明细 ----
    code, blob = raw('/api/report/parts.csv', admin)
    text = blob.decode('gb18030')
    check('TC-50 parts.csv 返回 GB18030 且含表头与明细',
          code == 200 and '配件名称' in text and '投影灯泡' in text and '临时采购件' in text,
          text[:100].replace('\r\n', ' | '))
    check('TC-50 CSV 行数 = 表头 + 3 明细', len(text.strip().split('\r\n')) == 4,
          len(text.strip().split('\r\n')))

    # ---- TC-51 F-01 状态分布补齐 ----
    code, summary = req('/api/report/summary?from=%s&to=%s' % (D(10), D(0)), token=admin)
    bs = summary.get('byStatus') or {}
    check('TC-51 byStatus 含 unfixed / follow',
          'unfixed' in bs and 'follow' in bs and bs['unfixed'] == 1 and bs['follow'] == 1, bs)
    check('TC-51 各状态合计 = total', sum(bs.values()) == summary.get('total'),
          (sum(bs.values()), summary.get('total')))

    # ---- TC-48 处置接口追加配件，上一轮留在流水 ----
    st = req('/api/state', token=admin)[1]
    code, d = req('/api/tickets/P-001/handling', token=admin,
                  data={'result': 'unfixed', 'action': '追加配件后再处置',
                        'partsItems': [{'name': '投影灯泡', 'qty': 1, 'unit': ''}],
                        'baseRev': st['rev']})
    check('TC-48 处置接口携带配件 200', code == 200, (code, d))
    st2 = req('/api/state', token=admin)[1]
    t1b = next(t for t in st2['tickets'] if t['no'] == 'P-001')
    rec = (t1b.get('handlingRecords') or [])[-1]
    check('TC-48 流水保存本次配件快照',
          len(rec.get('partsItems') or []) == 1 and rec['partsItems'][0]['name'] == '投影灯泡',
          rec.get('partsItems'))
    check('TC-48 主档 partsItems 更新为本次明细',
          len(t1b['partsItems']) == 1, t1b['partsItems'])
    code, rep2 = req('/api/report/parts', token=admin)
    check('TC-48 明细表随处置同步更新',
          len([x for x in rep2['detail'] if x['ticketNo'] == 'P-001']) == 1,
          [x['ticketNo'] for x in rep2['detail']])

    # 处置接口非法数量 → 400 且零变化
    rev2 = st2['rev']
    code, d = req('/api/tickets/P-001/handling', token=admin,
                  data={'result': 'unfixed', 'action': '非法数量',
                        'partsItems': [{'name': '投影灯泡', 'qty': 0}], 'baseRev': rev2})
    check('TC-44 处置接口 qty=0 → 400', code == 400, (code, d))
    check('TC-44 处置接口非法写入零变化',
          req('/api/state', token=admin)[1]['rev'] == rev2, rev2)

    # ---- TC-53 并发写不退化 ----
    st3 = req('/api/state', token=admin)[1]
    base = json.loads(json.dumps(st3)); base.pop('rev', None)
    base['baseRev'] = st3['rev']

    def put(_):
        return req('/api/state', token=admin, data=base)[0]

    with ThreadPoolExecutor(max_workers=12) as ex:
        codes = list(ex.map(put, range(12)))
    check('TC-53 12 并发写 = 1×200 + 11×409',
          codes.count(200) == 1 and codes.count(409) == 11, codes)
finally:
    try:
        proc.terminate(); proc.wait(timeout=5)
    except Exception:
        proc.kill()
    log.close()

passed = sum(results)
print('\n结果：%d/%d 通过' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
