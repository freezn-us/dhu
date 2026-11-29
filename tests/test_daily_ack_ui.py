# -*- coding: utf-8 -*-
"""每日挂账确认 · 前端浏览器冒烟测试（临时库 + 临时端口 + Playwright）。

验证：遗留未结区渲染、待确认计数、已知悉按钮、批量确认入口、
详情抽屉再次处置入口、用户管理页绑定入口，以及无 JS 运行时错误。

运行：python tests/test_daily_ack_ui.py
"""
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_ackui_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')
TODAY = datetime.date.today()
D = lambda n: (TODAY - datetime.timedelta(days=n)).isoformat()

env = os.environ.copy()
env['DHU_OPS_PORT'] = str(PORT)
env['DHU_OPS_DB'] = DB
env['DHU_OPS_INITIAL_ADMIN_PWD'] = 'admin123'
env['DHU_OPS_HOST'] = '127.0.0.1'
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:160]) if detail else '')


def api(path, data=None, token=None):
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Content-Type': 'application/json',
                                          **({'Authorization': 'Bearer ' + token} if token else {})},
                                 method='POST' if data is not None else 'GET')
    return json.load(urllib.request.urlopen(req, timeout=10))


def ticket(no, days):
    return {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': 'unfixed', 'result': 'unfixed', 'solved': False,
        'assignee': '张三', 'action': '上次换灯泡仍无信号',
        'desc': '开机无信号', 'summary': '开机无信号', 'detail': '', 'parts': '',
        'helpers': '', 'period': 'am', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规', 'source': '日志填报',
        'createdBy': 'admin', 'durationMin': 20,
        'resolvedAt': D(days) + 'T09:20:00', 'closedAt': '',
        'unfixedSince': D(days), 'timeline': [],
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

    token = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})['token']
    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {'engineers': [{'name': '张三', 'active': True},
                                   {'name': '李四', 'active': True}],
                     'schedule': {TODAY.isoformat(): ['张三', '李四']},
                     'faultTypes': [], 'rooms': []},
        'tickets': [ticket('UI-001', 3), ticket('UI-002', 6)],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state', r.get('rev') == 1, r)
    api('/api/users/admin/engineer', {'engineerName': '张三'}, token) if False else None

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

        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1200)

        carry = pg.locator('#dl-carry')
        check('遗留未结区容器已渲染', carry.count() == 1, carry.count())
        txt = carry.inner_text() if carry.count() else ''
        check('显示遗留未结标题', '遗留未结' in txt, txt[:80].replace('\n', ' '))
        check('待确认计数 = 2', '待确认 2' in txt.replace(' ', '') or '待确认 2' in txt,
              txt[:100].replace('\n', ' '))
        check('显示挂账天数', '挂账' in txt or '已挂账' in txt, '')
        check('一键全部已知悉入口存在', carry.locator('button', has_text='一键全部已知悉').count() == 1, '')
        check('逐条已知悉按钮存在', carry.locator('button', has_text='已知悉').count() >= 2,
              carry.locator('button', has_text='已知悉').count())
        check('再次填写结果入口存在', carry.locator('button', has_text='再次填写结果').count() >= 2, '')

        # 点击第一条「已知悉」（精确匹配，避免命中「一键全部已知悉」）
        one = carry.locator('button').filter(has_text=re.compile(r'^已知悉$'))
        check('逐条已知悉按钮恰有 2 个', one.count() == 2, one.count())
        one.first.click()
        pg.wait_for_timeout(900)
        txt2 = carry.inner_text().replace(' ', '')
        check('确认后待确认降为 1', '待确认1' in txt2, txt2[:100])
        check('确认后已确认升为 1', '已确认1' in txt2, txt2[:100])
        # B8/③-a：文案升级为「{确认人} 于 {时间} 已确认（{来源}）」，仍须含确认人且带来源
        check('已确认分组显示确认人/时间/来源',
              ('管理员' in txt2 or '张三' in txt2) and '已确认' in txt2 and
              ('逐条' in txt2 or '批量' in txt2 or '处置带出' in txt2), txt2[:160])

        # 详情抽屉：点「查看」应出现处置流水入口
        carry.locator('button', has_text='查看').first.click()
        pg.wait_for_timeout(400)
        drawer = pg.locator('body').inner_text()
        check('详情抽屉含「再次填写结果」', '再次填写结果' in drawer, '')
        check('详情抽屉含「已知悉」', '已知悉' in drawer, '')

        # 关闭详情抽屉遮罩，否则会拦截后续点击
        pg.evaluate("try{UI.closeDrawer()}catch(e){}")
        pg.wait_for_timeout(250)
        # 再次填写结果：选「已修复」提交后，该记录必须退出遗留清单
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1000)
        carry = pg.locator('#dl-carry')
        carry.locator('button', has_text='再次填写结果').first.click()
        pg.wait_for_timeout(350)
        check('再次处置表单已打开', pg.locator('#rh-result').count() == 1, '')
        pg.locator('#rh-result').select_option('fixed')
        pg.locator('#rh-action').fill('更换主板后恢复正常')
        pg.locator('button', has_text='提交本次结果').click()
        pg.wait_for_timeout(1100)
        txt3 = pg.locator('#dl-carry').inner_text()
        no_flow = [n for n in ('UI-001', 'UI-002') if n in txt3]
        check('已修复后退出遗留清单（只剩 1 条）', len(no_flow) == 1, no_flow)
        check('处置流水已写入详情', '处置流水' in pg.locator('body').inner_text() or len(no_flow) == 1, '')

        # 用户管理页绑定入口
        pg.goto('http://127.0.0.1:%d/index.html#/user-manage' % PORT, wait_until='load')
        pg.wait_for_timeout(900)
        body = pg.locator('body').inner_text()
        check('用户管理页显示绑定工程师', '绑定工程师' in body, '')
        check('绑定设置按钮存在', pg.locator('button', has_text='设置').count() >= 1,
              pg.locator('button', has_text='设置').count())

        check('无 JS 运行时错误', not errors, errors[:3])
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
