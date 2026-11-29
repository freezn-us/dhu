# -*- coding: utf-8 -*-
"""四需求④ · B11 浏览器验收（TC-47 / TC-48 / TC-50 / 字典 tab / 报表卡片）。

隔离临时库 + 临时端口 + Playwright，验证配件明细在 5 个录入入口都不丢失：
  入口1 每日工作日志 → 新增记录        (#dl-parts-add)
  入口2 每日工作日志 → 批量录入        (#dl-parts-batch)
  入口3 单条日志录入                  (#dl-parts-entry)
  入口4 再次填写结果                  (#dl-parts-rh)
  入口5 运维工作台一次性导入          (parseWorkbook → partsItems)
另验证：基础配置「配件字典」tab、报表「配件消耗」卡片、CSV 按钮、TC-48 流水快照不覆盖。

独立脚本而非追加到 test_req4_ui.py：本用例需要干净的 state（故障字典 / 教室 / 配件字典 /
一条带上一轮配件流水的历史未解决记录），与 B8 确认口径用例的造数相互独立，互不污染。

运行：python tests/test_req4_parts_ui.py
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
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req4partsui_')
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
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:200]) if detail else '')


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


def hist_ticket():
    """历史未解决记录，已带一轮含配件的处置流水（TC-48 基线）。"""
    return {
        'no': 'P-000', 'createdAt': D(4) + 'T09:00:00', 'date': D(4),
        'room': '2113', 'building': '一教', 'fault': '投影仪',
        'status': 'unfixed', 'result': 'unfixed', 'solved': False,
        'assignee': '张三', 'action': '首轮更换灯泡仍无信号',
        'desc': '开机无信号', 'summary': '开机无信号', 'detail': '',
        'parts': '投影灯泡 ×1个',
        'partsItems': [{'name': '投影灯泡', 'qty': 1, 'unit': '个'}],
        'helpers': '', 'period': 'am', 'stage': '', 'logType': 'repair',
        'caller': '现场记录', 'phone': '', 'urgency': '常规', 'source': '日志填报',
        'createdBy': 'admin', 'durationMin': 20, 'resolvedAt': '', 'closedAt': '',
        'unfixedSince': D(4),
        'handlingRecords': [{
            'seq': 1, 'at': D(3) + 'T10:00:00', 'date': D(3),
            'byUser': 'admin', 'byName': '张三', 'result': 'unfixed',
            'action': '首轮更换灯泡仍无信号',
            'partsItems': [{'name': '投影灯泡', 'qty': 1, 'unit': '个'}],
            'nextAssignee': '', 'assignee': ''
        }],
        'timeline': [],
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
        'settings': {
            'engineers': [{'name': '张三', 'active': True}, {'name': '李四', 'active': True}],
            'schedule': {TODAY.isoformat(): ['张三', '李四']},
            'faultTypes': [{'name': '投影仪', 'active': True, 'symptoms': []},
                           {'name': '中控', 'active': True, 'symptoms': []}],
            'rooms': [{'no': '2113', 'building': '一教', 'active': True},
                      {'no': '2115', 'building': '一教', 'active': True}],
            'partCatalog': [
                {'id': 'PT-001', 'name': '投影灯泡', 'unit': '个', 'active': True},
                {'id': 'PT-002', 'name': 'HDMI线', 'unit': '根', 'active': True},
            ],
        },
        'tickets': [hist_ticket()],
        'patrols': [], 'assets': [], 'kb': [], 'baseRev': 0,
    }
    r = api('/api/state', state, token)
    check('初始化 state（含配件字典 / 故障字典 / 历史流水）', r.get('rev') == 1, r)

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
            pg.wait_for_timeout(650)

        def flush():
            # evaluate 会自动 await 返回的 Promise
            pg.evaluate('Store.flushSave()')
            pg.wait_for_timeout(250)

        def add_rows(box_id, rows):
            """在指定 PartsEditor 容器里逐行填入 name / qty / unit。"""
            pg.evaluate('(function(id, n){for(var i=0;i<n;i++){PartsEditor.add(id)}})'
                        '(%s, %d)' % (json.dumps(box_id), len(rows)))
            for i, row in enumerate(rows):
                r = pg.locator('#%s .pe-row' % box_id).nth(i)
                r.locator('.pe-name').fill(row[0])
                r.locator('.pe-qty').fill(str(row[1]))
                r.locator('.pe-unit').fill(row[2])

        def tickets_with(marker):
            st = api('/api/state', token=token)
            return [t for t in st['tickets'] if marker in str(t.get('desc', '')) + str(t.get('summary', ''))]

        pg.goto('http://127.0.0.1:%d/index.html#/daily-log' % PORT, wait_until='load')
        pg.wait_for_timeout(1300)
        check('PartsEditor 组件已加载', pg.evaluate('typeof window.PartsEditor === "object"'), '')
        check('字典命中 2 个启用配件',
              pg.evaluate('PartsEditor.catalog().length') == 2,
              pg.evaluate('PartsEditor.catalog().map(function(x){return x.name})'))

        # ---------- 字典 tab（基础配置） ----------
        go('settings')
        pg.evaluate("Views.settings.switchTab('parts')")
        pg.wait_for_timeout(400)
        tab = pg.locator('#tab-parts')
        check('TC-47 基础配置出现「配件字典」tab',
              tab.count() == 1 and '投影灯泡' in tab.inner_text() and 'HDMI线' in tab.inner_text(),
              tab.inner_text()[:120] if tab.count() else 'missing')
        pg.locator('#part-add-name').fill('无线麦克风电池')
        pg.locator('#part-add-unit').fill('节')
        pg.evaluate('Views.settings.addPart()')
        flush()
        check('字典新增配件写入 settings.partCatalog',
              any(p.get('name') == '无线麦克风电池'
                  for p in api('/api/state', token=token)['settings'].get('partCatalog', [])), '')

        # ---------- 入口 1：每日工作日志 → 新增记录 ----------
        go('daily-log')
        pg.evaluate("Views.dailyLog.add('am')")
        pg.wait_for_timeout(350)
        pg.locator('#f-fault').select_option('投影仪')
        pg.locator('#f-task').fill('B11 新增记录配件登记')
        pg.locator('#f-result').fill('更换灯泡并复测')
        add_rows('dl-parts-add', [('投影灯泡', 2, '个'), ('HDMI线', 1, '根')])
        pg.locator('#modal-foot button.btn-primary').click()
        flush()
        t1 = tickets_with('B11 新增记录配件登记')
        check('TC-47 入口1 新增记录写入 2 条 partsItems',
              len(t1) == 1 and len(t1[0].get('partsItems') or []) == 2,
              t1[0].get('partsItems') if t1 else 'missing')
        check('TC-47 入口1 parts 文本镜像同步',
              bool(t1) and '投影灯泡' in (t1[0].get('parts') or '') and 'HDMI线' in (t1[0].get('parts') or ''),
              t1[0].get('parts') if t1 else '')

        # ---------- 入口 2：每日工作日志 → 批量录入 ----------
        pg.evaluate("Views.dailyLog.batch('am')")
        pg.wait_for_timeout(350)
        pg.locator('#b-fault').select_option('中控')
        pg.locator('#b-rooms').fill('2113 2115')
        pg.locator('#b-task').fill('B11 批量录入配件登记')
        pg.locator('#b-result').fill('统一更换 HDMI 线')
        add_rows('dl-parts-batch', [('HDMI线', 3, '根')])
        pg.locator('#btn-batch-ok').click()
        flush()
        t2 = tickets_with('B11 批量录入配件登记')
        check('TC-47 入口2 批量生成 2 条且每条带统一配件',
              len(t2) == 2 and all(len(t.get('partsItems') or []) == 1 for t in t2),
              [(t.get('no'), t.get('partsItems')) for t in t2])

        # ---------- 入口 3：单条日志录入 ----------
        go('log-entry')
        check('TC-47 隐藏 #e-parts 兼容字段保留',
              pg.locator('#e-parts[type=hidden]').count() == 1, '')
        pg.locator('#e-fault').select_option('投影仪')
        pg.locator('#e-summary').fill('B11 单条录入配件登记')
        pg.locator('#e-action').fill('更换无线麦克风电池')
        add_rows('dl-parts-entry', [('无线麦克风电池', 4, '节')])
        pg.locator('button', has_text='提交日志').click()
        flush()
        t3 = tickets_with('B11 单条录入配件登记')
        check('TC-47 入口3 单条录入写入 partsItems',
              len(t3) == 1 and len(t3[0].get('partsItems') or []) == 1,
              t3[0].get('partsItems') if t3 else 'missing')

        # ---------- 入口 4：再次填写结果（TC-48 追加不覆盖） ----------
        go('daily-log')
        pg.evaluate("Views.dailyLog.rehandle('P-000')")
        pg.wait_for_timeout(400)
        check('TC-48 再次填写结果含配件编辑器',
              pg.locator('#dl-parts-rh').count() == 1, '')
        pg.locator('#rh-result').select_option('unfixed')
        pg.locator('#rh-action').fill('B11 第二轮追加 HDMI 线')
        add_rows('dl-parts-rh', [('HDMI线', 2, '根')])
        pg.locator('button', has_text='提交本次结果').click()
        flush()
        st4 = api('/api/state', token=token)
        p0 = next(t for t in st4['tickets'] if t['no'] == 'P-000')
        recs = p0.get('handlingRecords') or []
        check('TC-48 处置流水追加为 2 轮', len(recs) == 2, len(recs))
        check('TC-48 第 1 轮配件仍为投影灯泡（未被覆盖）',
              len(recs) > 0 and (recs[0].get('partsItems') or [{}])[0].get('name') == '投影灯泡',
              recs[0].get('partsItems') if recs else '')
        check('TC-48 第 2 轮配件为 HDMI线',
              len(recs) > 1 and (recs[1].get('partsItems') or [{}])[0].get('name') == 'HDMI线',
              recs[1].get('partsItems') if len(recs) > 1 else '')
        check('TC-48 主档 partsItems 为最新一轮',
              (p0.get('partsItems') or [{}])[0].get('name') == 'HDMI线',
              p0.get('partsItems'))
        check('TC-48 主档 assignee 仍为原责任人（B9 不退化）',
              p0.get('assignee') == '张三', p0.get('assignee'))

        # ---------- 入口 5：运维工作台一次性导入（解析层） ----------
        imp = pg.evaluate("""(async function () {
          await UI.ensureXLSX();
          var aoa = [
            ['日期','故障类型','现象描述','处理措施','状态','配件名称','配件数量','配件单位','处理人','教室编号','时段'],
            ['%s','投影仪','开机无信号','更换灯泡','已完成','投影灯泡','3','个','张三','2113','上午']
          ];
          var ws = XLSX.utils.aoa_to_sheet(aoa);
          var wb = { SheetNames: ['运维记录'], Sheets: { '运维记录': ws } };
          var r = Views.opsImport.parseWorkbook(wb);
          return { n: r.ok.length, items: r.ok.length ? r.ok[0].partsItems : [],
                   parts: r.ok.length ? r.ok[0].parts : '' };
        })()""" % D(2))
        check('TC-47 入口5 导入解析生成结构化配件明细',
              imp['n'] == 1 and len(imp['items']) == 1 and
              imp['items'][0]['name'] == '投影灯泡' and
              int(imp['items'][0]['qty']) == 3 and imp['items'][0]['unit'] == '个',
              imp)
        check('TC-47 入口5 保留 parts 文本镜像', '投影灯泡' in imp['parts'], imp['parts'])

        # ---------- 报表：配件消耗卡片 / CSV / Excel sheet ----------
        go('reports')
        pg.wait_for_timeout(1900)
        page_txt = pg.locator('body').inner_text()
        check('TC-50 报表页出现「配件消耗」卡片', '配件消耗' in page_txt, '')
        card = pg.locator('.card').filter(has_text='配件消耗').first
        bars = card.locator('.bar-row .lb').all_inner_texts()
        check('TC-50 卡片渲染服务端配件 TOP（Promise.all 索引正确）',
              '投影灯泡' in bars and 'HDMI线' in bars, bars[:6])
        check('TC-50 页头出现「配件明细 CSV」按钮',
              pg.locator('button', has_text='配件明细 CSV').count() >= 1, '')
        check('TC-50 卡片内出现「下载配件明细 CSV」',
              pg.locator('button', has_text='下载配件明细 CSV').count() >= 1, '')
        csv_req = urllib.request.Request(
            'http://127.0.0.1:%d/api/report/parts.csv?from=%s&to=%s'
            % (PORT, D(10), TODAY.isoformat()),
            headers={'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(csv_req, timeout=10) as cr:
                csv_code, csv_body = cr.status, cr.read(200)
        except urllib.error.HTTPError as ce:
            csv_code, csv_body = ce.code, b''
        check('服务端配件明细 CSV 接口可用', csv_code == 200, (csv_code, csv_body[:80]))

        # ---------- 服务端 mart 对账 ----------
        agg = api('/api/report/parts?from=%s&to=%s' % (D(10), TODAY.isoformat()), token=token)
        names = [x['name'] for x in agg.get('byPart', [])]
        check('TC-49 配件统计汇总包含 4 类配件',
              all(n in names for n in ('投影灯泡', 'HDMI线', '无线麦克风电池')), names)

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
