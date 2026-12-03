# -*- coding: utf-8 -*-
"""B27 · 三项小需求验收（TC-141~TC-147）。

需求①：每日工作日志「新增记录」弹窗标题旁显示日期；
需求②：每日工作日志页移除「保存今日日志 / 导出Excel / 打印」按钮；
需求③：审计日志用户筛选改为「用户名」（display_name），下拉不再出现登录名。

隔离临时库 + 临时端口 + Playwright。
运行：python tests/test_req14_ui_tweaks.py
"""
import datetime
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req14_')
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


def api(path, data=None, token=None, method=None):
    req = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path),
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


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
        return e.code, json.load(e)


ROOMS = [{'no': '2101', 'building': '二教', 'active': True}]

BASE_TICKET = {
    'fault': '投影仪问题', 'status': 'closed', 'result': 'fixed', 'solved': True,
    'assignee': '张三', 'action': '已处理', 'parts': '', 'helpers': '',
    'stage': '秋季学期', 'logType': 'repair', 'caller': '现场记录', 'phone': '',
    'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
    'timeline': [], 'handlingRecords': [], 'handlingSeq': 0,
}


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
        'v': 2, 'createdAt': D(1) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'faultTypes': [{'name': '投影仪问题', 'active': True, 'symptoms': []}],
            'rooms': ROOMS,
            'lessonStages': ['秋季学期'], 'defaultStage': '秋季学期',
            'categories': [
                {'id': 'repair', 'name': '报修处理', 'color': '#1677ff', 'desc': '', 'builtinKey': 'repair', 'enabled': True},
                {'id': 'patrol', 'name': '日常巡检', 'color': '#52c41a', 'desc': '', 'builtinKey': 'patrol', 'enabled': True},
            ],
            'defaultCategory': 'repair', 'schedule': {},
        },
        'tickets': [
            dict(BASE_TICKET, no='LD-AM-1', createdAt=D(0) + 'T09:00:00', date=D(0),
                 period='am', room='2101', building='二教', summary='上午二教投影无信号', desc='上午二教投影无信号'),
        ],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state', r.get('rev') == 1, r)

    # 创建用户：登录名 lisi，用户名 李四
    code, d = api_raw('/api/users', {'name': 'lisi', 'pwd': 'Lisi@2026abcd',
                                     'display_name': '李四', 'role': '工程师'}, token)
    check('创建用户 lisi（用户名=李四）', code == 200, (code, d))

    # lisi 登录产生审计记录（audit_logs.user = 'lisi'）
    lisi_token = api('/api/login', {'name': 'lisi', 'pwd': 'Lisi@2026abcd'})['token']
    check('lisi 登录成功', bool(lisi_token))

    # ---------- 需求③：审计筛选按用户名 ----------
    aud = api('/api/audit?size=500', token=token)
    users = aud.get('users', [])
    check('TC-145 用户下拉含「李四」', '李四' in users, users)
    check('TC-145 用户下拉不含登录名 lisi', 'lisi' not in users, users)
    check('TC-145 用户下拉含「管理员」', '管理员' in users, users)

    code, by_dn = api_raw('/api/audit?user=%s&size=500' % urllib.parse.quote('李四'), token=token)
    items = by_dn.get('items', [])
    check('TC-146 按用户名「李四」可筛出记录', code == 200 and len(items) > 0, (code, len(items)))
    check('TC-146 筛选结果均属登录名 lisi', all(i.get('user') == 'lisi' for i in items),
          sorted({i.get('user') for i in items}))

    code, by_login = api_raw('/api/audit?user=lisi&size=500', token=token)
    check('TC-146 兼容：按登录名筛选仍有效', code == 200 and
          all(i.get('user') == 'lisi' for i in by_login.get('items', [])) and
          len(by_login.get('items', [])) > 0, (code, len(by_login.get('items', []))))

    # ---------- 需求①②：每日工作日志 UI ----------
    errors = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel='chrome', headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)
        ctx = b.new_context()
        ctx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);"
            "localStorage.setItem('dhu_ops_user','admin')}catch(e){}" % json.dumps(token))
        pg = ctx.new_page()
        pg.on('pageerror', lambda e: errors.append(str(e)))
        pg.on('console', lambda m: errors.append('console: ' + m.text) if m.type == 'error' else None)
        pg.on('dialog', lambda d: d.accept())
        pg.clock.install(time=datetime.datetime.combine(TODAY, datetime.time(10, 0)))
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1400)

        # 需求②：三个按钮已移除
        check('TC-142 保存今日日志按钮已移除',
              pg.locator('.head-acts button:has-text("保存今日日志")').count() == 0)
        check('TC-142 导出Excel按钮已移除',
              pg.locator('.head-acts button:has-text("导出Excel")').count() == 0)
        check('TC-142 打印按钮已移除',
              pg.locator('.head-acts button:has-text("打印")').count() == 0)
        check('TC-142 新增/批量/快捷短语按钮保留',
              pg.locator('.head-acts button:has-text("新增记录")').count() == 1 and
              pg.locator('.head-acts button:has-text("批量录入")').count() == 1 and
              pg.locator('.head-acts button:has-text("快捷短语")').count() == 1)

        # 需求①：新增记录弹窗标题旁显示日期
        pg.evaluate("Views.dailyLog.add()")
        pg.wait_for_timeout(400)
        tag_txt = pg.locator('#modal-title .tag').first.inner_text() if \
            pg.locator('#modal-title .tag').count() else ''
        check('TC-141 弹窗标题旁显示日期', tag_txt == D(0), tag_txt)
        check('TC-141 标题仍为新增记录且含时段', '新增记录' in pg.locator('#modal-title').inner_text()
              and '上午' in pg.locator('#modal-title').inner_text(),
              pg.locator('#modal-title').inner_text()[:80])
        pg.evaluate("UI.closeModal()")

        check('TC-147 无 JS 运行时错误', not [e for e in errors if not e.startswith('console: Failed')],
              errors[:4])
        b.close()

    print('\n===== 汇总: %d/%d PASS =====' % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)
finally:
    try:
        srv.terminate(); srv.wait(timeout=5)
    except Exception:
        srv.kill()
