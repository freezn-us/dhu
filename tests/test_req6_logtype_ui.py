# -*- coding: utf-8 -*-
"""B16 · 日志类型配置化 浏览器验收（TC-76~TC-88）。

隔离临时库 + 临时端口 + Playwright。验证：
  基础配置「日志类型」tab 可改名/改色/排序/启停；日志查询类型下拉、日志填报类型卡片、
  列表类型标签、CSV 导出全部跟随；历史日志按 key 显示当前名称；
  教学阶段（lessonStages）与报表阶段筛选不受影响；旧数据缺 logTypes 自动补齐。

运行：python tests/test_req6_logtype_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req6ui_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()

env = os.environ.copy()
env.update({'DHU_OPS_PORT': str(PORT), 'DHU_OPS_DB': DB,
            'DHU_OPS_INITIAL_ADMIN_PWD': 'admin123', 'DHU_OPS_HOST': '127.0.0.1'})
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:220]) if detail else '')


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


def ticket(no, logtype, label):
    return {
        'no': no, 'createdAt': D(2) + 'T09:00:00', 'date': D(2),
        'room': '2113', 'building': '一教', 'fault': '投影仪问题',
        'status': 'closed', 'result': 'fixed', 'solved': True,
        'assignee': '张三', 'summary': label, 'desc': label, 'detail': '',
        'action': '已处理', 'parts': '', 'helpers': '', 'period': 'am',
        'stage': '秋季学期', 'logType': logtype, 'caller': '现场记录',
        'phone': '', 'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin',
        'durationMin': 20, 'timeline': [],
    }


LOG_TYPES_INIT = [
    {'key': 'repair',  'label': '故障报修', 'color': '#1677ff', 'desc': '报修处理', 'enabled': True},
    {'key': 'patrol',  'label': '日常巡检', 'color': '#52c41a', 'desc': '巡视打卡', 'enabled': True},
    {'key': 'routine', 'label': '主动维护', 'color': '#fa8c16', 'desc': '主动检查', 'enabled': True},
    {'key': 'other',   'label': '其他事项', 'color': '#722ed1', 'desc': '其他', 'enabled': True},
]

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
        'v': 2, 'createdAt': D(2) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}],
            'faultTypes': [{'name': '投影仪问题', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
            'lessonStages': ['秋季学期'], 'defaultStage': '秋季学期',
            'logTypes': LOG_TYPES_INIT, 'defaultLogType': 'repair',
        },
        'tickets': [ticket('L-001', 'repair', '投影无信号'),
                    ticket('L-002', 'patrol', '上午巡检')],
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
            pg.wait_for_timeout(600)

        pg.goto('http://127.0.0.1:%d/index.html#/settings' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)

        # ---------- 基础配置 tab ----------
        check('TC-76 tab 已改名为日志类型',
              pg.evaluate("Array.from(document.querySelectorAll('.tabs button')).some(function(b){return b.textContent.indexOf('日志类型')>=0})"),
              pg.evaluate("Array.from(document.querySelectorAll('.tabs button')).map(function(b){return b.textContent})"))
        check('TC-76 旧「日志阶段」tab 已移除',
              pg.evaluate("!Array.from(document.querySelectorAll('.tabs button')).some(function(b){return b.textContent.indexOf('日志阶段')>=0})"))
        pg.evaluate("Views.settings.switchTab('logtypes')")
        pg.wait_for_timeout(400)
        check('TC-77 日志类型字典 4 类', pg.evaluate('Store.logTypes().length') == 4,
              pg.evaluate('Store.logTypes()'))
        check('TC-77 教学阶段区块保留', pg.evaluate(
            "document.getElementById('tab-logtypes').textContent.indexOf('教学阶段')>=0"))
        check('TC-77 阶段数据未受影响', pg.evaluate(
            "Store.getState().settings.lessonStages.join(',')") == '秋季学期',
            pg.evaluate("Store.getState().settings.lessonStages"))

        # ---------- 改名（走 UI input + change） ----------
        row0 = pg.locator('#tab-logtypes .lt-row').nth(0)
        name_input = row0.locator('input.inp')
        name_input.fill('报修受理')
        name_input.press('Tab')
        pg.wait_for_timeout(700)
        check('TC-78 改名后映射更新', pg.evaluate("Store.LOG_TYPES.repair.label") == '报修受理',
              pg.evaluate("Store.LOG_TYPES.repair.label"))
        check('TC-78 key 未被修改', pg.evaluate(
            "Store.logTypes().map(function(x){return x.key}).join(',')") == 'repair,patrol,routine,other',
            pg.evaluate("Store.logTypes().map(function(x){return x.key})"))

        # ---------- 排序 ----------
        pg.evaluate('Views.settings.moveLogType(0,1)')
        pg.wait_for_timeout(600)
        check('TC-79 排序生效', pg.evaluate(
            "Store.logTypes().map(function(x){return x.key}).join(',')") == 'patrol,repair,routine,other',
            pg.evaluate("Store.logTypes().map(function(x){return x.key})"))

        # ---------- 日志查询下拉 ----------
        go('tickets')
        opts = pg.locator('#q-type option').all_inner_texts()
        check('TC-80 查询下拉按配置顺序显示名称',
              opts == ['全部类型', '日常巡检', '报修受理', '主动维护', '其他事项'], opts)
        hist_row = pg.locator('.data-table tbody tr').filter(has_text='L-001').first
        hist = hist_row.inner_text() if hist_row.count() else ''
        check('TC-80 历史日志按 key 显示当前名称', '报修受理' in hist, hist[:180])

        # ---------- 停用 ----------
        pg.evaluate("Views.settings.toggleLogType('routine')")
        pg.wait_for_timeout(600)
        check('TC-81 停用后启用数为 3', pg.evaluate(
            "Store.logTypes().filter(function(x){return x.enabled}).length") == 3,
            pg.evaluate("Store.logTypes()"))
        go('tickets')
        opts2 = pg.locator('#q-type option').all_inner_texts()
        check('TC-82 停用类型从查询下拉消失', '主动维护' not in opts2, opts2)
        go('log-entry')
        cards = pg.locator('.type-card').count()
        card_names = pg.locator('.type-card b').all_inner_texts()
        check('TC-83 填报页卡片同步过滤', cards == 3 and '主动维护' not in card_names, card_names)
        check('TC-83 卡片使用配置名称', '报修受理' in card_names, card_names)

        # ---------- 至少保留一类启用 ----------
        pg.evaluate("Views.settings.toggleLogType('other')")
        pg.wait_for_timeout(300)
        for key in ['patrol', 'repair']:
            pg.evaluate("Views.settings.toggleLogType(%s)" % json.dumps(key))
            pg.wait_for_timeout(300)
        check('TC-84 至少保留 1 类启用', pg.evaluate(
            "Store.logTypes().filter(function(x){return x.enabled}).length") >= 1,
            pg.evaluate("Store.logTypes()"))

        # ---------- 默认类型 ----------
        pg.evaluate("Views.settings.setDefaultLogType('repair')")
        pg.wait_for_timeout(500)
        check('TC-85 默认类型已保存', pg.evaluate(
            "Store.getState().settings.defaultLogType") == 'repair',
            pg.evaluate("Store.getState().settings.defaultLogType"))
        go('log-entry')
        check('TC-85 填报页默认选中配置类型', pg.evaluate(
            "document.querySelector('.type-card.on') && document.querySelector('.type-card.on').textContent") is not None)

        # ---------- 导出 CSV ----------
        go('tickets')
        with pg.expect_download() as dl_info:
            pg.evaluate('Views.tickets.exportCSV()')
        dl = dl_info.value
        with open(dl.path(), 'rb') as fh:
            raw = fh.read()
        csv_text = ''
        for enc in ('utf-8-sig', 'gbk', 'gb18030'):
            try:
                csv_text = raw.decode(enc)
                if '日志编号' in csv_text:
                    break
            except Exception:
                continue
        check('TC-86 CSV 类型列使用配置名称', '报修受理' in csv_text, csv_text[:220])

        # ---------- 旧数据兜底 ----------
        pg.evaluate('Store.flushSave()')
        pg.wait_for_timeout(500)
        code, d = api_raw('/api/state', token=token)
        old = json.loads(json.dumps(d))
        old['settings'].pop('logTypes', None)
        old['settings'].pop('defaultLogType', None)
        old['baseRev'] = d.get('rev')
        api('/api/state', old, token)
        pg.reload(wait_until='load')
        pg.wait_for_timeout(1100)
        check('TC-87 旧数据自动补齐 4 类', pg.evaluate('Store.logTypes().length') == 4,
              pg.evaluate("Store.logTypes().map(function(x){return x.key})"))
        check('TC-87 兜底默认类型可用', pg.evaluate(
            "Store.getState().settings.defaultLogType") in ['repair', 'patrol', 'routine', 'other'],
            pg.evaluate("Store.getState().settings.defaultLogType"))

        # ---------- 报表阶段筛选 ----------
        go('reports')
        pg.wait_for_timeout(700)
        has_stage = pg.evaluate(
            "Array.from(document.querySelectorAll('option')).some(function(o){return o.textContent==='秋季学期'})")
        check('TC-88 报表阶段筛选仍使用教学阶段', has_stage)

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
