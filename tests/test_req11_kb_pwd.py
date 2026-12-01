# -*- coding: utf-8 -*-
"""v2.2.1-beta.3 · 结案沉淀复选框 + 密码 6 位 验收。

服务端：
  S1 5 位密码创建用户 → 拒绝，提示至少 6 位
  S2 6 位密码创建用户 → 成功
  S3 6 位密码改密 → 成功
  S4 普通用户(daily-log) 追加知识库文章 → 放行（append-only 豁免）
  S5 普通用户 修改已有文章内容 → 403
  S6 普通用户 删除已有文章 → 403

浏览器 UI：
  U1 新增弹窗含「可复用经验」复选框，默认不勾
  U2 处理状态=未解决时复选框禁用；切回已修复且故障类时可用
  U3 不勾保存 → 不弹「结案沉淀」，知识库不新增
  U4 勾选保存 → 知识库新增 1 条，工单 kbRefs 非空
  U5 已沉淀记录详情不再显示「沉淀为经验」按钮

运行：.build-venv/Scripts/python.exe tests/test_req11_kb_pwd.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req11_')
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


def mk_ticket(no, date, room='2113'):
    return {
        'no': no, 'createdAt': date + 'T09:00:00', 'date': date,
        'addedAt': date + 'T14:23:00',
        'room': room, 'building': '一教', 'fault': '投影仪',
        'status': 'closed', 'result': 'fixed', 'solved': True,
        'assignee': '张三', 'action': '更换电池', 'desc': '音频/麦克风没电',
        'summary': '音频/麦克风没电', 'detail': '', 'parts': '', 'partsItems': [],
        'helpers': '李四', 'period': 'am', 'stage': '', 'logType': 'repair',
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

    # ---------- 造数 ----------
    state = {
        'v': 2, 'createdAt': D(0) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True},
                          {'name': 'short5', 'active': True}, {'name': 'sixpwd', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []},
                           {'name': '音频/麦克风', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True}],
            'partCatalog': [{'id': 'PT-001', 'name': 'HDMI线', 'unit': '根', 'active': True}],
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
        'patrols': [], 'assets': {'devices': []},
        'kb': {'articles': [{'id': 'KB-OLD', 'title': '既有经验', 'category': '投影仪',
                             'tags': [], 'scene': '', 'symptoms': '', 'steps': ['旧步骤'],
                             'notice': '', 'source': '手工', 'author': 'admin',
                             'createdAt': D(5) + 'T10:00:00', 'updatedAt': D(5) + 'T10:00:00',
                             'views': 0, 'helpful': 0, 'hits': 0, 'builtin': False}]},
        'baseRev': 0,
    }
    check('初始化 state', api('/api/state', state, admin).get('rev') == 1)

    # ---------- S1 / S2 密码下限（用户名须在工程师名单内） ----------
    code, d = api_raw('/api/users', {'name': 'u_short5', 'pwd': 'Ab123', 'display_name': 'short5', 'role': '工程师'}, admin)
    check('S1 5 位密码被拒绝', code == 400 and '至少 6 位' in str(d.get('error', '')), 'code=%s %s' % (code, d))

    code, d = api_raw('/api/users', {'name': 'u_six', 'pwd': 'Ab1234', 'display_name': 'sixpwd', 'role': '工程师'}, admin)
    check('S2 6 位密码可创建用户', code in (200, 201), 'code=%s %s' % (code, d))
    tok6 = api('/api/login', {'name': 'u_six', 'pwd': 'Ab1234'})['token']
    check('S2b 6 位密码可登录', bool(tok6))

    # ---------- S3 6 位改密 ----------
    code, d = api_raw('/api/change-password', {'old_pwd': 'Ab1234', 'new_pwd': 'Cd5678'}, tok6)
    check('S3 改为 6 位新密码成功', code == 200, 'code=%s %s' % (code, d))

    api('/api/users', {'name': 'lisi', 'pwd': 'Lisi@2026abcd',
                       'display_name': '李四', 'role': '工程师'}, admin)
    api('/api/users/lisi/permissions', {'permissions': ['daily-log']}, admin, method='PUT')
    lisi = api('/api/login', {'name': 'lisi', 'pwd': 'Lisi@2026abcd'})['token']

    # ---------- S4 追加放行 ----------
    cur = api('/api/state', token=lisi)
    cur.pop('rev', None)
    new_art = {'id': 'KB-NEW', 'title': '工程师新增经验', 'category': '投影仪',
               'tags': [], 'scene': '', 'symptoms': '', 'steps': ['步骤'],
               'notice': '', 'source': '工单沉淀', 'author': '李四',
               'createdAt': D(0) + 'T15:00:00', 'updatedAt': D(0) + 'T15:00:00',
               'views': 0, 'helpful': 0, 'hits': 0, 'builtin': False}
    cur['kb']['articles'].insert(0, new_art)
    cur['baseRev'] = api('/api/state', token=lisi).get('rev', 0)
    code, d = api_raw('/api/state', cur, lisi)
    check('S4 工程师追加知识库文章被放行', code == 200, 'code=%s %s' % (code, d))

    # ---------- S5 篡改已有文章 → 403 ----------
    cur = api('/api/state', token=lisi)
    cur.pop('rev', None)
    for a in cur['kb']['articles']:
        if a['id'] == 'KB-OLD':
            a['title'] = '被篡改的标题'
    cur['baseRev'] = api('/api/state', token=lisi).get('rev', 0)
    code, d = api_raw('/api/state', cur, lisi)
    check('S5 工程师篡改已有文章被拒绝', code == 403 and '知识库' in str(d.get('error', '')), 'code=%s %s' % (code, d))

    # ---------- S6 删除已有文章 → 403 ----------
    cur = api('/api/state', token=lisi)
    cur.pop('rev', None)
    cur['kb']['articles'] = [a for a in cur['kb']['articles'] if a['id'] != 'KB-OLD']
    cur['baseRev'] = api('/api/state', token=lisi).get('rev', 0)
    code, d = api_raw('/api/state', cur, lisi)
    check('S6 工程师删除已有文章被拒绝', code == 403, 'code=%s %s' % (code, d))

    errors = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel='chrome', headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)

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
        pg.wait_for_timeout(800)

        def open_new():
            pg.locator('.period-head button:has-text("新增")').first.click()
            pg.wait_for_timeout(400)

        def fill_basic():
            pg.select_option('#f-fault', '投影仪')
            pg.wait_for_timeout(150)
            pg.locator('#f-room').fill('2113')
            pg.locator('#f-task').fill('投影仪开机无响应')
            pg.locator('#f-result').fill('重启中控后恢复')

        # ---------- U1 复选框存在且默认不勾 ----------
        open_new()
        has_cb = pg.locator('#f-kb').count() > 0
        check('U1a 新增弹窗存在「可复用经验」复选框', has_cb)
        check('U1b 复选框默认不勾选', has_cb and not pg.locator('#f-kb').is_checked())
        # 故障类型默认「请选择」时不可沉淀，选中故障类后才可用
        check('U1c 未选故障类型时复选框禁用',
              has_cb and not pg.locator('#f-kb').is_enabled())
        pg.select_option('#f-fault', '投影仪')
        pg.wait_for_timeout(250)
        check('U1d 选中故障类型后复选框可用', pg.locator('#f-kb').is_enabled())

        # ---------- U2 未解决时禁用 ----------
        pg.locator('#f-state .op[data-result="unfixed"]').click()
        pg.wait_for_timeout(200)
        check('U2a 切到未解决后复选框禁用', not pg.locator('#f-kb').is_enabled())
        pg.locator('#f-state .op[data-result="fixed"]').click()
        pg.wait_for_timeout(200)
        check('U2b 切回已修复后复选框恢复可用', pg.locator('#f-kb').is_enabled())

        # ---------- U3 不勾保存 → 不沉淀、不弹窗 ----------
        kb_before = len(api('/api/state', token=lisi)['kb']['articles'])
        fill_basic()
        pg.locator('#modal-foot button:has-text("保存")').last.click()
        pg.wait_for_timeout(1800)
        modal_txt = pg.locator('.modal').inner_text() if pg.locator('.modal').count() else ''
        check('U3a 未勾选保存后不弹「结案沉淀」', '结案沉淀' not in modal_txt, modal_txt[:120])
        kb_after = len(api('/api/state', token=lisi)['kb']['articles'])
        check('U3b 未勾选保存后知识库无新增', kb_after == kb_before,
              'before=%s after=%s' % (kb_before, kb_after))

        # ---------- U4 勾选保存 → 沉淀 ----------
        open_new()
        fill_basic()
        pg.locator('#f-kb').check()
        pg.wait_for_timeout(120)
        pg.locator('#modal-foot button:has-text("保存")').last.click()
        pg.wait_for_timeout(2000)
        st = api('/api/state', token=lisi)
        kb_new = len(st['kb']['articles'])
        check('U4a 勾选保存后知识库新增 1 条', kb_new == kb_after + 1,
              'before=%s after=%s' % (kb_after, kb_new))
        new_tickets = [t for t in st['tickets'] if t['no'] not in ('T-001',)]
        settled = [t for t in new_tickets if (t.get('kbRefs') or [])]
        check('U4b 仅勾选的那条工单写入 kbRefs',
              len(settled) == 1,
              'settled=%s all=%s' % ([t['no'] for t in settled], [t['no'] for t in new_tickets]))
        art = st['kb']['articles'][0]
        check('U4c 沉淀标题为「处理结果（故障类型）」格式',
              '（投影仪）' in art.get('title', ''), art.get('title'))
        check('U4d 新文章来源标记为工单沉淀',
              '工单沉淀' in str(art.get('source', '')), art.get('source'))

        # ---------- U5 已沉淀记录详情不再显示补沉淀按钮 ----------
        pg.reload(wait_until='load')
        pg.wait_for_timeout(1000)
        settled_no = settled[0]['no'] if settled else ''
        row = pg.locator('table.log tbody tr').filter(
            has_text=settled[0]['summary'] if settled else '____').first
        if settled and row.count():
            row.click()
            pg.wait_for_timeout(500)
            foot = pg.locator('.drawer').inner_text() if pg.locator('.drawer').count() else ''
            check('U5a 已沉淀记录详情不显示「沉淀为经验」', '沉淀为经验' not in foot, foot[-160:])
            pg.evaluate('UI.closeDrawer()')
            pg.wait_for_timeout(300)
        else:
            check('U5a 找到已沉淀记录行', False, 'settled=%s' % (settled[:1],))

        # 未沉淀的记录仍应有补沉淀入口
        pg.reload(wait_until='load')
        pg.wait_for_timeout(900)
        pg.locator('table.log tbody tr').filter(has_text='音频/麦克风没电').first.click()
        pg.wait_for_timeout(500)
        foot2 = pg.locator('.drawer').inner_text() if pg.locator('.drawer').count() else ''
        check('U5b 未沉淀记录详情有「沉淀为经验」入口', '沉淀为经验' in foot2, foot2[-160:])
        pg.evaluate('UI.closeDrawer()')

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
