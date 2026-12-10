# -*- coding: utf-8 -*-
"""四需求 · B8/B12 确认口径统一测试（TC-35~TC-42）。

隔离临时库 + 临时端口 + Playwright。验证：
  P1 前端按钮收口（待跟进 / 当天新建 / 已结案不显示「已知悉」）
  P2 服务端日期为准 + 400 文案业务化
  批量逐条反馈、清单显示确认人/时间/来源、确认不改主档、确认不计工作量
后续批次（B11）会在此文件追加 TC-47 / TC-48 配件入口用例。

运行：python tests/test_req4_ui.py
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
import urllib.error
import urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0))
PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req4ui_')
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
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:180]) if detail else '')


def api_raw(path, data=None, token=None):
    req = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path),
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except Exception:
            body = {}
        return e.code, body


def api(path, data=None, token=None):
    code, d = api_raw(path, data, token)
    if code != 200:
        raise AssertionError('%s -> %s %s' % (path, code, d))
    return d


def ticket(no, days, status, result='', solved=False):
    return {
        'no': no, 'createdAt': D(days) + 'T09:00:00', 'date': D(days),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': status, 'result': result, 'solved': solved,
        'assignee': '张三', 'action': '换灯泡仍无信号', 'desc': '开机无信号',
        'summary': '开机无信号', 'detail': '', 'parts': '', 'helpers': '',
        'period': 'am', 'stage': '', 'logType': 'repair', 'caller': '现场记录',
        'phone': '', 'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin',
        'durationMin': 20, 'resolvedAt': D(days) + 'T09:20:00', 'closedAt': '',
        'unfixedSince': D(days) if status == 'unfixed' else '',
        'handlingRecords': [], 'timeline': [],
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
        'tickets': [
            ticket('R4-001', 3, 'unfixed', 'unfixed'),   # 历史未解决 · 待确认
            ticket('R4-002', 6, 'unfixed', 'unfixed'),   # 历史未解决 · 待确认
            ticket('R4-006', 4, 'unfixed', 'unfixed'),   # 历史未解决 · 待确认
            ticket('R4-003', 3, 'follow', 'follow'),     # 待跟进 · 不应确认
            ticket('R4-004', 0, 'unfixed', 'unfixed'),   # 当天新建 · 不应确认
            ticket('R4-005', 3, 'closed', 'fixed', True),  # 已结案 · 不应确认
        ],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state', r.get('rev') == 1, r)

    listing = api('/api/daily-acks?date=' + TODAY.isoformat(), token=token)
    nos = [i['no'] for i in listing['items']]
    check('服务端清单只含历史未解决 3 条', sorted(nos) == ['R4-001', 'R4-002', 'R4-006'], nos)
    check('清单响应 date 为服务端日期', listing.get('date') == TODAY.isoformat(), listing.get('date'))

    snap = api('/api/state', token=token)['tickets']
    before = next(t for t in snap if t['no'] == 'R4-001')

    # ---- 服务端错误契约（P1 / P2）----
    code, d = api_raw('/api/daily-acks/ack',
                      {'items': ['R4-001'], 'date': D(1)}, token)
    check('TC-38 页面日期落后 → 400 DATE_MISMATCH + serverDate',
          code == 400 and d.get('code') == 'DATE_MISMATCH' and
          d.get('serverDate') == TODAY.isoformat() and '对齐' in d.get('error', ''), (code, d))

    code, d = api_raw('/api/daily-acks/ack',
                      {'items': ['R4-003'], 'date': TODAY.isoformat()}, token)
    check('TC-35 待跟进记录 → 400 NOT_IN_CARRY + 业务文案',
          code == 400 and d.get('code') == 'NOT_IN_CARRY' and
          '今日无需确认' in d.get('error', '') and '遗留未结' in d.get('error', ''), (code, d))

    code, d = api_raw('/api/daily-acks/ack',
                      {'items': ['R4-004'], 'date': TODAY.isoformat()}, token)
    check('TC-36 当天新建未解决 → 400（不放宽白名单）', code == 400, (code, d))

    code, d = api_raw('/api/daily-acks/ack',
                      {'items': ['R4-005'], 'date': TODAY.isoformat()}, token)
    check('已结案记录 → 400（防御性不变）', code == 400, (code, d))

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
        pg.wait_for_timeout(1300)
        carry = pg.locator('#dl-carry')
        check('遗留区渲染 3 条待确认', '待确认3' in carry.inner_text().replace(' ', ''),
              carry.inner_text()[:100].replace('\n', ' '))
        work_before = pg.evaluate("Store.logsByDate(Store.fmtDate(Store.nowLocal())).length")

        def open_detail(no):
            pg.evaluate("try{UI.closeDrawer()}catch(e){}")
            pg.wait_for_timeout(150)
            pg.evaluate("Views.dailyLog.detail(%s)" % json.dumps(no))
            pg.wait_for_timeout(500)

        def ack_btn_count():
            return pg.locator('#drawer-foot button').filter(
                has_text=re.compile(r'^已知悉$')).count()

        # TC-35 / TC-36：详情抽屉不再出现「可点但必 400」的按钮
        open_detail('R4-003')
        check('TC-35 待跟进详情不显示「已知悉」按钮', ack_btn_count() == 0, ack_btn_count())
        check('TC-35 待跟进详情仍可「再次填写结果」',
              pg.locator('#drawer-foot button', has_text='再次填写结果').count() == 1, '')
        open_detail('R4-004')
        check('TC-36 当天新建未解决详情不显示「已知悉」按钮', ack_btn_count() == 0, ack_btn_count())
        open_detail('R4-005')
        check('已结案详情不显示「已知悉」按钮', ack_btn_count() == 0, ack_btn_count())

        # TC-37：历史未解决且待确认 → 有按钮，点击成功落库
        open_detail('R4-001')
        check('TC-37 历史未解决详情显示「已知悉」按钮', ack_btn_count() == 1, ack_btn_count())
        pg.locator('#drawer-foot button').filter(has_text=re.compile(r'^已知悉$')).click()
        pg.wait_for_timeout(900)
        listing2 = api('/api/daily-acks?date=' + TODAY.isoformat(), token=token)
        it = next((i for i in listing2['items'] if i['no'] == 'R4-001'), {})
        check('TC-37 手工确认成功落库', it.get('ackState') == 'confirmed', it)
        # TC-41：清单显示确认人 / 时间 / 来源
        check('TC-41 清单返回 ackBy / ackAt / ackSource / late / lateReason',
              all(k in it for k in ('ackBy', 'ackAt', 'ackSource', 'late', 'lateReason')), it)
        check('TC-41 确认来源为逐条', it.get('ackSource') == 'manual', it.get('ackSource'))
        pg.evaluate("try{UI.closeDrawer()}catch(e){}")
        pg.wait_for_timeout(200)
        carry = pg.locator('#dl-carry')
        txt = carry.inner_text().replace(' ', '')
        check('TC-41 页面显示「确认人 于 时间 已确认（来源）」',
              '已确认' in txt and ('逐条' in txt or '批量' in txt) and
              bool(re.search(r'\d{2}:\d{2}:\d{2}', txt)), txt[:180])

        # TC-05 八不改 / TC-42 确认不计工作量
        snap2 = api('/api/state', token=token)['tickets']
        after = next(t for t in snap2 if t['no'] == 'R4-001')
        keys = ('status', 'result', 'assignee', 'action', 'createdAt',
                'unfixedSince', 'locked', 'handlingSeq')
        diff = {k: (before.get(k), after.get(k)) for k in keys if before.get(k) != after.get(k)}
        check('TC-41 确认后主档 8 字段零变化', not diff, diff)
        work = pg.evaluate("Store.logsByDate(Store.fmtDate(Store.nowLocal())).length")
        check('TC-42 确认不生成当日日志行（条数前后一致）',
              work == work_before, (work_before, work))

        # TC-40：批量逐条提交，逐条反馈且来源标记为 batch
        btn = pg.locator('#dl-carry button', has_text='一键全部已知悉')
        check('批量入口存在且显示剩余 2 条', '2' in btn.inner_text(), btn.inner_text())
        btn.click()
        pg.wait_for_timeout(1400)
        listing3 = api('/api/daily-acks?date=' + TODAY.isoformat(), token=token)
        sources = {i['no']: i.get('ackSource') for i in listing3['items']}
        check('TC-40 批量逐条落库：3 条全部已确认',
              listing3.get('confirmed') == 3 and listing3.get('pending') == 0, listing3.get('confirmed'))
        check('TC-40 逐条提交仍保留「批量」来源',
              sources.get('R4-002') == 'batch' and sources.get('R4-006') == 'batch', sources)

        # TC-39：陈旧缓存 → 服务端状态变更后失败自动重拉，按钮不残留
        obj = api('/api/state', token=token)
        base_rev = obj.get('rev', 0)
        obj.pop('rev', None)
        obj['baseRev'] = base_rev   # 已有数据必须带版本号
        for t in obj['tickets']:
            if t['no'] == 'R4-002':
                t['status'] = 'follow'; t['result'] = 'follow'
        api('/api/state', obj, token)
        pg.evaluate("Views.dailyLog.ackOne('R4-002')")
        pg.wait_for_timeout(1000)
        check('TC-39 状态变更后确认失败不残留可点按钮',
              'R4-002' not in pg.locator('#dl-carry').inner_text(),
              pg.locator('#dl-carry').inner_text()[:120].replace('\n', ' '))

        # ---- TC-29 UI：再次填写结果表单（B15 后：原责任人灰化只读 + 本次处理人下拉，无改派框） ----
        pg.reload(wait_until='load')
        pg.wait_for_timeout(1100)
        pg.evaluate("try{UI.closeDrawer()}catch(e){}")
        pg.evaluate("Views.dailyLog.rehandle('R4-006')")
        pg.wait_for_timeout(450)
        owner = pg.locator('#rh-owner')
        handler = pg.locator('#rh-handler')
        check('TC-29 原责任人只读且显示原值',
              owner.count() == 1 and owner.get_attribute('readonly') is not None and
              owner.input_value() == '张三',
              owner.input_value() if owner.count() else 'missing')
        check('TC-29 B15 本次处理人为下拉且非空',
              handler.count() == 1 and
              handler.evaluate('function(e){return e.tagName}') == 'SELECT' and
              bool(handler.input_value()), handler.input_value() if handler.count() else 'missing')
        check('TC-29 B15 改派输入框已按需求去掉', pg.locator('#rh-next').count() == 0, '')
        pg.locator('#rh-result').select_option('unfixed')
        pg.locator('#rh-action').fill('B15 浏览器再次处置')
        handler.select_option('李四')
        pg.locator('button', has_text='提交本次结果').click()
        pg.wait_for_timeout(1100)
        st = api('/api/state', token=token)
        t9 = next(x for x in st['tickets'] if x['no'] == 'R4-006')
        rec9 = (t9.get('handlingRecords') or [])[-1]
        check('TC-29 提交后主档 assignee 不变', t9['assignee'] == '张三', t9['assignee'])
        check('TC-29 B15 流水处理人 = 下拉所选李四',
              rec9.get('byName') == '李四' and rec9.get('handlerName') == '李四',
              (rec9.get('byName'), rec9.get('handlerName')))
        check('TC-29 B15 byUser 仍为真实登录账号 admin（反伪造）',
              rec9.get('byUser') == 'admin', rec9.get('byUser'))

        # TC-39 故意触发的 400 属预期业务响应，不算 JS 崩溃
        js_errors = [e for e in errors if not e.startswith('console: Failed to load resource')]
        check('无 JS 运行时错误', not js_errors, js_errors[:3])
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
