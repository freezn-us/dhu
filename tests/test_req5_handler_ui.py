# -*- coding: utf-8 -*-
"""B15 · 二次处理人下拉 浏览器验收（TC-68~TC-75）。

隔离临时库 + 临时端口 + Playwright。验证：
  再次填写结果表单：原责任人灰化只读、无改派输入框、本次处理人下拉（当天排班），
  提交后流水处理人为所选人、byUser 为真实登录账号、历史流水不变、主档 assignee 不变。

运行：python tests/test_req5_handler_ui.py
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
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req5ui_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()
DAY = TODAY.isoformat()

env = os.environ.copy()
env.update({'DHU_OPS_PORT': str(PORT), 'DHU_OPS_DB': DB,
            'DHU_OPS_INITIAL_ADMIN_PWD': 'admin123', 'DHU_OPS_HOST': '127.0.0.1'})
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:200]) if detail else '')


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
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def api(path, data=None, token=None, method=None):
    code, d = api_raw(path, data, token, method)
    if code != 200:
        raise AssertionError('%s -> %s %s' % (path, code, d))
    return d


def ticket(no, status, assignee, last_by, hist):
    return {
        'no': no, 'createdAt': D(3) + 'T09:00:00', 'date': D(3),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': status, 'solved': False,
        'assignee': assignee, 'lastHandledBy': last_by,
        'action': '首轮处理', 'desc': '开机无信号', 'summary': '开机无信号',
        'detail': '', 'parts': '', 'helpers': '', 'period': 'am', 'stage': '',
        'logType': 'repair', 'caller': '现场记录', 'phone': '', 'urgency': '常规',
        'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
        'closedAt': '', 'unfixedSince': D(3), 'handlingRecords': hist,
        'handlingSeq': len(hist), 'timeline': [],
    }


HIST = {'seq': 1, 'at': D(2) + 'T10:00:00', 'date': D(2),
        'byUser': 'seed', 'byName': '张三', 'result': 'unfixed',
        'action': '首轮未解决', 'type': 'handling', 'migrated': False}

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

    token = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})['token']
    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True},
                          {'name': '李四', 'active': True},
                          {'name': '王五', 'active': True}],
            'schedule': {DAY: ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
        },
        'tickets': [ticket('U-001', 'unfixed', '张三', '张三', [dict(HIST)]),
                    ticket('U-002', 'follow', '王五', '王五', [])],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state', r.get('rev') == 1, r)

    errors = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel='chrome', headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)
        ctx = b.new_context(accept_downloads=True)
        ctx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);"
            "localStorage.setItem('dhu_ops_user','admin')}catch(e){}" % json.dumps(token))
        pg = ctx.new_page()
        pg.on('pageerror', lambda e: errors.append(str(e)))
        pg.on('console', lambda m: errors.append('console: ' + m.text) if m.type == 'error' else None)
        pg.on('dialog', lambda d: d.accept())

        def go(route):
            pg.evaluate('App.go(%s)' % json.dumps(route))
            pg.wait_for_timeout(650)

        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)

        # ---------- 未解决单：表单结构 ----------
        pg.evaluate("Views.dailyLog.rehandle('U-001')")
        pg.wait_for_timeout(400)
        check('TC-68 再次填写抽屉已打开', pg.locator('#rh-result').count() == 1, '')
        owner = pg.locator('#rh-owner')
        check('TC-69 原责任人只读并显示', owner.count() == 1 and
              owner.get_attribute('readonly') is not None and owner.input_value() == '张三',
              owner.input_value() if owner.count() else '')
        style = (owner.get_attribute('style') or '') if owner.count() else ''
        check('TC-69 原责任人已灰化', 'opacity' in style and '#f2f3f5' in style, style)
        check('TC-70 后续责任人/改派输入框已去掉', pg.locator('#rh-next').count() == 0, '')
        handler = pg.locator('#rh-handler')
        check('TC-71 本次处理人是下拉框',
              handler.count() == 1 and handler.evaluate('function(e){return e.tagName}') == 'SELECT',
              handler.evaluate('function(e){return e.tagName}') if handler.count() else '')
        opts = handler.locator('option').all_inner_texts() if handler.count() else []
        check('TC-71 候选只含当天排班（张三/李四）',
              opts == ['张三', '李四'] or set(opts) == {'张三', '李四'}, opts)
        check('TC-71 默认选中当前处理人张三', handler.input_value() == '张三',
              handler.input_value() if handler.count() else '')

        # ---------- 选李四提交 ----------
        handler.select_option('李四')
        pg.locator('#rh-action').fill('浏览器端李四接手二次处理')
        pg.evaluate("Views.dailyLog.submitRehandle('U-001')")
        pg.wait_for_timeout(1100)
        st = api('/api/state', token=token)
        t1 = next(t for t in st['tickets'] if t['no'] == 'U-001')
        rec1 = t1['handlingRecords'][-1]
        check('TC-72 流水处理人 = 所选李四',
              rec1.get('byName') == '李四' and rec1.get('handlerName') == '李四',
              (rec1.get('byName'), rec1.get('handlerName')))
        check('TC-72 byUser = 真实登录账号 admin', rec1.get('byUser') == 'admin', rec1.get('byUser'))
        check('TC-72 handlerFromDuty = True', rec1.get('handlerFromDuty') is True,
              rec1.get('handlerFromDuty'))
        check('TC-73 历史流水未改', t1['handlingRecords'][0].get('byName') == '张三' and
              t1['handlingRecords'][0].get('action') == '首轮未解决', t1['handlingRecords'][0])
        check('TC-73 主档 assignee 仍为张三', t1.get('assignee') == '张三', t1.get('assignee'))
        check('TC-73 lastHandledBy 覆盖为李四', t1.get('lastHandledBy') == '李四', t1.get('lastHandledBy'))

        # ---------- 待跟进单：非当日排班保留项 ----------
        pg.evaluate("Views.dailyLog.rehandle('U-002')")
        pg.wait_for_timeout(400)
        opts2 = pg.locator('#rh-handler option').all_inner_texts()
        check('TC-74 非当日排班当前处理人保留在候选',
              any('王五' in o and '非当日排班' in o for o in opts2), opts2)
        check('TC-74 保留项默认选中', pg.locator('#rh-handler').input_value() == '王五',
              pg.locator('#rh-handler').input_value())
        pg.locator('#rh-action').fill('王五继续跟进')
        pg.evaluate("Views.dailyLog.submitRehandle('U-002')")
        pg.wait_for_timeout(900)
        code, d = api_raw('/api/daily-acks?date=' + DAY, token=token)
        check('TC-74 非当日排班提交成功', code == 200, (code, d))

        js_errors = [e for e in errors if not e.startswith('console: Failed to load resource')]
        check('无 JS 运行时错误', not js_errors, js_errors[:4])
        b.close()
finally:
    try:
        srv.terminate(); srv.wait(timeout=5)
    except Exception:
        srv.kill()
    log.close()

passed = sum(results)
print('\n结果：%d/%d 通过' % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
