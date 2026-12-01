# -*- coding: utf-8 -*-
"""v2.2.0 上线反馈四项修复 · 浏览器 UI 验收。

  需求① 普通用户(lisi, 仅 daily-log) 可对当天已结案日志看到编辑/删除按钮，历史只读
  Bug②  编辑当天已结案日志改配件 → 保存后记录数不变、配件更新、无新增
  需求③ 普通用户排课查询页可见「上传排课表」按钮
  需求④ 工作日志表格与详情显示「添加时间」

运行：.build-venv/Scripts/python.exe tests/test_req9_fourfixes_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req9ui_')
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


def mk_ticket(no, date, status='closed', result='fixed', added=None):
    return {
        'no': no, 'createdAt': date + 'T09:00:00', 'date': date,
        'addedAt': added or (date + 'T14:23:00'),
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

    # 造数：当天已结案 T-001（含 addedAt）、历史已结案 T-002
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
        },
        'tickets': [mk_ticket('T-001', D(0)), mk_ticket('T-002', D(3))],
        'patrols': [], 'assets': {'devices': []}, 'kb': {'articles': []}, 'baseRev': 0,
    }
    check('初始化 state', api('/api/state', state, admin).get('rev') == 1)

    # 建普通用户 lisi（仅 daily-log）
    api('/api/users', {'name': 'lisi', 'pwd': 'Lisi@2026abcd',
                       'display_name': '李四', 'role': '工程师'}, admin)
    api('/api/users/lisi/permissions', {'permissions': ['daily-log']}, admin, method='PUT')
    lisi = api('/api/login', {'name': 'lisi', 'pwd': 'Lisi@2026abcd'})['token']

    errors = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel='chrome', headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)
        # 先用 admin 打开一次页面：让前端规范化补齐 settings/assets/kb 后写回服务端，
        # 使基线 state 与「生产环境已被前端加载过」的真实状态一致，避免无关域触发 403。
        actx = b.new_context()
        actx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);"
            "localStorage.setItem('dhu_ops_user','admin')}catch(e){}" % json.dumps(admin))
        apg = actx.new_page()
        apg.goto('http://127.0.0.1:%d/index.html' % PORT, wait_until='load')
        apg.wait_for_timeout(1200)
        norm = apg.evaluate('JSON.parse(JSON.stringify(Store.getState()))')
        norm.pop('rev', None)
        norm['baseRev'] = api('/api/state', token=admin).get('rev', 0)
        api('/api/state', norm, admin)
        actx.close()

        ctx = b.new_context(accept_downloads=True)
        ctx.add_init_script(
            "try{localStorage.setItem('dhu_ops_token', %s);"
            "localStorage.setItem('dhu_ops_user','lisi')}catch(e){}" % json.dumps(lisi))
        pg = ctx.new_page()
        pg.on('pageerror', lambda e: errors.append(str(e)))
        pg.on('dialog', lambda d: d.accept())
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(600)

        def go(route):
            pg.evaluate('App.go(%s)' % json.dumps(route))
            pg.wait_for_timeout(700)

        # ---------- 需求①：当天已结案可编辑/删除 ----------
        go('daily-log')
        # 页面默认日期今天，统计编辑/删除按钮数量
        edit_cnt = pg.locator('button[title="编辑"]').count()
        del_cnt = pg.locator('button[title="删除"]').count()
        check('普通用户当天已结案日志可见编辑按钮', edit_cnt >= 1, 'edit_cnt=%s' % edit_cnt)
        check('普通用户当天已结案日志可见删除按钮', del_cnt >= 1, 'del_cnt=%s' % del_cnt)

        # ---------- 需求④：添加时间列 ----------
        head = pg.locator('table.log thead').first.inner_text()
        check('工作日志表头含「添加时间」', '添加时间' in head, head[:120])
        row2 = pg.locator('table.log tbody tr').filter(has_text='开机无信号').first.inner_text()
        check('工作日志行显示添加时间 14:23', '14:23' in row2, row2[:150])

        # 详情抽屉显示添加时间（定位包含「开机无信号」的 T-001 行，避开自动巡检记录）
        t001_row = pg.locator('table.log tbody tr').filter(has_text='开机无信号')
        check('T-001 行存在', t001_row.count() >= 1, 'cnt=%s' % t001_row.count())
        if t001_row.count():
            t001_row.first.click()
            pg.wait_for_timeout(400)
            drawer = pg.locator('.drawer').inner_text() if pg.locator('.drawer').count() else pg.content()
            check('详情显示添加时间', '添加时间' in drawer and '14:23' in drawer,
                  drawer[:200] if isinstance(drawer, str) else 'drawer')
            pg.evaluate('UI.closeDrawer()')
            pg.wait_for_timeout(300)

        # ---------- Bug②：编辑当天已结案日志改配件 → 不新增 ----------
        before = len(api('/api/state', token=lisi)['tickets'])
        t001_row.locator('button[title="编辑"]').first.click()
        pg.wait_for_timeout(400)
        # 配件组件在编辑弹窗里
        has_pe = pg.locator('#dl-parts-add').count() > 0
        check('编辑弹窗含配件编辑器', has_pe)
        if has_pe:
            pg.locator('#dl-parts-add button:has-text("添加配件")').click()
            pg.wait_for_timeout(150)
            check('配件行已添加', pg.locator('#dl-parts-add .pe-row').count() >= 1)
            rows = pg.locator('#dl-parts-add .pe-row')
            last = rows.last
            last.locator('.pe-name').fill('HDMI线')
            last.locator('.pe-qty').fill('2')
            last.locator('.pe-unit').fill('根')
            pg.wait_for_timeout(150)
            check('配件输入值已填入',
                  bool(pg.evaluate("PartsEditor.read('dl-parts-add')")))
        # 保存（编辑弹窗的「保存」按钮）
        pg.locator('#modal-foot button:has-text("保存")').last.click()
        pg.wait_for_timeout(1500)
        after_state = api('/api/state', token=lisi)
        after = len(after_state['tickets'])
        check('编辑后记录数不变（无新增）', after == before, 'before=%s after=%s' % (before, after))
        t1 = [t for t in after_state['tickets'] if t['no'] == 'T-001'][0]
        check('编辑后配件已更新到原记录',
              any(p.get('name') == 'HDMI线' for p in t1.get('partsItems', [])),
              t1.get('partsItems'))
        check('编辑后仍为结案状态', t1.get('status') == 'closed', t1.get('status'))

        # ---------- 历史日期只读 ----------
        pg.evaluate('Views.dailyLog.setDate(%s)' % json.dumps(D(3)))
        pg.wait_for_timeout(600)
        hist_edit = pg.locator('button[title="编辑"]').count()
        check('普通用户历史日期日志无编辑按钮', hist_edit == 0, 'hist_edit=%s' % hist_edit)

        # ---------- 需求③：普通用户可见上传课表按钮 ----------
        go('schedule')
        pg.wait_for_timeout(800)
        up_cnt = pg.locator('#sc-upload-btn').count()
        check('普通用户排课页可见上传课表按钮', up_cnt >= 1, 'up_cnt=%s' % up_cnt)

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
