# -*- coding: utf-8 -*-
"""B17 · 统一分类字典 + 未解决事项按钮样式 浏览器验收（TC-76~TC-91）。

隔离临时库 + 临时端口 + Playwright。验证：
  一份分类同时驱动「日志查询」类型筛选、「新增记录」阶段选择、「统计报表」阶段筛选；
  记录可新增/删除/改名/改色/排序/指定默认；查询按 stage 名称或内置 logType 双字段匹配；
  内置业务类型可删除但历史日志仍可显示；未解决事项「查看」弱化、「再次填写结果」为主按钮。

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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req7ui_')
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


def ticket(no, logtype, stage, summary):
    return {
        'no': no, 'createdAt': D(2) + 'T09:00:00', 'date': D(2),
        'room': '2113', 'building': '一教', 'fault': '投影仪问题',
        'status': 'closed', 'result': 'fixed', 'solved': True,
        'assignee': '张三', 'summary': summary, 'desc': summary, 'detail': '',
        'action': '已处理', 'parts': '', 'helpers': '', 'period': 'am',
        'stage': stage, 'logType': logtype, 'caller': '现场记录',
        'phone': '', 'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin',
        'durationMin': 20, 'timeline': [],
    }


CATS = [
    {'id': 'repair',  'name': '故障报修', 'color': '#1677ff', 'desc': '报修处理', 'builtinKey': 'repair', 'enabled': True},
    {'id': 'patrol',  'name': '日常巡检', 'color': '#52c41a', 'desc': '巡视打卡', 'builtinKey': 'patrol', 'enabled': True},
    {'id': 'routine', 'name': '主动维护', 'color': '#fa8c16', 'desc': '主动检查', 'builtinKey': 'routine', 'enabled': True},
    {'id': 'other',   'name': '其他事项', 'color': '#722ed1', 'desc': '其他', 'builtinKey': 'other', 'enabled': True},
    {'id': 'cat_aut', 'name': '秋季学期', 'color': '#8f959e', 'desc': '', 'builtinKey': None, 'enabled': True},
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
            'categories': CATS, 'defaultCategory': 'repair',
        },
        'tickets': [ticket('L-001', 'repair', '秋季学期', '投影无信号'),
                    ticket('L-002', 'patrol', '', '上午巡检')],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    unfixed = ticket('U-001', 'repair', '', '未解决事项测试')
    unfixed['status'] = 'unfixed'
    unfixed['result'] = 'unfixed'
    unfixed['solved'] = False
    unfixed['createdAt'] = D(3) + 'T09:00:00'
    unfixed['unfixedSince'] = D(3)
    state['tickets'].append(unfixed)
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

        def remove_cat(cid):
            pg.evaluate("Views.settings.removeCategory(%s)" % json.dumps(cid))
            pg.wait_for_timeout(150)
            if pg.locator('#confirm-ok').count():
                pg.locator('#confirm-ok').click()
            pg.wait_for_timeout(600)

        pg.goto('http://127.0.0.1:%d/index.html#/settings' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)
        pg.evaluate("Views.settings.switchTab('logtypes')")
        pg.wait_for_timeout(400)

        # ---------- 统一分类页面 ----------
        # beta.4 起新增「系统软件更新」分类（口径③-A），基础分类 5 -> 6 项
        cat_names = pg.evaluate("Store.categories().map(function(c){return c.name})")
        check('TC-76 统一分类字典 6 项（含系统软件更新）',
              len(cat_names) == 6 and '系统软件更新' in cat_names, cat_names)
        check('TC-76 教学阶段独立区块已取消', pg.evaluate(
            "document.getElementById('tab-logtypes').textContent.indexOf('教学阶段（报表筛选）')<0"))
        check('TC-76 页面提供新增与删除入口',
              pg.locator('#category-add').count() == 1 and
              pg.locator('#tab-logtypes .lt-row [title="删除"]').count() == 6)
        # 内置 4 项（故障报修/日常巡检/主动维护/其他事项），自定义 2 项（秋季学期/系统软件更新）
        check('TC-77 内置与自定义标记',
              pg.locator('#tab-logtypes .lt-kind.builtin').count() == 4 and
              pg.locator('#tab-logtypes .lt-kind:not(.builtin)').count() == 2)

        # ---------- 新增 / 改名 / 排序 / 默认 / 删除 ----------
        pg.locator('#category-add').fill('春季学期')
        pg.evaluate('Views.settings.addCategory()')
        pg.wait_for_timeout(600)
        check('TC-78 新增分类生效', pg.evaluate('Store.categories().length') == 7,
              pg.evaluate("Store.categories().map(function(c){return c.name})"))
        spring_id = pg.evaluate("(Store.categories().filter(function(c){return c.name==='春季学期'})[0]||{}).id")
        check('TC-78 自定义分类无内置 key', pg.evaluate(
            "(Store.categoryById(%s)||{}).builtinKey" % json.dumps(spring_id)) is None)
        pg.evaluate("Views.settings.renameCategory(%s,'春季学期B')" % json.dumps(spring_id))
        pg.wait_for_timeout(500)
        check('TC-79 改名生效', pg.evaluate(
            "Store.categoryById(%s).name" % json.dumps(spring_id)) == '春季学期B')
        pg.evaluate("Views.settings.moveCategory(%s,-1)" % json.dumps(spring_id))
        pg.wait_for_timeout(500)
        check('TC-80 排序生效', pg.evaluate(
            "Store.categories().map(function(c){return c.name})").index('春季学期B') == 5,
            pg.evaluate("Store.categories().map(function(c){return c.name})"))
        pg.evaluate("Views.settings.setDefaultCategory('cat_aut')")
        pg.wait_for_timeout(500)
        check('TC-81 指定默认生效', pg.evaluate("Store.getState().settings.defaultCategory") == 'cat_aut')
        remove_cat(spring_id)
        check('TC-82 删除分类生效', pg.evaluate('Store.categories().length') == 6,
              pg.evaluate("Store.categories().map(function(c){return c.name})"))

        # ---------- 查询下拉与双字段匹配 ----------
        go('tickets')
        opts = pg.locator('#q-type option').all_inner_texts()
        check('TC-83 查询下拉读统一分类',
              opts == ['全部类型', '故障报修', '日常巡检', '主动维护', '其他事项', '秋季学期', '系统软件更新'], opts)
        pg.locator('#q-type').select_option('cat_aut')
        pg.evaluate('Views.tickets.search()')
        pg.wait_for_timeout(400)
        rows = pg.locator('.data-table tbody tr').all_inner_texts()
        check('TC-84 自定义分类按 stage 命中', any('L-001' in r for r in rows) and
              not any('L-002' in r for r in rows), rows)
        pg.locator('#q-type').select_option('patrol')
        pg.evaluate('Views.tickets.search()')
        pg.wait_for_timeout(400)
        rows2 = pg.locator('.data-table tbody tr').all_inner_texts()
        check('TC-85 内置分类按 logType 命中（无 stage 也命中）',
              any('L-002' in r for r in rows2) and not any('L-001' in r for r in rows2), rows2)
        pg.locator('#q-type').select_option('')
        pg.evaluate('Views.tickets.search()')
        pg.wait_for_timeout(400)

        # ---------- 新增记录阶段下拉 ----------
        go('intake')
        intake_opts = pg.locator('#i-stage option').all_inner_texts()
        check('TC-86 新增记录阶段读统一分类',
              intake_opts == ['故障报修', '日常巡检', '主动维护', '其他事项', '秋季学期', '系统软件更新'], intake_opts)
        check('TC-86 默认项来自统一分类', pg.locator('#i-stage').input_value() == '秋季学期',
              pg.locator('#i-stage').input_value())

        # ---------- 报表阶段筛选 ----------
        go('reports')
        pg.wait_for_timeout(700)
        report_opts = pg.evaluate(
            "Array.from(document.querySelectorAll('select option')).map(function(o){return o.textContent})")
        check('TC-87 报表阶段读统一分类', '秋季学期' in report_opts and '故障报修' in report_opts,
              report_opts[:12])
        code, d = api_raw('/api/report/summary?from=%s&to=%s&stage=%s&stageKey=patrol' %
                          (D(7), D(0), urllib.request.quote('日常巡检')), token=token)
        check('TC-88 服务端双字段匹配可用', code == 200 and d.get('total', 0) >= 1, (code, d.get('total')))

        # ---------- 内置类型可删除 ----------
        remove_cat('patrol')
        check('TC-89 内置类型可删除', pg.evaluate(
            "Store.categories().map(function(c){return c.id}).indexOf('patrol')") < 0)
        check('TC-89 历史日志按 key 仍显示名称', pg.evaluate(
            "Store.LOG_TYPES.patrol.label") == '日常巡检', pg.evaluate("Store.LOG_TYPES.patrol.label"))

        # ---------- 至少保留 1 项 ----------
        ids = pg.evaluate("Store.categories().map(function(c){return c.id})")
        for cid in ids[:-1]:
            remove_cat(cid)
        check('TC-90 至少保留 1 项', pg.evaluate('Store.categories().length') == 1,
              pg.evaluate("Store.categories().map(function(c){return c.name})"))

        # ---------- 按钮样式 ----------
        pg.evaluate("App.go('daily-log')")
        pg.wait_for_timeout(800)
        links = pg.locator('.pd-link').count()
        primary = pg.locator('.pd-actions .btn-primary').count()
        check('TC-91 查看已弱化为文字链', links >= 1, links)
        check('TC-91 再次填写结果为蓝色主按钮', primary >= 1, primary)
        style_info = pg.evaluate("""(function(){
          var el = document.querySelector('.pd-actions');
          if (!el) return null;
          var cs = getComputedStyle(el);
          return {justify: cs.justifyContent, gap: cs.gap, display: cs.display};
        })()""")
        check('TC-91 按钮右对齐且间距拉开',
              bool(style_info) and style_info['justify'] in ('flex-end', 'flow-end') and
              style_info['gap'] in ('14px', 'normal'), style_info)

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
