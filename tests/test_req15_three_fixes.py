# -*- coding: utf-8 -*-
"""B28 · 三项修复验收（TC-151~TC-158）。

① 日志详情处置流水只显示处理人姓名，不再暴露账号 / 未绑定；
② 批量录入新增处理时长输入（默认 1 分钟），生成的每条日志按该值写入；快捷短语插入统一 1 分钟；
③ 工作台页头显著显示中文日期 + 星期。

隔离临时库 + 临时端口 + Playwright。
运行：python tests/test_req15_three_fixes.py
"""
import datetime
import json
import os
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req15_')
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


BASE_TICKET = {
    'fault': '投影仪问题', 'status': 'closed', 'result': 'fixed', 'solved': True,
    'assignee': '张三', 'action': '已处理', 'parts': '', 'helpers': '',
    'stage': '秋季学期', 'logType': 'repair', 'caller': '现场记录', 'phone': '',
    'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin', 'durationMin': 5,
    'timeline': [], 'handlingSeq': 1, 'logType': 'repair',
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
    t = dict(BASE_TICKET)
    t.update({
        'no': 'LD-AM-1', 'createdAt': D(0) + 'T09:00:00', 'date': D(0),
        'period': 'am', 'room': '2101', 'building': '二教',
        'summary': '上午二教投影无信号', 'desc': '上午二教投影无信号',
        'handlingRecords': [{
            'seq': 1, 'at': D(0) + 'T09:30:00', 'date': D(0),
            'byUser': 'admin', 'byName': '张三', 'byDisplayName': '管理员',
            'bound': False, 'result': 'fixed', 'action': '更换灯泡',
            'nextAssignee': '李四', 'partsItems': [], 'type': 'handling', 'migrated': False,
        }],
    })
    state = {
        'v': 2, 'createdAt': D(1) + 'T08:00:00',
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'faultTypes': [{'name': '投影仪问题', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2101', 'building': '二教', 'active': True},
                      {'no': '2102', 'building': '二教', 'active': True}],
            'lessonStages': ['秋季学期'], 'defaultStage': '秋季学期',
            'categories': [
                {'id': 'repair', 'name': '报修处理', 'color': '#1677ff', 'desc': '', 'builtinKey': 'repair', 'enabled': True},
                {'id': 'patrol', 'name': '日常巡检', 'color': '#52c41a', 'desc': '', 'builtinKey': 'patrol', 'enabled': True},
            ],
            'defaultCategory': 'repair', 'schedule': {},
        },
        'tickets': [t], 'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state', r.get('rev') == 1, r)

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

        # ---------- ③ 工作台大日期 ----------
        pg.goto('http://127.0.0.1:%d/index.html#/dashboard' % PORT, wait_until='load')
        pg.wait_for_timeout(1200)
        date_text = pg.locator('.dash-date').inner_text() if pg.locator('.dash-date').count() else ''
        expect_date = '%d年%d月%d日' % (TODAY.year, TODAY.month, TODAY.day)
        expect_week = '星期' + ['一', '二', '三', '四', '五', '六', '日'][TODAY.weekday()]
        check('TC-151 工作台显示中文日期', expect_date in date_text, date_text)
        check('TC-151 工作台显示星期', expect_week in date_text, date_text)
        font_size = pg.evaluate("getComputedStyle(document.querySelector('.dash-date b')).fontSize")
        check('TC-152 日期字号显著放大', int(font_size.replace('px', '')) >= 26, font_size)
        check('TC-152 副标题不再重复日期', D(0) not in pg.locator('.page-sub').first.inner_text(),
              pg.locator('.page-sub').first.inner_text()[:80])

        # ---------- ① 流水详情 ----------
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)
        pg.evaluate("Views.dailyLog.detail('LD-AM-1')")
        pg.wait_for_timeout(400)
        tl = pg.locator('.drawer .drawer-sec .timeline').first.inner_text()
        check('TC-153 流水显示处理人姓名', '张三' in tl, tl[:120])
        check('TC-153 不再显示账号', '账号 admin' not in tl and '账号' not in tl, tl[:160])
        check('TC-153 不再显示未绑定', '未绑定' not in tl, tl[:160])
        check('TC-153 改派信息保留', '改派 李四' in tl, tl[:160])
        pg.evaluate("UI.closeDrawer()")

        # ---------- ② 批量录入时长 ----------
        pg.evaluate("Views.dailyLog.batch('am')")
        pg.wait_for_timeout(300)
        check('TC-154 批量表单含时长输入框', pg.locator('#b-duration').count() == 1)
        check('TC-154 时长默认 1 分钟', pg.locator('#b-duration').input_value() == '1',
              pg.locator('#b-duration').input_value())
        # 填 5 分钟，生成 2 条
        pg.locator('#b-duration').fill('5')
        pg.locator('#b-fault').select_option(label='投影仪问题')
        pg.locator('#b-rooms').fill('2101 2102')
        pg.locator('#b-task').fill('批量无信号')
        pg.locator('#b-result').fill('重启恢复')
        pg.wait_for_timeout(300)
        pg.evaluate("Views.dailyLog.doBatch()")
        pg.wait_for_timeout(1500)
        durs = pg.evaluate("""(function(){
          var st = Store.getState();
          return st.tickets.filter(function(t){return (t.desc||'')==='批量无信号';}).map(function(t){return t.durationMin;});
        })()""")
        check('TC-155 批量生成 2 条', len(durs) == 2, durs)
        check('TC-155 每条按输入时长写入', durs and all(x == 5 for x in durs), durs)

        # 快捷短语插入统一 1 分钟（按新增编号定位，避免批量记录排在末尾）
        before_nos = pg.evaluate("Store.getState().tickets.map(function(t){return t.no;})")
        pg.evaluate("Views.dailyLog.useQkDirect(0)")
        pg.wait_for_timeout(1200)
        qk_dur = pg.evaluate("""(function(before){
          var st=Store.getState();
          var added=st.tickets.filter(function(t){return before.indexOf(t.no)<0;});
          return {n:st.tickets.length, d:added.length?added[0].durationMin:null};
        })(%s)""" % json.dumps(before_nos))
        check('TC-156 快捷短语插入成功', qk_dur['n'] == len(before_nos) + 1, qk_dur)
        check('TC-156 快捷短语时长为 1 分钟', qk_dur['d'] == 1, qk_dur)

        check('TC-158 无 JS 运行时错误', not [e for e in errors if not e.startswith('console: Failed')],
              errors[:4])
        b.close()

    print('\n===== 汇总: %d/%d PASS =====' % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)
finally:
    try:
        srv.terminate(); srv.wait(timeout=5)
    except Exception:
        srv.kill()
