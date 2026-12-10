"""端到端自测：日志系统 —— 来电生成报修日志、每日日志填报、单条录入、巡视打卡、查询、报表、导入导出、备份、移动端。
服务端版本：启动 Flask 后端（server.py + 临时 SQLite），验证 token 鉴权与服务端持久化。
运行：python tests/ui_selftest.py
"""
import datetime
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'tests', 'output')
SHOTS = os.path.join(ROOT, 'tests', 'screenshots')
os.makedirs(OUT, exist_ok=True)
os.makedirs(SHOTS, exist_ok=True)

from playwright.sync_api import sync_playwright  # noqa: E402

results = []
errors = []


def check(name, cond, detail=''):
    results.append((bool(cond), name, detail))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)) if detail else '')
    if not cond:
        errors.append(name + ' ' + str(detail))


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_selftest_')
DB_PATH = os.path.join(TMP_DIR, 'dhu_selftest_%d.db' % PORT)
if os.path.exists(DB_PATH):
    os.remove(DB_PATH)
if os.environ.get('DHU_OPS_TEST_LICENSE'):
    shutil.copyfile(os.environ['DHU_OPS_TEST_LICENSE'], os.path.join(TMP_DIR, 'license.json'))
else:
    # 与其他隔离测试一致：使用本机临时试用授权，避免项目目录旧授权导致只读或账号数上限。
    sys.path.insert(0, ROOT)
    __import__('license_key')._make_trial(TMP_DIR)


def start_server():
    env = os.environ.copy()
    env['DHU_OPS_PORT'] = str(PORT)
    env['DHU_OPS_DB'] = DB_PATH
    env['DHU_OPS_INITIAL_ADMIN_PWD'] = 'admin123'  # 测试固定初始口令，跳过强制改密
    # 注意：Windows 下 click/colorama 写 DEVNULL 会抛 OSError，输出重定向到日志文件
    log = open(os.path.join(OUT, 'flask-server.log'), 'ab', buffering=0)
    cmd = ([os.environ['DHU_OPS_TEST_SERVER_EXE']] if os.environ.get('DHU_OPS_TEST_SERVER_EXE')
           else [sys.executable, os.path.join(ROOT, 'server.py')])
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/' % PORT, timeout=1)
            return proc
        except Exception:
            time.sleep(0.2)
    proc.terminate()
    raise RuntimeError('Flask 后端启动失败')


def api(path, token=None, data=None, method=None):
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Content-Type': 'application/json',
                                          **({'Authorization': 'Bearer ' + token} if token else {})},
                                 method=method)
    return json.load(urllib.request.urlopen(req))


server = start_server()
BASE = 'http://127.0.0.1:%d/index.html' % PORT
TOKEN = api('/api/login', data={'name': 'admin', 'pwd': 'admin123'})['token']


def seed_schedule():
    """向临时库写入当天及一个未来月份的排课，覆盖空区间跳转和跨页一致性。"""
    today = datetime.date.today().isoformat()
    future = (datetime.date.today() + datetime.timedelta(days=45)).isoformat()
    slots = [
        {'start': '08:00', 'end': '08:50', 'minutes': 50},
        {'start': '09:00', 'end': '09:40', 'minutes': 40},
        {'start': '10:00', 'end': '10:45', 'minutes': 45},
    ]
    rows = [
        ('松1101', 0, 0b011, 0, 0),
        ('松1102', 0, 0, 0b010, 0),
        ('松2201', 0, 0, 0, 0b100),
        ('体育馆', 1, 0b111, 0b111, 0b111),
    ]
    conn = sqlite3.connect(DB_PATH)
    for date in (today, future):
        conn.execute(
            'INSERT INTO schedule_days (date, weekday, slots_json, source_name, source_sha256, '
            'imported_at, imported_by, room_count, regular_rooms, class_count, borrow_count, exam_count) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (date, '自测', json.dumps(slots), 'ui-test.pdf', '0' * 64,
             '2026-01-01T00:00:00', 'test', 4, 1, 999, 999, 999))
        for name, special, cm, bm, em in rows:
            conn.execute(
                'INSERT INTO schedule_rooms (date, name, building, digits, capacity, special, '
                'class_mask, borrow_mask, exam_mask) VALUES (?,?,?,?,?,?,?,?,?)',
                (date, name, '一教', '', 100, special, cm, bm, em))
    conn.commit()
    conn.close()


seed_schedule()
# 登录流程用独立账号验证；账号在页面完成 seedDemo 之后再创建（工程师名单来自 state）


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        ctx = browser.new_context(viewport={'width': 1440, 'height': 960}, accept_downloads=True)
        # 固定到当天 10:00，避免晚上运行时巡视时段已过、自动补完成导致「打卡」按钮消失
        ctx.clock.install(time=datetime.datetime.now().replace(hour=10, minute=0, second=0, microsecond=0))
        # 预置服务端签发的真 token，跳过登录页
        ctx.add_init_script("try{localStorage.setItem('dhu_ops_token', %s);localStorage.setItem('dhu_ops_user','admin')}catch(e){}" % json.dumps(TOKEN))
        page = ctx.new_page()
        page_errors = []
        page.on('pageerror', lambda e: page_errors.append(str(e)))
        console_errors = []
        page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)

        page.goto(BASE, wait_until='load')
        page.wait_for_timeout(700)

        # ---------- 0. 登录流程 ----------
        # 主 ctx 已预置登录态 → 徽章应显示；登录页流程用独立 context（无预置）验证
        # 此时首屏已 seedDemo 写入工程师名单，可创建测试账号（避免同账号二次登录顶掉 admin 会话）
        try:
            api('/api/users', token=TOKEN, data={'name': 'tester', 'pwd': 'login12345', 'role': '工程师', 'display_name': '周佳辉'})
        except urllib.error.HTTPError:
            pass
        api('/api/users/tester/permissions', token=TOKEN, data={'permissions': ['dashboard']}, method='PUT')
        badge_text = page.locator('#login-name-text').inner_text()
        check('登录徽章显示当前用户', page.locator('#login-user').is_visible() and bool(badge_text.strip()), badge_text)
        login_ctx = browser.new_context(viewport={'width': 1440, 'height': 960})
        lp = login_ctx.new_page()
        lp.goto(BASE, wait_until='load')
        lp.wait_for_timeout(600)
        check('未登录时显示登录页', lp.locator('#login-screen').is_visible())
        check('未登录时主界面被遮挡', lp.locator('.kpi').count() == 0 or not lp.locator('.kpi').first.is_visible())
        lp.fill('#login-name', 'tester')
        lp.fill('#login-pwd', 'wrong-pass')
        lp.click('#login-btn')
        lp.wait_for_timeout(600)
        check('错误密码提示', '错误' in lp.locator('#login-err').inner_text(), lp.locator('#login-err').inner_text())
        check('登录失败后仍在登录页', lp.locator('#login-screen').is_visible())
        lp.fill('#login-pwd', 'login12345')
        lp.click('#login-btn')
        lp.wait_for_timeout(1200)
        check('正确密码登录进入主界面', not lp.locator('#login-screen').is_visible() and lp.locator('.kpi').count() >= 5)
        check('登录后徽章显示', lp.locator('#login-user').is_visible())
        lp.screenshot(path=os.path.join(SHOTS, '00-login-ok.png'))
        login_ctx.close()

        # 零权限账号进入系统时显示明确提示，不能兜底渲染工作台。
        api('/api/users', token=TOKEN, data={'name': 'nobody', 'pwd': 'login12345', 'role': '工程师', 'display_name': '李巍巍'})
        api('/api/users/nobody/permissions', token=TOKEN, data={'permissions': []}, method='PUT')
        nobody_token = api('/api/login', data={'name': 'nobody', 'pwd': 'login12345'})['token']
        nobody_ctx = browser.new_context(viewport={'width': 1440, 'height': 960})
        nobody_ctx.add_init_script("try{localStorage.setItem('dhu_ops_token', %s);localStorage.setItem('dhu_ops_user','nobody')}catch(e){}" % json.dumps(nobody_token))
        np = nobody_ctx.new_page()
        np.goto(BASE, wait_until='load')
        np.wait_for_timeout(700)
        check('零权限用户显示无权限页', np.locator('text=暂无访问权限').count() > 0,
              np.locator('#view').inner_text())
        np.screenshot(path=os.path.join(SHOTS, '00-no-permission.png'))
        check('零权限用户不渲染工作台或播种演示数据',
              np.locator('.kpi').count() == 0 and np.evaluate('Store.getState().tickets.length') == 0)
        nobody_ctx.close()

        # ---------- 0.5 服务端安全边界 ----------
        try:
            api('/api/state', data={'tickets': [], 'settings': {}, 'patrols': []})
            check('无 token 写 state 被拒（401）', False, '服务端未拦截')
        except urllib.error.HTTPError as e:
            check('无 token 写 state 被拒（401）', e.code == 401, e.code)
        try:
            api('/api/state')
            check('无 token 读 state 被拒（401）', False, '服务端未拦截')
        except urllib.error.HTTPError as e:
            check('无 token 读 state 被拒（401）', e.code == 401, e.code)
        try:
            api('/api/state', token='forged-token-123')
            check('伪造 token 被拒（401）', False, '服务端未拦截')
        except urllib.error.HTTPError as e:
            check('伪造 token 被拒（401）', e.code == 401, e.code)
        check('浏览器不再落地业务数据（无 dhu_ops_v1）', page.evaluate("localStorage.getItem('dhu_ops_v1')") is None)
        check('state 与备份均不含用户密码', page.evaluate("JSON.stringify(Store.getState().settings).indexOf('password') < 0 && !('users' in Store.getState().settings)"))

        # ---------- 1. 外壳、工作台、巡视自动生成 ----------
        check('页面无 JS 异常', len(page_errors) == 0, page_errors)
        check('五个 KPI 渲染', page.locator('.kpi').count() >= 5, page.locator('.kpi').count())
        cells = page.locator('.wall .cell').count()
        check('教室状态墙渲染 >200 间', cells > 200, cells)
        nav_count = page.locator('.menu-item').count()
        check('侧栏导航 10 项', nav_count >= 10, nav_count)
        seeded = page.evaluate('Store.getState().tickets.length')
        check('演示日志已生成', seeded >= 40, seeded)
        patrol_total = page.evaluate('Store.getState().patrols.length')
        check('巡视任务自动生成（7 天 x 时段 × 楼栋）', patrol_total >= 21, patrol_total)
        page.screenshot(path=os.path.join(SHOTS, '01-dashboard.png'), full_page=True)

        # ---------- 2. 来电登记 → 报修日志 ----------
        page.click('.menu-item[data-route="intake"]')
        page.wait_for_timeout(300)
        page.fill('#i-room', '2113')
        page.wait_for_timeout(100)
        page.fill('#i-caller', '测试张老师')
        page.fill('#i-phone', '内线 8214')
        page.click('#i-faults .pick:has-text("中控/开机故障")')
        page.fill('#i-desc', '自测日志：中控电脑开机无响应，屏幕无信号')
        page.fill('#i-device', '中控/讲台电脑')
        page.click('#i-urg .pick[data-v="紧急"]')
        page.wait_for_timeout(100)
        eng = page.input_value('#i-eng')
        check('按楼栋自动推荐工程师', eng != '', eng)
        page.click('button:has-text("登记并指派")')
        page.wait_for_timeout(500)
        no = page.evaluate('Store.getState().tickets[0].no')
        check('生成 WL 报修日志编号', no.startswith('WL-'), no)
        check('日志详情抽屉已打开', page.locator('#drawer').is_visible())
        check('详情抽屉含日志编号', '日志编号' in page.locator('#drawer-body').inner_text(), page.locator('#drawer-body').inner_text()[:60])
        status = page.evaluate('Store.findTicket("%s").status' % no)
        check('新报修日志状态=assigned', status == 'assigned', status)

        # ---------- 3. 每日工作日志：默认当天 + 三时段 + 补录 ----------
        page.click('#drawer-foot button:has-text("填报")')
        page.wait_for_timeout(400)
        check('补录弹窗打开', page.locator('#modal-mask.show').count() == 1)
        page.fill('#f-result', '重启中控主机后恢复，画面信号正常，测试通过')
        page.click('#modal-foot button.btn-primary')
        page.wait_for_timeout(500)
        filled = page.evaluate('Store.findTicket("%s").status' % no)
        check('补录后日志状态=closed', filled == 'closed', filled)
        preserved = page.evaluate('Store.findTicket("%s").no' % no)
        check('补录保留原编号', preserved == no, preserved)
        # 补录后可能弹出「结案沉淀知识库」引导弹窗；不处理会遮挡后续点击
        page.wait_for_timeout(500)
        if page.locator('#modal-mask.show').count():
            skip = page.locator('#modal-mask button', has_text='跳过')
            if skip.count():
                skip.first.click()
            else:
                page.evaluate('UI.closeModal()')
            page.wait_for_timeout(200)

        page.evaluate("App.go('daily-log')")
        page.wait_for_timeout(500)
        check('每日日志默认当天', page.locator('#dp-val-dl-date').inner_text() == page.evaluate('UI.todayStr()'), page.locator('#dp-val-dl-date').inner_text())
        check('三时段日志表渲染', page.locator('.period').count() == 3, page.locator('.period').count())
        check('纸质表头渲染', page.locator('.sheet-head').is_visible())
        check('当班人员显示', page.locator('.duty-tag').count() >= 1, page.locator('.duty-tag').count())
        check('补录结果出现在当天表格', page.locator('table.log td[title*="重启中控主机后恢复"]').count() >= 1, page.locator('table.log tbody tr').count())
        page.screenshot(path=os.path.join(SHOTS, '02-daily-log.png'), full_page=True)

        # ---------- 4. 单条日志录入 ----------
        page.evaluate("App.go('log-entry')")
        page.wait_for_timeout(500)
        check('单条录入四步卡片', page.locator('.entry-card').count() == 4, page.locator('.entry-card').count())
        check('五类日志类型可选（含系统软件更新）', page.locator('.type-card').count() == 5, page.locator('.type-card').count())
        page.select_option('#e-room', '2113')
        page.fill('#e-summary', '记一条主动维护：课前检查投影信号与话筒电量')
        page.fill('#e-action', '检查完毕，设备状态正常，已更换无线麦电池')
        # 配件已改为结构化编辑器（#e-parts 为兼容用隐藏字段），按真实界面添加
        page.evaluate("PartsEditor.add('dl-parts-entry')")
        page.evaluate("""(function(){
          var row=document.querySelector('#dl-parts-entry .pe-row:last-child');
          if(!row) return;
          row.querySelector('.pe-name').value='5号电池';
          row.querySelector('.pe-qty').value='2';
          row.querySelector('.pe-unit').value='节';
        })()""")
        page.click('button:has-text("提交日志")')
        page.wait_for_timeout(600)
        check('提交后回到每日日志', page.locator('.sheet-head').is_visible())
        new_log = page.evaluate('Store.getState().tickets[0]')
        check('单条录入写入数据', new_log['no'].startswith('WL-'), new_log['no'])
        check('单条录入状态=closed', new_log['status'] == 'closed', new_log['status'])
        check('单条录入责任人为工程师', new_log['assignee'] not in ('', '客服 王丽'), new_log['assignee'])
        check('日志类型=repair', new_log['logType'] == 'repair', new_log['logType'])

        # ---------- 5. 巡视打卡 ----------
        page.evaluate("var st=Store.getState();var today=Store.fmtDate(Store.nowLocal());var p=st.patrols.filter(function(x){return x.date===today;})[0];p.status='pending';p.results={};p.at='';Store.save();")
        page.evaluate("App.go('patrol')")
        page.wait_for_timeout(500)
        check('巡视统计 4 卡', page.locator('.pstat').count() == 4, page.locator('.pstat').count())
        check('巡视计划 3 时段', page.locator('.plan-card').count() == 3, page.locator('.plan-card').count())
        expected_tasks = page.evaluate('Store.PERIODS.length * Store.activeBuildings().length')
        actual_tasks = page.locator('.patrol-table tbody tr').count()
        check('今日巡视任务按时段 × 楼栋生成', actual_tasks == expected_tasks,
              '%s / %s' % (actual_tasks, expected_tasks))
        page.locator('.patrol-table button:has-text("打卡")').first.click()
        page.wait_for_timeout(400)
        check('打卡弹窗含 6 项检查', page.locator('.check-row').count() == 6, page.locator('.check-row').count())
        page.click('#modal-foot button:has-text("提交打卡")')
        page.wait_for_timeout(500)
        patrol_log = page.evaluate('Store.getState().tickets[0]')
        check('打卡自动生成巡检日志', patrol_log['logType'] == 'patrol', patrol_log['logType'])
        done_after = page.evaluate("Store.patrolSummary(Store.fmtDate(Store.nowLocal())).done")
        check('巡视完成数增加', done_after >= 1, done_after)

        # 异常打卡 → 自动转多条报修（多选）
        page.evaluate("var st=Store.getState();var today=Store.fmtDate(Store.nowLocal());st.patrols.forEach(function(x){if(x.date===today){x.status='pending';x.results={};}});Store.save();")
        page.evaluate("App.render()")
        page.wait_for_timeout(300)
        before_repair = page.evaluate('Store.pendingRepairs().length')
        page.locator('.patrol-table button:has-text("打卡")').first.click()
        page.wait_for_timeout(300)
        page.locator('.check-grid input[value="fail"]').first.check()
        page.wait_for_timeout(200)
        # Tag Input 多选 → 直接设 hidden input JSON 值（saveCheckin 会从这里读）
        page.evaluate("""
        (function(){
          document.getElementById('p-rooms').value = JSON.stringify(['2213', '2421']);
        })()
        """)
        page.wait_for_timeout(150)
        selected = page.evaluate("JSON.parse(document.getElementById('p-rooms').value)")
        check('多选 2 个教室已选中', len(selected) == 2, selected)
        # tag-input 宽度校验：应为父容器宽度的约 2/3
        width_ratio = page.evaluate("""
        (function(){
          var el = document.getElementById('p-rooms-wrap');
          var parent = el.parentElement;
          return el.offsetWidth / parent.offsetWidth;
        })()
        """)
        check('异常教室选框宽度≈2/3', 0.6 <= width_ratio <= 0.72, width_ratio)
        page.fill('#p-abnormal', '2213 无线麦无声，2421 功放有嗡鸣声，已排查')
        page.check('#p-create')
        page.click('#modal-foot button:has-text("提交打卡")')
        page.wait_for_timeout(600)
        after_repair = page.evaluate('Store.pendingRepairs().length')
        check('异常打卡 2 教室生成 2 条报修', after_repair == before_repair + 2, '%s -> %s' % (before_repair, after_repair))
        task_repair_nos = page.evaluate('Store.getState().patrols.filter(p=>p.status==="done").slice(-1)[0].repairNos')
        check('巡视任务 repairNos 数组含 2 条', len(task_repair_nos) == 2, task_repair_nos)
        page.screenshot(path=os.path.join(SHOTS, '03-patrol.png'), full_page=True)

        # 巡视完成的巡检日志按时段出现在每日工作日志
        page.evaluate("App.go('daily-log')")
        page.wait_for_timeout(400)
        check('每日日志出现巡检日志', page.locator('table.log tbody tr:has-text("巡检")').count() >= 1, page.locator('table.log tbody tr').count())

        # ---------- 6. 日志查询 ----------
        page.evaluate("App.go('tickets')")
        page.wait_for_timeout(400)
        page.fill('#q-kw', no)
        page.click('button:has-text("查询")')
        page.wait_for_timeout(400)
        check('日志搜索命中自测单', page.locator('.data-table tbody tr').count() == 1, page.locator('.data-table tbody tr').count())
        page.click('.data-table tbody tr')
        page.wait_for_timeout(300)
        page.click('#drawer-foot button:has-text("关闭")')

        # ---------- 7. 报表 ----------
        page.evaluate("App.go('reports')")
        page.wait_for_timeout(1000)
        check('报表 KPI 渲染', page.locator('.kpi').count() >= 5, page.locator('.kpi').count())
        schedule_text = page.locator('#report-schedule').inner_text()
        check('报表排课区块显示统一指标', '可用教室' in schedule_text and '上课课时' in schedule_text and '175' in schedule_text and '100.0%' in schedule_text, schedule_text[:240].replace('\n', ' '))
        stage_text = page.locator('#report-stages').inner_text()
        check('报表阶段统计卡片渲染', '阶段统计' in stage_text and '占比' in stage_text and '紧急' in stage_text, stage_text[:200])
        check('阶段统计行可点击筛选', page.locator('#report-stages tbody tr').count() >= 2, page.locator('#report-stages tbody tr').count())
        page.locator('#report-stages tbody tr').first.click()
        page.wait_for_timeout(900)
        check('点击阶段行写入顶部筛选', page.locator('#report-stage-filter').input_value() != '', page.locator('#report-stage-filter').input_value())
        page.evaluate("Views.reports.setStage('')")
        page.wait_for_timeout(900)
        check('故障类型图有数据', page.locator('.legend-row').count() >= 3, page.locator('.legend-row').count())
        total_before = page.evaluate('Store.stats(UI.daysAgoStr(29), UI.todayStr()).total')
        check('近30天统计有数据', total_before > 10, total_before)
        page.screenshot(path=os.path.join(SHOTS, '04-reports.png'), full_page=True)

        with page.expect_download() as dl:
            page.click('button:has-text("CSV 明细")')
        csv_path = os.path.join(OUT, 'report.csv')
        dl.value.save_as(csv_path)
        check('CSV 导出成功', os.path.getsize(csv_path) > 1000, os.path.getsize(csv_path))

        with page.expect_download() as dl2:
            page.click('button:has-text("导出 Excel")')
        xlsx_path = os.path.join(OUT, 'report.xlsx')
        dl2.value.save_as(xlsx_path)
        check('Excel 报表导出成功', os.path.exists(xlsx_path), os.path.getsize(xlsx_path))
        try:
            import openpyxl
            wb = openpyxl.load_workbook(xlsx_path)
            sheets = wb.sheetnames
            check('Excel 含 9 个工作表（含配件与阶段统计）', len(sheets) == 9, sheets)
            check('Excel 含阶段统计', '阶段统计' in sheets, sheets)
            check('Excel 汇总表有数据', wb['汇总'].max_row >= 10, wb['汇总'].max_row)
            check('Excel 含排课统计及当天明细', '排课统计' in sheets and wb['排课统计'].max_row >= 19 and any(cell.value == datetime.date.today().isoformat() for row in wb['排课统计'].iter_rows() for cell in row), sheets)
            check('Excel 明细表为日志明细', '日志明细' in sheets and wb['日志明细'].max_row > 5, sheets)
        except Exception as e:
            check('Excel 文件可被解析', False, e)

        # PDF 报告 —— 通过 JS 直接构造 blob 并读取，避开浏览器下载事件差异
        pdf_check = page.evaluate("""
        (async function(){
          var s = Store.stats(Store.fromDayStr ? Store.fromDayStr(29) : UI.daysAgoStr(29), UI.todayStr());
          var days = Math.round((new Date(UI.todayStr()) - new Date(UI.daysAgoStr(29))) / 86400000) + 1;
          if (!days) days = 30;
          var html = Views.reports.renderPdfReport(s, days, UI.todayStr() + ' 至 ' + UI.todayStr(),
            Views.reports.buildAnalysis(s, days));
          return {ok: html && html.length > 3000, len: html.length,
            hasAnalysis: html.indexOf('分析报告') >= 0, hasHeader: html.indexOf('东华大学') >= 0 && html.indexOf('工单总量') >= 0,
            hasPrintMedia: html.indexOf('@media print') >= 0};
        })()
        """)
        check('PDF 报告 HTML 已生成', pdf_check['ok'], pdf_check['len'])
        check('PDF 报告含分析报告章节', pdf_check['hasAnalysis'], pdf_check)
        check('PDF 报告含 KPI + 页眉', pdf_check['hasHeader'], pdf_check)
        check('PDF 报告含 @media print', pdf_check['hasPrintMedia'], pdf_check)

        # 阶段筛选只刷新工单；排课数据保持同一日期汇总。
        before_stage = page.locator('#report-schedule').inner_text()
        page.evaluate("Views.reports.setStage('__none__')")
        page.wait_for_timeout(600)
        check('工单阶段筛选不改变排课汇总', page.locator('#report-schedule').inner_text() == before_stage)
        page.evaluate("Views.reports.setStage('')")
        page.wait_for_timeout(500)

        # 排课接口独立失败：工单 KPI 仍正常显示，恢复后可单独重试。
        page.route('**/api/schedule/days?*', lambda route: route.fulfill(status=200, content_type='application/json', body='{invalid json'))
        page.evaluate('Views.reports.retrySchedule()')
        page.wait_for_timeout(600)
        check('排课失败不拖垮工单报表', '加载失败' in page.locator('#report-schedule').inner_text() and page.locator('.kpi').count() >= 5)
        page.unroute('**/api/schedule/days?*')
        page.evaluate('Views.reports.retrySchedule()')
        page.wait_for_timeout(700)

        # 旧日期请求延迟返回，最终页面必须保留新区间的所选 3 天。
        race_text = page.evaluate("""
        (async function(){
          var base = UI.monthStart();
          function plus(n){var d=new Date(base+'T00:00:00');d.setDate(d.getDate()+n);return Store.dateKey(d);}
          var two=plus(1), three=plus(2), original=window.fetch;
          window.fetch=function(url,options){
            if(String(url).indexOf('/api/schedule/days?')>=0 && String(url).indexOf('to='+two)>=0){
              return new Promise(function(resolve,reject){setTimeout(function(){original(url,options).then(resolve,reject);},700);});
            }
            return original(url,options);
          };
          Views.reports.setDate('to',two);
          Views.reports.setDate('to',three);
          await new Promise(function(r){setTimeout(r,1300);});
          window.fetch=original;
          return document.getElementById('report-schedule').innerText;
        })()
        """)
        check('快速切换日期不被旧排课请求覆盖', '所选 3 天' in race_text, race_text[:160].replace('\n', ' '))
        page.evaluate("Views.reports.applyPeriod('month')")
        page.wait_for_timeout(800)

        # 排课查询与报表读取同一个后端 summary。
        page.evaluate("App.go('schedule')")
        page.wait_for_timeout(1000)
        month_text = page.locator('#sc-month-sum').inner_text()
        check('排课查询月度汇总与报表一致', '175' in month_text and '100.0%' in month_text and '上课节数' in month_text, month_text[:240].replace('\n', ' '))

        # 报表切到没有排课的未来区间时，应显示全局导入覆盖并可一键跳到最近已导入月份。
        page.evaluate("App.go('reports')")
        page.wait_for_timeout(700)
        empty_from = (datetime.date.today() + datetime.timedelta(days=90)).isoformat()
        empty_to = (datetime.date.today() + datetime.timedelta(days=120)).isoformat()
        page.evaluate('Views.reports.setDate("to","%s")' % empty_to)
        page.wait_for_timeout(500)
        page.evaluate('Views.reports.setDate("from","%s")' % empty_from)
        page.wait_for_timeout(900)
        empty_schedule_text = page.locator('#report-schedule').inner_text()
        check('报表空区间显示导入覆盖并可一键跳转', '已导入 2 天' in empty_schedule_text and '切换到最近已导入排课' in empty_schedule_text, empty_schedule_text[:280].replace('\n', ' '))
        page.evaluate('Views.reports.gotoNearestSchedule()')
        page.wait_for_timeout(900)
        jumped_text = page.locator('#report-schedule').inner_text()
        check('一键切换后显示排课统计数据', '175' in jumped_text and '100.0%' in jumped_text and '可用教室' in jumped_text, jumped_text[:240].replace('\n', ' '))
        future_ym = (datetime.date.today() + datetime.timedelta(days=45)).strftime('%Y-%m')
        page.evaluate("App.go('schedule')")
        page.wait_for_timeout(600)
        page.fill('#sc-month-pick', future_ym)
        page.dispatch_event('#sc-month-pick', 'change')
        page.wait_for_timeout(900)
        future_month_text = page.locator('#sc-month-sum').inner_text()
        check('报表跳转后的日期与排课查询口径一致', '175' in future_month_text and '100.0%' in future_month_text and '上课节数' in future_month_text, future_month_text[:240].replace('\n', ' '))

        # ---------- 8. 数据导入（XLSX 通用格式） ----------
        import openpyxl
        page.evaluate("App.go('data')")
        page.wait_for_timeout(400)
        xlsx_in1 = os.path.join(OUT, 'import.xlsx')
        wb1 = openpyxl.Workbook()
        ws1 = wb1.active
        ws1.append(['日志编号', '来电时间', '报修人', '联系电话', '教室', '设备', '故障类型', '故障现象', '紧急度', '状态', '工程师', '处理措施', '是否解决'])
        ws1.append(['WL-IMPORT-01', '2026-11-04 09:10', '导入李老师', '内线 8221', '1412', '投影仪', '投影仪问题', '投影画面偏色', '常规', '已记录', '周佳辉', '重新插拔视频线恢复信号', '是'])
        ws1.append(['', '2026-11-04 10:30', '导入王老师', '', '', '扩音设备', '音频/麦克风', '无线麦没有声音', '低', '', '', '', ''])
        wb1.save(xlsx_in1)
        before = page.evaluate('Store.getState().tickets.length')
        page.set_input_files('#file-import', xlsx_in1)
        page.wait_for_timeout(700)
        txt = page.locator('#import-result').inner_text()
        check('XLSX 预览显示可导入 2 行（空教室正常导入）', '可导入 2' in txt and '失败' not in txt, txt[:120].replace('\n', ' '))
        check('XLSX 空教室不再补 0000', '默认按 0000' not in txt, txt[:200].replace('\n', ' '))
        page.click('button:has-text("确认导入 2 条")')
        page.wait_for_timeout(500)
        after = page.evaluate('Store.getState().tickets.length')
        check('XLSX 导入后日志 +2', after == before + 2, '%s -> %s' % (before, after))
        # 用报修人精确定位导入的那条（避免与流程中其他同故障现象日志混淆）
        lack_room = page.evaluate("(Store.getState().tickets.filter(function(t){return t.desc==='无线麦没有声音'&&t.caller==='导入王老师'})[0]||{}).room")
        check('空教室的导入记录教室为空', (lack_room or '') == '', repr(lack_room))
        imported = page.evaluate('Store.getState().tickets.filter(t=>t.no==="WL-IMPORT-01").length')
        check('导入日志编号保留', imported == 1, imported)

        # 重复上传同一文件：应识别重复并跳过，不产生新日志
        page.set_input_files('#file-import', xlsx_in1)
        page.wait_for_timeout(700)
        txt = page.locator('#import-result').inner_text()
        check('重复上传给出提示', '重复 2 条' in txt and '不会再次导入' in txt, txt[:160].replace('\n', ' '))
        check('重复上传无确认按钮', page.locator('button:has-text("确认导入")').count() == 0, '')
        dup_after = page.evaluate('Store.getState().tickets.length')
        check('重复上传不新增日志', dup_after == after, '%s -> %s' % (after, dup_after))

        # ---------- 9. 数据导入（XLSX） ----------
        wb_in = openpyxl.Workbook()
        ws = wb_in.active
        ws.append(['来电时间', '教室', '故障类型', '故障现象', '紧急度', '状态', '工程师', '回访结果'])
        ws.append(['2026/11/03 14:20', '2421', '音频/麦克风', '功放有嗡鸣声', '常规', '已处理', '刘铮', ''])
        ws.append(['2026-11-03 16:00', '1112', '线材', '显示器不显示', '低', '待填报', '', ''])
        xlsx_in = os.path.join(OUT, 'import.xlsx')
        wb_in.save(xlsx_in)
        before = page.evaluate('Store.getState().tickets.length')
        page.set_input_files('#file-import', xlsx_in)
        page.wait_for_timeout(700)
        txt = page.locator('#import-result').inner_text()
        check('XLSX 解析可导入 2 行', '可导入 2' in txt, txt[:100].replace('\n', ' '))
        page.click('button:has-text("确认导入 2 条")')
        page.wait_for_timeout(500)
        after = page.evaluate('Store.getState().tickets.length')
        check('XLSX 导入后日志 +2', after == before + 2, '%s -> %s' % (before, after))

        # ---------- 9.5 一次性运维工作台导入（隐藏路由、原格式、查重） ----------
        ops_xlsx = os.path.join(OUT, 'ops-workbench.xlsx')
        wb_ops = openpyxl.Workbook()
        ws_ops = wb_ops.active
        ws_ops.title = '运维记录'
        ws_ops.append([None, '模块', '标题', '日期', '教学楼', '区域', '教室编号', '对象', '故障类型', '分类', '状态', '优先级', '时段', '现象描述', '处理措施', '处理人', '耗时_分钟', '责任人', '配件名称', '配件数量', '备注', '录入人'])
        ws_ops.append([None, '运维记录', '2522 中控异常', '2026-11-02', '第二教学楼', 'B区', '2522开机故障', '中控系统', '显示器问题', '硬件', '已完成', '高', '课前巡检', '显示器无信号', '重新插拔视频线', '周杨，宋华', 5, '周杨，宋华', None, None, None, 'tester'])
        ws_ops.append([None, '运维记录', '课前巡检', '2026-11-03', '第一教学楼', 'A区', None, '中控系统', '正常', '流程规范', '未完成', '低', '课前巡检', '检查设备', None, None, None, None, None, None, None, 'tester'])
        ws_ops.append([None, '运维记录', '缺现象时使用标题', '2026-11-03T10:20', '第二教学楼', 'A区', '2309.2312', '中控系统', '网络/软件', '网络', '处理中', '中', '课中', None, '继续观察', '刘铮', None, None, None, None, None, 'tester'])
        wb_ops.create_sheet('操作日志').append(['时间', '用户', '操作'])
        wb_ops.create_sheet('变更历史').append(['时间', '用户', '变更明细'])
        wb_ops.save(ops_xlsx)
        page.evaluate("App.go('ops-import')")
        page.wait_for_timeout(400)
        check('一次性导入页可手动访问', page.locator('.page-title').inner_text() == '运维工作台一次性导入', page.locator('.page-title').inner_text())
        check('一次性导入页不进入菜单', page.locator('.menu-item[data-route="ops-import"]').count() == 0)
        before = page.evaluate('Store.getState().tickets.length')
        page.set_input_files('#ops-import-file', ops_xlsx)
        page.wait_for_timeout(800)
        txt = page.locator('#ops-import-result').inner_text()
        check('运维工作台原格式可预览 3 行', '可导入 3 条' in txt and '操作日志、变更历史' in txt, txt[:180].replace('\n', ' '))
        check('缺时间与异常教室给出提醒', '推定为 07:30' in txt and '唯一四位编号' in txt, txt[:240].replace('\n', ' '))
        page.click('#ops-confirm-import')
        page.wait_for_timeout(900)
        after = page.evaluate('Store.getState().tickets.length')
        check('一次性导入后日志 +3', after == before + 3, '%s -> %s' % (before, after))
        ops_rows = page.evaluate("Store.getState().tickets.filter(t=>t.source==='运维工作台导入')")
        check('导入状态映射完整', sorted([t['status'] for t in ops_rows]) == ['closed', 'new', 'processing'], [t['status'] for t in ops_rows])
        extracted = next((t for t in ops_rows if t['room'] == '2522'), None)
        check('异常教室提取且原值留痕', bool(extracted) and '2522开机故障' in extracted['remark'], extracted)
        check('缺现象使用标题且时间推定', any(t['desc'] == '缺现象时使用标题' for t in ops_rows) and extracted and extracted['createdAt'].endswith('07:30'), '')
        check('其他工作表未混入业务日志', all(t['caller'] == '运维工作台' for t in ops_rows) and len(ops_rows) == 3, len(ops_rows))
        page.set_input_files('#ops-import-file', ops_xlsx)
        page.wait_for_timeout(800)
        txt = page.locator('#ops-import-result').inner_text()
        check('一次性导入重复上传实时查重', '系统已有重复 3 条' in txt and page.locator('#ops-confirm-import').count() == 0, txt[:150].replace('\n', ' '))
        page.evaluate("window.__opsAdminFn=Store.isAdmin;Store.isAdmin=function(){return false};App.render()")
        page.wait_for_timeout(300)
        check('非管理员不能停留一次性导入页', not page.url.endswith('#/ops-import'), page.url)
        page.evaluate("Store.isAdmin=window.__opsAdminFn;delete window.__opsAdminFn;App.go('data')")
        page.wait_for_timeout(400)

        # ---------- 10. 备份 / 恢复 ----------
        with page.expect_download() as dl3:
            page.click('button:has-text("导出备份 JSON")')
        bak_path = os.path.join(OUT, 'backup.json')
        dl3.value.save_as(bak_path)
        bak = json.load(open(bak_path, encoding='utf-8'))
        check('备份含全部日志', bak['app'] == 'dhu-ops' and len(bak['tickets']) == after, len(bak['tickets']))
        check('备份含巡视记录', len(bak.get('patrols', [])) >= 21, len(bak.get('patrols', [])))
        check('备份含基础配置', len(bak['settings']['rooms']) > 200 and len(bak['settings']['engineers']) >= 7)

        extra_xlsx = os.path.join(OUT, 'extra.xlsx')
        wb_extra = openpyxl.Workbook()
        ws_extra = wb_extra.active
        ws_extra.append(['来电时间', '教室', '故障类型', '故障现象'])
        ws_extra.append(['2026-11-05 09:00', '2214', '服务类', '测试恢复用'])
        wb_extra.save(extra_xlsx)
        page.set_input_files('#file-import', extra_xlsx)
        page.wait_for_timeout(500)
        page.click('button:has-text("确认导入 1 条")')
        page.wait_for_timeout(400)
        grown = page.evaluate('Store.getState().tickets.length')
        check('恢复前再导入 1 条', grown == after + 1, grown)

        page.set_input_files('#file-restore', bak_path)
        page.wait_for_timeout(400)
        check('恢复前弹出覆盖确认', page.locator('#confirm-ok').count() == 1)
        page.click('#confirm-ok')
        page.wait_for_timeout(500)
        restored = page.evaluate('Store.getState().tickets.length')
        check('备份恢复回滚到备份时数量', restored == after, '%s -> %s' % (grown, restored))
        patrols_restored = page.evaluate('Store.getState().patrols.length')
        check('备份恢复含巡视记录', patrols_restored >= 21, patrols_restored)

        # ---------- 11. 教室档案 / 设备台账 ----------
        page.evaluate("App.go('assets')")
        page.wait_for_timeout(400)
        rooms_n = page.evaluate('Store.getState().settings.rooms.length')
        check('教室档案加载（真实容量表）', rooms_n > 200, rooms_n)
        check('教室档案提供导入/导出入口', page.locator('button:has-text("导入 Excel")').count() > 0)
        room_rows = page.locator('.data-table tbody tr').count()
        check('教室档案每页 30 条', 0 < room_rows <= 30, room_rows)
        check('教室档案提供批量删除入口',
              page.locator('button:has-text("删除本页")').count() > 0
              and page.locator('button:has-text("删除全部")').count() > 0)
        page.click('.tabs button:has-text("设备台账")')
        page.wait_for_timeout(300)
        check('设备台账提供批量删除入口',
              page.locator('button:has-text("删除本页")').count() > 0
              and page.locator('button:has-text("删除全部")').count() > 0)
        page.click('.tabs button:has-text("教室档案")')
        page.wait_for_timeout(300)
        page.evaluate("App.go('dashboard')")
        page.wait_for_timeout(300)
        wall_groups = page.locator('.wall').count()
        check('状态墙按楼栋分组', wall_groups > 1, wall_groups)
        page.evaluate("App.go('assets')")
        page.wait_for_timeout(300)
        page.click('button:has-text("新增教室")')
        page.wait_for_timeout(300)
        page.fill('#r-no', '2399')
        page.select_option('#r-building', '二教')
        page.select_option('#r-zone', 'B区')
        page.select_option('#r-type', '多媒体教室')
        page.fill('#r-cap', '80')
        page.click('#modal-foot button:has-text("保存")')
        page.wait_for_timeout(300)
        new_room = page.evaluate("Store.getState().settings.rooms.filter(function(r){return r.no==='2399'})[0]")
        check('新增教室成功', page.evaluate('Store.getState().settings.rooms.length') == rooms_n + 1)
        check('新增教室字段（区域/类型/容量）',
              new_room and new_room.get('zone') == 'B区' and new_room.get('roomType') == '多媒体教室' and new_room.get('capacity') == 80,
              new_room)
        page.evaluate('Store.removeRoom("2399")')
        check('删除教室成功', page.evaluate('Store.getState().settings.rooms.length') == rooms_n)
        # 真实点击「删除本页」，验证管理员 API、确认框与权威状态刷新完整链路。
        page.click('button:has-text("删除本页")')
        page.wait_for_timeout(200)
        page.click('#confirm-ok')
        page.wait_for_timeout(1000)
        after_bulk = page.evaluate('Store.getState().settings.rooms.length')
        check('删除本页按钮真实删除并刷新状态', after_bulk == rooms_n - room_rows,
              '%s -> %s（本页 %s）' % (rooms_n, after_bulk, room_rows))
        page.evaluate("App.go('settings')")
        page.wait_for_timeout(300)
        check('基础配置已移除教室清单 tab', page.locator('button:has-text("教室清单")').count() == 0)
        check('基础配置「日志类型」已改名「阶段」',
              page.locator('.tabs button:has-text("阶段")').count() > 0
              and page.locator('.tabs button:has-text("日志类型")').count() == 0)

        # 优化不变量：新聚合算法必须与旧逐项过滤/排序算法在随机输入上完全同构。
        prop_error = page.evaluate("""() => {
          var S = Store, st = S.getState();
          var oldTickets = st.tickets, oldRooms = st.settings.rooms, oldAssets = st.assets;
          var seed = 20261205;
          function rnd() { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; }
          function oldProfiles() {
            var since = Date.now() - 90 * 86400000, devs = st.assets.devices;
            return st.settings.rooms.map(function (r) {
              var recent = st.tickets.filter(function (t) {
                if (t.room !== r.no) return false;
                var d = S.parseDT(t.createdAt);
                return d && d.getTime() >= since;
              });
              var open = recent.filter(function (t) { return ['new', 'assigned', 'processing', 'waiting'].indexOf(t.status) >= 0; });
              var score = Math.max(20, 100 - recent.length * 6 - open.length * 10);
              var last = st.tickets.filter(function (t) { return t.room === r.no; })
                .sort(function (a, b) { return S.parseDT(b.createdAt) - S.parseDT(a.createdAt); })[0];
              return { room: r, recent: recent, open: open, score: score,
                level: score >= 85 ? 'good' : (score >= 70 ? 'watch' : 'risk'),
                devices: devs.filter(function (d) { return d.room === r.no; }).length,
                lastAt: last ? last.createdAt : '' };
            }).sort(function (a, b) { return a.score - b.score; });
          }
          function oldSeries(days) {
            var out = [], today = S.nowLocal();
            for (var i = days - 1; i >= 0; i--) {
              var d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - i), key = S.dateKey(d);
              out.push({ date: key, label: S.pad(d.getMonth() + 1) + '/' + S.pad(d.getDate()),
                count: st.tickets.filter(function (t) { return S.fmtDate(t.createdAt) === key; }).length });
            }
            return out;
          }
          try {
            var statuses = ['new', 'assigned', 'processing', 'waiting', 'closed', 'follow'];
            var ages = [0, 1, 30, 89, 91, 120];
            for (var round = 0; round < 30; round++) {
              var rooms = [], tickets = [], devs = [];
              for (var i = 0; i < 8; i++) rooms.push({ no: 'R' + i, active: true });
              for (var j = 0; j < 60; j++) {
                var age = ages[Math.floor(rnd() * ages.length)];
                tickets.push({ no: 'P-' + round + '-' + j, room: rooms[Math.floor(rnd() * rooms.length)].no,
                  status: statuses[Math.floor(rnd() * statuses.length)],
                  createdAt: j % 11 === 0 ? '' : S.isoLocal(new Date(Date.now() - age * 86400000)) });
              }
              for (var k = 0; k < 25; k++) devs.push({ id: 'D' + k, room: rooms[Math.floor(rnd() * rooms.length)].no });
              st.settings.rooms = rooms; st.tickets = tickets; st.assets = { devices: devs };
              if (JSON.stringify(S.roomProfiles()) !== JSON.stringify(oldProfiles())) return 'roomProfiles 第 ' + round + ' 组不一致';
              if (JSON.stringify(S.dailySeries(14)) !== JSON.stringify(oldSeries(14))) return 'dailySeries 第 ' + round + ' 组不一致';
            }
          } finally {
            st.tickets = oldTickets; st.settings.rooms = oldRooms; st.assets = oldAssets;
          }
          return '';
        }""")
        check('聚合优化属性回归（30 组固定随机数据）', not prop_error, prop_error)

        # ---------- 12. 刷新持久化 ----------
        page.evaluate("App.go('tickets')")
        page.wait_for_timeout(200)
        page.evaluate('Store.flushSave()')  # 等写回服务端完成
        page.reload(wait_until='load')
        page.wait_for_timeout(600)
        persisted = page.evaluate('Store.getState().tickets.length')
        check('刷新后数据持久化', persisted == after, '%s / %s' % (persisted, after))
        closed2 = page.evaluate('Store.findTicket("%s").status' % no)
        check('刷新后自测日志仍为已记录', closed2 == 'closed', closed2)

        check('全流程无 JS 异常', len(page_errors) == 0, page_errors)
        real_console = [c for c in console_errors if 'favicon' not in c.lower()]
        check('控制台无报错', len(real_console) == 0, real_console[:3])

        # ---------- 13. 移动端 ----------
        mob = ctx.new_page()
        mob.set_viewport_size({'width': 390, 'height': 844})
        mob.goto(BASE + '#/daily-log', wait_until='load')
        mob.wait_for_timeout(700)
        check('移动端底部导航显示', mob.locator('.mobile-nav').is_visible())
        check('移动端每日日志表头显示', mob.locator('.sheet-head').is_visible())
        check('移动端三时段渲染', mob.locator('.period').count() == 3, mob.locator('.period').count())
        mob.screenshot(path=os.path.join(SHOTS, '05-mobile-daily-log.png'))
        mob.goto(BASE + '#/patrol', wait_until='load')
        mob.wait_for_timeout(500)
        check('移动端巡视统计 4 卡', mob.locator('.pstat').count() == 4, mob.locator('.pstat').count())
        check('移动端巡视计划显示', mob.locator('.plan-card').first.is_visible())
        mob.screenshot(path=os.path.join(SHOTS, '06-mobile-patrol.png'))
        mob.goto(BASE + '#/log-entry', wait_until='load')
        mob.wait_for_timeout(500)
        check('移动端单条录入类型卡', mob.locator('.type-card').count() == 5, mob.locator('.type-card').count())
        mob.screenshot(path=os.path.join(SHOTS, '07-mobile-log-entry.png'))

        browser.close()

    # ---------- 14. 服务端持久化：重启进程后数据仍在 SQLite ----------
    global server
    server.terminate()
    server.wait(timeout=8)
    server = start_server()
    t2 = api('/api/login', data={'name': 'admin', 'pwd': 'admin123'})['token']
    st = api('/api/state', token=t2)
    check('重启后端后数据仍在（SQLite 持久化）', len(st.get('tickets', [])) == persisted,
          '%s / %s' % (len(st.get('tickets', [])), persisted))
    check('服务端 state 不含用户密码字段', 'password' not in json.dumps(st.get('settings', {}), ensure_ascii=False))
    passed = sum(1 for r in results if r[0])
    print('\n================ 结果 ================')
    print('通过 %d / %d' % (passed, len(results)))
    if errors:
        print('失败项：')
        for e in errors:
            print(' -', e)
    with open(os.path.join(OUT, 'selftest-result.json'), 'w', encoding='utf-8') as f:
        json.dump({'passed': passed, 'total': len(results),
                   'items': [{'ok': r[0], 'name': r[1], 'detail': str(r[2])} for r in results]},
                  f, ensure_ascii=False, indent=2)
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    finally:
        try:
            server.terminate()
        except Exception:
            pass
        try:
            os.remove(DB_PATH)
        except Exception:
            pass
