# -*- coding: utf-8 -*-
"""v2.2.1-beta.2 · 「编辑加配件」回归验收（浏览器 UI）。

  A. 编辑当天记录加配件 → 保存后原记录配件更新、记录数不变（不新增）
  B. 日志详情抽屉必须显示「更换配件 / 耗材」区块与配件明细
  C. 「复制为新行」必须保留教室，弹窗明确标注「复制自 xxx」（避免误当成编辑）

运行：.build-venv/Scripts/python.exe tests/test_req10_parts_detail_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req10ui_')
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
            body = json.load(e)
        except Exception:
            body = {}
        return e.code, body


def api(path, data=None, token=None, method=None):
    code, d = api_raw(path, data, token, method)
    if code not in (200, 201):
        raise AssertionError('%s -> %s %s' % (path, code, d))
    return d


def mk_ticket(no, date, room='2113', building='一教'):
    return {
        'no': no, 'createdAt': date + 'T09:00:00', 'date': date,
        'addedAt': date + 'T14:23:00',
        'room': room, 'building': building, 'fault': '投影仪',
        'status': 'closed', 'result': 'fixed', 'solved': True,
        'assignee': '张三', 'action': '更换电池', 'desc': '音频/麦克风没电',
        'summary': '音频/麦克风没电', 'detail': '', 'parts': '', 'partsItems': [],
        'helpers': '李四', 'period': 'pm', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规', 'source': '日志填报',
        'createdBy': 'admin', 'durationMin': 20, 'resolvedAt': '', 'closedAt': '',
        'handlingRecords': [], 'timeline': [], 'locked': True,
        'currentResult': 'fixed',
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

    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
            'partCatalog': [
                {'id': 'PT-001', 'name': 'HDMI线', 'unit': '根', 'active': True},
                {'id': 'PT-002', 'name': '电池', 'unit': '节', 'active': True},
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
        'tickets': [mk_ticket('T-001', D(0))],
        'patrols': [], 'assets': {'devices': []}, 'kb': {'articles': []}, 'baseRev': 0,
    }
    check('初始化 state', api('/api/state', state, admin).get('rev') == 1)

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

        # 先用 admin 打开一次页面，让前端规范化 state 后写回（与生产一致，避免无关域 403）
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
        pg.wait_for_timeout(700)

        def row_t001():
            return pg.locator('table.log tbody tr').filter(has_text='音频/麦克风没电').first

        # ---------- A. 编辑加配件 → 不新增 ----------
        before = len(api('/api/state', token=lisi)['tickets'])
        row_t001().locator('button.act-edit').first.click()
        pg.wait_for_timeout(450)

        edit_head = pg.locator('.modal').inner_text().split('\n')[0] if pg.locator('.modal').count() else ''
        check('编辑弹窗标题为「编辑记录」', '编辑记录' in edit_head, edit_head[:120])

        pg.locator('#dl-parts-add button:has-text("添加配件")').click()
        pg.wait_for_timeout(150)
        last = pg.locator('#dl-parts-add .pe-row').last
        last.locator('.pe-name').fill('HDMI线')
        last.locator('.pe-qty').fill('2')
        last.locator('.pe-unit').fill('根')
        pg.wait_for_timeout(150)
        check('配件输入值已填入',
              bool(pg.evaluate("PartsEditor.read('dl-parts-add')")),
              pg.evaluate("PartsEditor.read('dl-parts-add')"))

        pg.locator('#modal-foot button:has-text("保存")').last.click()
        pg.wait_for_timeout(1800)

        # beta.3 起保存后不再自动弹「结案沉淀」，无需处理弹窗

        after_state = api('/api/state', token=lisi)
        after = len(after_state['tickets'])
        check('编辑保存后记录数不变（没有多出一条）', after == before, 'before=%s after=%s' % (before, after))
        t1 = [t for t in after_state['tickets'] if t['no'] == 'T-001'][0]
        check('配件写入原记录 T-001',
              any(x.get('name') == 'HDMI线' for x in t1.get('partsItems', [])),
              t1.get('partsItems'))
        check('原记录教室未被清空', t1.get('room') == '2113', t1.get('room'))
        check('原记录仍为结案', t1.get('status') == 'closed', t1.get('status'))

        # ---------- B. 详情抽屉显示配件 ----------
        pg.reload(wait_until='load')
        pg.wait_for_timeout(900)
        row_t001().click()
        pg.wait_for_timeout(500)
        drawer = pg.locator('.drawer').inner_text() if pg.locator('.drawer').count() else ''
        check('详情抽屉含「更换配件 / 耗材」区块', '更换配件' in drawer, drawer[:200])
        check('详情抽屉显示配件名与数量', 'HDMI线' in drawer and '2' in drawer,
              [x for x in drawer.split('\n') if 'HDMI' in x or '配件' in x])
        pg.evaluate('UI.closeDrawer()')
        pg.wait_for_timeout(350)

        # ---------- C. 复制为新行：保留教室 + 明确标注 ----------
        before2 = len(api('/api/state', token=lisi)['tickets'])
        row_t001().locator('button.act-copy').first.click()
        pg.wait_for_timeout(450)
        head_txt = pg.locator('.modal').inner_text().split('\n')[0] if pg.locator('.modal').count() else ''
        check('复制弹窗标题标注来源', '复制自' in head_txt and '新增记录' in head_txt, head_txt[:120])
        body_txt = pg.locator('.modal').inner_text() if pg.locator('.modal').count() else ''
        check('复制弹窗提示「保存后会新增一条」', '新增一条' in body_txt, body_txt[:200])
        room_val = pg.locator('#f-room').input_value() if pg.locator('#f-room').count() else ''
        check('复制后教室已带入 2113（不会变「其他」楼栋）', room_val == '2113', 'room=%s' % room_val)

        pg.locator('#modal-foot button:has-text("取消")').click()
        pg.wait_for_timeout(300)
        after2 = len(api('/api/state', token=lisi)['tickets'])
        check('取消复制后记录数不变', after2 == before2, 'before=%s after=%s' % (before2, after2))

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
