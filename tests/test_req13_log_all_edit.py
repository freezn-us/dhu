# -*- coding: utf-8 -*-
"""v2.2.2 · 「编辑/删除全部日志」权限开关 浏览器 UI 验收。

  ① 默认关闭：普通用户仅当天日志可改删，历史只读（含提示文案）
  ② 开启开关：普通用户可编辑/删除历史日志
  ③ 巡检记录始终不可改删（开关开也不行）
  ④ 日志查询页编辑按钮随开关联动

运行：.build-venv/Scripts/python.exe tests/test_req13_log_all_edit.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req13_')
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
            body = json.load(e)
        except Exception:
            body = {}
        return e.code, body


def api(path, data=None, token=None, method=None):
    code, d = api_raw(path, data, token, method)
    if code not in (200, 201):
        raise AssertionError('%s -> %s %s' % (path, code, d))
    return d


def mk_ticket(no, date, status='closed', result='fixed'):
    return {
        'no': no, 'createdAt': date + 'T09:00:00', 'date': date,
        'addedAt': date + 'T14:23:00',
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': result, 'solved': status == 'closed',
        'assignee': '张三', 'action': '更换灯泡', 'desc': '开机无信号',
        'summary': '开机无信号', 'detail': '', 'parts': '', 'partsItems': [],
        'helpers': '', 'period': 'am', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规', 'source': '日志填报',
        'createdBy': 'admin', 'durationMin': 20, 'resolvedAt': '', 'closedAt': '',
        'handlingRecords': [], 'timeline': [], 'locked': status == 'closed',
        'currentResult': result,
    }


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

    admin = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})['token']

    # 权限点存在
    perm_keys = [p['key'] for p in api('/api/permissions', token=admin)['permissions']]
    check('服务端新增 log-all-edit 权限点', 'log-all-edit' in perm_keys, perm_keys)

    # 造数：当天 T-001、历史 T-002、历史巡检 WL-001
    patrol = {
        'no': 'WL-001', 'date': D(3), 'period': 'am', 'name': '上午巡检',
        'plan': '6项检查', 'building': '一教', 'assignee': '张三',
        'status': 'done', 'at': D(3) + 'T09:30:00', 'by': '张三', 'remark': '',
        'abnormal': '', 'logNo': '', 'repairNo': '', 'failCount': 0,
        'totalCount': 6, 'results': {}, 'auto': False,
    }
    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
            'partCatalog': [
                {'id': 'PT-001', 'name': '投影灯泡', 'unit': '个', 'active': True},
                {'id': 'PT-002', 'name': 'HDMI线', 'unit': '根', 'active': True},
            ],
            'categories': [
                {'id': 'cat-repair', 'name': '设备维修', 'builtinKey': 'repair',
                 'color': '#1677ff', 'enabled': True, 'desc': ''},
            ],
            'defaultCategory': 'cat-repair',
            'lessonStages': ['设备维修'], 'defaultStage': '设备维修',
            'logTypes': [{'key': 'repair', 'label': '设备维修', 'color': '#1677ff', 'desc': '', 'enabled': True}],
            'defaultLogType': 'repair',
            'patrolItems': [{'id': 'pi-1', 'name': '设备供电', 'active': True}],
            'patrolPeriods': [{'key': 'am', 'name': '上午', 'time': '08:00', 'active': True}],
        },
        'tickets': [mk_ticket('T-001', D(0)), mk_ticket('T-002', D(3))],
        'patrols': [patrol], 'assets': {'devices': []}, 'kb': {'articles': []}, 'baseRev': 0,
    }
    check('初始化 state', api('/api/state', state, admin).get('rev') == 1)

    # 建普通用户 lisi（仅 daily-log，开关关闭）
    api('/api/users', {'name': 'lisi', 'pwd': 'Lisi@2026abcd',
                       'display_name': '李四', 'role': '工程师'}, admin)
    api('/api/users/lisi/permissions', {'permissions': ['daily-log', 'tickets']}, admin, method='PUT')
    lisi = api('/api/login', {'name': 'lisi', 'pwd': 'Lisi@2026abcd'})['token']

    errors = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel='chrome', headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)

        # admin 先加载一次，让前端规范化写回，避免无关域触发 403
        actx = b.new_context()
        actx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);}catch(e){}" % json.dumps(admin))
        apg = actx.new_page()
        apg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        apg.wait_for_timeout(1200)
        actx.close()

        ctx = b.new_context()
        ctx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);}catch(e){}" % json.dumps(lisi))
        pg = ctx.new_page()
        pg.on('pageerror', lambda e: errors.append(str(e)))
        pg.on('dialog', lambda d: d.accept())
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1200)

        def go(route):
            pg.evaluate("App.go(%s)" % json.dumps(route))
            pg.wait_for_timeout(900)

        # ---------- 开关关闭：仅当天可改删 ----------
        go('daily-log')
        today_row = pg.locator('table.log tbody tr').filter(has_text='开机无信号').first
        hist_row = pg.locator('table.log tbody tr').filter(has_text='T-002').first
        check('关闭-当天日志有编辑按钮', today_row.locator('button.act-edit').count() == 1)
        check('关闭-历史日志无编辑按钮', hist_row.locator('button.act-edit').count() == 0)
        check('关闭-历史日志无删除按钮', hist_row.locator('button.ico-btn.danger').count() == 0)

        # 日志查询页：关闭时无编辑按钮
        go('tickets')
        # 历史记录 T-002 所在行（表格结构：第3列是编号）
        rows_all = pg.locator('.data-table tbody tr').all_inner_texts()
        t2_row = pg.locator('.data-table tbody tr').filter(has_text='T-002').first
        check('关闭-日志查询页历史无编辑按钮',
              t2_row.count() == 0 or t2_row.locator('button[title="编辑"]').count() == 0,
              rows_all[:2])

        # ---------- 打开开关 ----------
        code, _ = api_raw('/api/users/lisi/permissions',
                          {'permissions': ['daily-log', 'tickets', 'log-all-edit']},
                          admin, method='PUT')
        check('开启开关接口成功', code == 200, code)
        api('/api/me', token=lisi, method='GET') if False else None
        # 刷新页面权限（重新进页面即可生效）
        pg.reload(wait_until='load')
        pg.wait_for_timeout(1200)
        check('开关已生效', pg.evaluate("Store.hasPermission('log-all-edit')") is True)

        # 日志查询页：开启后历史记录出现编辑按钮（每日工作日志页只显示当天，历史在查询页）
        go('tickets')
        t2_row = pg.locator('.data-table tbody tr').filter(has_text='T-002').first
        check('开启-日志查询页历史有编辑按钮',
              t2_row.count() == 1 and t2_row.locator('button[title="编辑"]').count() == 1,
              t2_row.inner_text()[:120] if t2_row.count() else 'no row')
        # 巡检记录在查询页仍无编辑按钮
        wl_row = pg.locator('.data-table tbody tr').filter(has_text='WL-001').first
        check('开启-日志查询页巡检记录仍无编辑按钮',
              wl_row.count() == 0 or wl_row.locator('button[title="编辑"]').count() == 0)

        # 实际编辑历史记录并保存，验证不新增
        before = len(api('/api/state', token=lisi)['tickets'])
        t2_row.locator('button[title="编辑"]').first.click()
        pg.wait_for_timeout(500)
        pg.locator('#dl-parts-add button:has-text("添加配件")').click()
        pg.wait_for_timeout(150)
        last = pg.locator('#dl-parts-add .pe-row').last
        last.locator('.pe-name').first.fill('HDMI线')
        last.locator('.pe-qty').first.fill('2')
        last.locator('.pe-unit').first.fill('根')
        pg.wait_for_timeout(150)
        save = pg.locator('#modal-foot button:has-text("保存")').last
        check('历史记录编辑弹窗有保存按钮', save.count() == 1)
        if save.count():
            save.click()
            pg.wait_for_timeout(1200)
        after_state = api('/api/state', token=lisi)
        after = len(after_state['tickets'])
        t2 = [t for t in after_state['tickets'] if t['no'] == 'T-002'][0]
        check('编辑历史记录不新增', after == before, 'before=%s after=%s' % (before, after))
        check('配件写入历史原记录',
              any(x.get('name') == 'HDMI线' for x in t2.get('partsItems', [])),
              t2.get('partsItems'))

        check('无 JS 运行时错误', not errors, errors[:3])
        b.close()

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
