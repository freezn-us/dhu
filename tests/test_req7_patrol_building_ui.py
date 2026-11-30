# -*- coding: utf-8 -*-
"""B18 · 巡视任务按档案楼栋拆分 + 处理人保留项不变 浏览器验收（TC-92~TC-105）。

隔离临时库 + 临时端口 + Playwright。验证：
  档案楼栋实时去重生成 3 时段 × N 楼栋任务；任务表显示楼栋、可按楼栋筛选；
  打卡候选教室按任务楼栋过滤；巡检日志与 patrols_mart 写入 building；
  升级前无楼栋任务今日留档隐藏、历史日期原样保留；
  再次填写结果中「管理员（非当日排班）」保留项仍按 beta.3 口径出现。

运行：python tests/test_req7_patrol_building_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req7p_')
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


ROOMS = [
    {'no': '1101', 'building': '一教', 'active': True},
    {'no': '1102', 'building': '一教', 'active': True},
    {'no': '2101', 'building': '二教', 'active': True},
    {'no': '2102', 'building': '二教', 'active': True},
    {'no': '3101', 'building': '三教', 'active': True},
]

BASE_TICKET = {
    'room': '2101', 'building': '二教', 'fault': '投影仪问题', 'status': 'closed',
    'result': 'fixed', 'solved': True, 'assignee': '张三', 'summary': '测试记录',
    'desc': '测试记录', 'action': '已处理', 'parts': '', 'helpers': '', 'period': 'am',
    'stage': '', 'logType': 'repair', 'caller': '现场记录', 'phone': '', 'urgency': '常规',
    'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20, 'timeline': [],
    'handlingRecords': [], 'handlingSeq': 0,
}


def unfixed_ticket():
    t = dict(BASE_TICKET)
    t.update({'no': 'U-001', 'createdAt': D(3) + 'T09:00:00', 'date': D(3),
              'status': 'unfixed', 'result': 'unfixed', 'solved': False,
              'summary': '管理员上次处理的未解决事项', 'unfixedSince': D(3),
              'lastHandledBy': '管理员'})
    return t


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
            'engineers': [{'name': '张三', 'active': True}],
            'faultTypes': [{'name': '投影仪问题', 'active': True, 'symptoms': []}],
            'rooms': ROOMS,
            'lessonStages': ['秋季学期'], 'defaultStage': '秋季学期',
            'categories': [{'id': 'patrol', 'name': '日常巡检', 'color': '#52c41a',
                            'desc': '巡视打卡', 'builtinKey': 'patrol', 'enabled': True}],
            'defaultCategory': 'patrol', 'schedule': {},
        },
        'tickets': [unfixed_ticket()],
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
        # 固定浏览器时钟到上午 10:00，避免过点自动补完成把待打卡任务提前结束
        pg.clock.install(time=datetime.datetime.combine(TODAY, datetime.time(10, 0)))

        def go(route):
            pg.evaluate('App.go(%s)' % json.dumps(route))
            pg.wait_for_timeout(700)

        # ---------- 时段 × 楼栋任务 ----------
        pg.goto('http://127.0.0.1:%d/index.html#/patrol' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)
        go('patrol')
        today = pg.evaluate("Store.fmtDate(Store.nowLocal())")
        total = pg.evaluate("Store.patrolSummary(%s).total" % json.dumps(today))
        bl = pg.evaluate("Array.from(new Set(Store.patrolSummary(%s).list.map(function(p){return p.building}))).sort()" % json.dumps(today))
        check('TC-92 任务按 3 时段 × 3 楼栋生成', total == 9, total)
        check('TC-92 楼栋来自档案去重', set(bl) == {'一教', '二教', '三教'}, bl)
        heads = pg.locator('.patrol-table th').all_inner_texts()
        check('TC-93 任务表新增楼栋列', '楼栋' in heads, heads)
        rows = pg.locator('.patrol-table tbody tr').count()
        check('TC-93 表格显示 9 条任务', rows == 9, rows)

        # ---------- 楼栋筛选 ----------
        check('TC-94 楼栋筛选下拉存在', pg.locator('#pt-building').count() == 1)
        opts = pg.locator('#pt-building option').all_inner_texts()
        check('TC-94 筛选含全部楼栋 + 3 个楼栋', opts == ['全部楼栋', '一教', '二教', '三教'], opts)
        pg.evaluate("Views.patrol.setBuilding('二教')")
        pg.wait_for_timeout(500)
        rows2 = pg.locator('.patrol-table tbody tr').count()
        check('TC-94 筛选二教后剩 3 条', rows2 == 3, rows2)
        stat_total = pg.evaluate("""(function(){
          var e=document.querySelector('.pstat b');return e?parseInt(e.textContent,10):-1;
        })()""")
        check('TC-94 统计卡同步筛选', stat_total == 3, stat_total)
        cells = pg.locator('.patrol-table tbody tr td:nth-child(2)').all_inner_texts()
        check('TC-94 列表楼栋均为二教', cells == ['二教'] * 3, cells)

        # ---------- 打卡候选按楼栋过滤 ----------
        # 当前时间可能已过时段结束时间，自动补完成会把任务标为 done；这里显式恢复一条待打卡任务
        pg.evaluate("""(function(){
          var st=Store.getState(), d=Store.fmtDate(Store.nowLocal());
          var p=st.patrols.filter(function(x){return x.date===d && x.building==='二教';})[0];
          if(p){p.status='pending';p.results={};p.at='';p.by='';p.abnormal='';delete p.auto;}
          Store.save();
        })()""")
        pg.wait_for_timeout(400)
        go('patrol')
        pg.evaluate("Views.patrol.setBuilding('二教')")
        pg.wait_for_timeout(400)
        pg.locator('.patrol-table button:has-text("打卡")').first.click()
        pg.wait_for_timeout(300)
        # 异常教室输入框默认隐藏；先标一项异常让它出现，检查候选后再恢复为正常
        pg.locator('.check-grid input[value="fail"]').first.check()
        pg.locator('#p-rooms-input').click()
        pg.wait_for_timeout(200)
        dd = pg.locator('#p-dropdown').inner_html()
        check('TC-95 候选含本楼栋教室 2101', '2101' in dd, dd[:160])
        check('TC-95 候选不含其他楼栋教室 3101', '3101' not in dd, dd[:160])
        pg.locator('.check-grid input[value="pass"]').first.check()
        pg.wait_for_timeout(150)
        pg.locator('button:has-text("提交打卡")').last.click()
        pg.wait_for_timeout(700)
        pat_logs = pg.evaluate("""Store.getState().tickets.filter(function(t){
          return t.logType==='patrol' && t.building==='二教';}).length""")
        check('TC-96 巡检日志写入楼栋', pat_logs >= 1, pat_logs)
        rep = api('/api/report/patrol?building=%s&from=%s&to=%s' %
                  ('%E4%BA%8C%E6%95%99', today, today), token=token)
        check('TC-96 服务端巡视报表可按楼栋筛选', rep.get('total', 0) >= 1, rep.get('total'))

        # ---------- 升级前无楼栋任务处理 ----------
        pg.evaluate("""(function(){
          var st=Store.getState(), d=Store.fmtDate(Store.nowLocal());
          st.patrols.push({id:'PT-LEGACY-TODAY',date:d,period:'am',name:'上午巡检（旧）',
            plan:'全校教室三时段巡视',status:'pending',results:{},at:'',by:'',remark:'',
            abnormal:'',logNo:'',repairNo:''});
          Store.save();
        })()""")
        pg.wait_for_timeout(500)
        go('patrol')
        pg.evaluate("Views.patrol.setBuilding('')")
        pg.wait_for_timeout(400)
        hidden = pg.evaluate("""(function(){
          var p=Store.getState().patrols.filter(function(x){return x.id==='PT-LEGACY-TODAY';})[0];
          return p?!!p.legacyHidden:false;})()""")
        check('TC-97 今日旧任务留档隐藏', hidden, hidden)
        check('TC-97 旧任务不混入巡视列表', pg.locator('.patrol-table tbody tr').count() == 9,
              pg.locator('.patrol-table tbody tr').count())

        pg.evaluate("""(function(){
          var st=Store.getState(), d=Store.fmtDate(Store.nowLocal());
          var y=new Date(); y.setDate(y.getDate()-1);
          var ds=Store.dateKey(y);
          st.patrols.push({id:'PT-LEGACY-YESTERDAY',date:ds,period:'am',name:'上午巡检（旧）',
            plan:'全校教室三时段巡视',status:'pending',results:{},at:'',by:'',remark:'',
            abnormal:'',logNo:'',repairNo:''});
          Store.save();
        })()""")
        pg.wait_for_timeout(500)
        pg.evaluate("Views.patrol.setDate(%s)" % json.dumps(D(1)))
        pg.wait_for_timeout(500)
        kept = pg.evaluate("""(function(){
          var p=Store.getState().patrols.filter(function(x){return x.id==='PT-LEGACY-YESTERDAY';})[0];
          return p?!!p.legacyHidden:null;})()""")
        check('TC-98 历史日期旧任务原样保留', kept is False, kept)
        pg.evaluate("Views.patrol.setDate(%s)" % json.dumps(today))
        pg.evaluate("Views.patrol.setBuilding('')")
        pg.wait_for_timeout(400)

        # ---------- 基础配置提示 ----------
        go('settings')
        pg.evaluate("Views.settings.switchTab('patrol')")
        pg.wait_for_timeout(500)
        hint = pg.locator('#tab-patrol').inner_text()
        check('TC-99 配置页说明来自档案楼栋', '教室/设备档案' in hint and '一教' in hint, hint[:200])

        # ---------- 处理人保留项保持现状 ----------
        go('daily-log')
        pg.evaluate("Views.dailyLog.rehandle('U-001')")
        pg.wait_for_timeout(400)
        handler = pg.locator('#rh-handler')
        check('TC-100 处理人下拉存在', handler.count() == 1)
        htxt = handler.inner_text() if handler.count() else ''
        check('TC-100 管理员保留项仍标注非当日排班', '管理员（非当日排班）' in htxt, htxt[:160])
        sel = pg.evaluate("(document.getElementById('rh-handler')||{}).value || ''")
        check('TC-100 保留项默认选中', sel == '管理员', sel)
        pg.evaluate("UI.closeDrawer()")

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
