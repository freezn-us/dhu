# -*- coding: utf-8 -*-
"""B19 · 每日工作日志楼栋列 浏览器验收（TC-101~TC-108）。

隔离临时库 + 临时端口 + Playwright。验证：
  三个时段表格均在序号后新增楼栋列；楼栋优先取日志 building，缺失时按教室编号反推；
  详情抽屉新增独立楼栋行且教室编号不再重复；三时段巡检确认平铺显示楼栋；
  空时段 colspan 同步为 11；导出工作簿仍含楼栋列（无退化）。

运行：python tests/test_req8_building_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req8b_')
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


ROOMS = [
    {'no': '1101', 'building': '一教', 'active': True},
    {'no': '2101', 'building': '二教', 'active': True},
    {'no': '3101', 'building': '三教', 'active': True},
]

BASE_TICKET = {
    'fault': '投影仪问题', 'status': 'closed', 'result': 'fixed', 'solved': True,
    'assignee': '张三', 'action': '已处理', 'parts': '', 'helpers': '',
    'stage': '秋季学期', 'logType': 'repair', 'caller': '现场记录', 'phone': '',
    'urgency': '常规', 'source': '日志填报', 'createdBy': 'admin', 'durationMin': 20,
    'timeline': [], 'handlingRecords': [], 'handlingSeq': 0,
}


def ticket(no, period, room, building, summary):
    t = dict(BASE_TICKET)
    t.update({'no': no, 'createdAt': D(0) + 'T09:00:00', 'date': D(0),
              'period': period, 'room': room, 'building': building,
              'summary': summary, 'desc': summary})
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
            'categories': [
                {'id': 'repair', 'name': '报修处理', 'color': '#1677ff', 'desc': '', 'builtinKey': 'repair', 'enabled': True},
                {'id': 'patrol', 'name': '日常巡检', 'color': '#52c41a', 'desc': '', 'builtinKey': 'patrol', 'enabled': True},
            ],
            'defaultCategory': 'repair', 'schedule': {},
        },
        'tickets': [
            ticket('LD-AM-1', 'am', '2101', '二教', '上午二教投影无信号'),
            ticket('LD-PM-1', 'pm', '1101', '', '下午一教话筒无声'),
        ],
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
        pg.clock.install(time=datetime.datetime.combine(TODAY, datetime.time(10, 0)))
        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1400)

        # ---------- 三个时段表格 ----------
        heads = pg.locator('.dl-scope .period table.log thead').all_inner_texts()
        check('TC-101 三个时段表格均存在', len(heads) == 3, len(heads))
        ths = pg.locator('.dl-scope .period table.log thead tr').first.locator('th').all_inner_texts()
        check('TC-101 楼栋列在序号之后', len(ths) == 11 and ths[0] == '序号' and ths[1] == '楼栋' and ths[2] == '添加时间', ths)

        cells = pg.evaluate("""(function(){
          return Array.from(document.querySelectorAll('.dl-scope .period table.log tbody tr:not(.empty-row)')).map(function(tr){
            return {seq:tr.children[0].textContent.trim(), bld:tr.children[1].textContent.trim(),
                    room:tr.children[3].textContent.trim()};
          });
        })()""")
        check('TC-102 表格显示 2 条记录', len(cells) == 2, cells)
        check('TC-102 楼栋取日志 building', any(c['bld'] == '二教' and c['room'] == '2101' for c in cells), cells)
        check('TC-103 缺失 building 时按教室反推', any(c['bld'] == '一教' and c['room'] == '1101' for c in cells), cells)

        colspans = pg.evaluate("""Array.from(document.querySelectorAll('.dl-scope .period table.log .empty-row td')).map(function(e){return e.getAttribute('colspan')})""")
        check('TC-104 空时段 colspan 为 11', colspans and all(x == '11' for x in colspans), colspans)

        # ---------- 详情抽屉 ----------
        pg.evaluate("Views.dailyLog.detail('LD-AM-1')")
        pg.wait_for_timeout(400)
        kv = pg.evaluate("""(function(){
          var out={}; document.querySelectorAll('.kv2 > span').forEach(function(e,i,a){
            if(e.classList.contains('k')) out[e.textContent.trim()]=a[i+1]?a[i+1].textContent.trim():'';
          }); return out;
        })()""")
        check('TC-105 详情新增独立楼栋行', kv.get('楼栋') == '二教', kv)
        room_val = kv.get('教室编号', '')
        check('TC-105 教室编号不再重复楼栋', '二教' not in room_val, room_val)

        pg.evaluate("Views.dailyLog.detail('LD-PM-1')")
        pg.wait_for_timeout(350)
        kv2 = pg.evaluate("""(function(){
          var out={}; document.querySelectorAll('.kv2 > span').forEach(function(e,i,a){
            if(e.classList.contains('k')) out[e.textContent.trim()]=a[i+1]?a[i+1].textContent.trim():'';
          }); return out;
        })()""")
        check('TC-105 详情同样按教室反推楼栋', kv2.get('楼栋') == '一教', kv2)
        pg.evaluate("UI.closeDrawer()")

        # ---------- 三时段巡检确认 ----------
        chks = pg.locator('.dl-scope .side-card .chk b').all_inner_texts()
        check('TC-106 巡检确认共 9 条（3 时段 × 3 楼栋）', len(chks) == 9, len(chks))
        check('TC-106 巡检确认平铺带楼栋', all(' · ' in x and x.split(' · ')[-1] in ('一教', '二教', '三教') for x in chks), chks[:5])
        check('TC-106 时段名称保留', any(x.startswith('上午巡检') for x in chks) and any(x.startswith('晚上巡检') for x in chks), chks[:9])

        # ---------- 导出入口已按需求移除（导出统一走「数据管理」页） ----------
        check('TC-107 导出Excel按钮已移除', pg.locator('button:has-text("导出Excel")').count() == 0)
        check('TC-107 保存今日日志按钮已移除', pg.locator('button:has-text("保存今日日志")').count() == 0)
        check('TC-107 打印按钮已移除', pg.locator('button:has-text("打印")').count() == 0)

        js_errors = [e for e in errors if not e.startswith('console: Failed to load resource')]
        check('TC-108 无 JS 运行时错误', not js_errors, js_errors[:4])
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
