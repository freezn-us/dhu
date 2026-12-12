# -*- coding: utf-8 -*-
"""正式月报界面验收：生成 → 提交 → 驳回 → 发布 → 导出，以及指标调整申请与审核。

运行：.build-venv/Scripts/python.exe tests/test_monthly_m5_ui.py
使用临时数据库与试用授权，不触碰生产库、生产授权与任何生产凭据。
"""
import datetime
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SAMPLE_DIR = r'D:\File\AI\class schudel'
P1 = os.path.join(SAMPLE_DIR, 'toroomdetail(1).pdf')
P2 = os.path.join(SAMPLE_DIR, 'toroomdetail02.pdf')

s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_m5ui_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

MONTH = '2026-11'

from playwright.sync_api import sync_playwright  # noqa: E402

results = []

PERMS = {
    'viewer': ['reports'],
    'editor': ['reports', 'monthly_report_edit'],
    'maker': ['reports', 'monthly_report_generate'],
    'approver': ['reports', 'monthly_report_approve'],
    'exporter': ['reports', 'monthly_report_export'],
}
DISPLAY = {'viewer': '王工', 'editor': '张工', 'maker': '陈工',
           'approver': '李工', 'exporter': '刘工'}


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:280]) if detail else '')


def req(path, token=None, data=None, method=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path), data=body,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    try:
        resp = urllib.request.urlopen(r, timeout=60)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except Exception:
            return e.code, {}


def req_raw(path, token):
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                               headers={'Authorization': 'Bearer ' + token})
    try:
        resp = urllib.request.urlopen(r, timeout=60)
        return resp.getcode(), resp.read().decode('utf-8')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


def post_files(path, files, token):
    boundary = '----dhu' + uuid.uuid4().hex
    chunks = []
    for name, content in files:
        chunks.append(('--' + boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="files"; filename="%s"' % name)
                      .encode('utf-8'))
        chunks.append(b'Content-Type: application/pdf')
        chunks.append(b'')
        chunks.append(content)
    chunks.append(('--' + boundary + '--').encode())
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                              data=b'\r\n'.join(chunks), method='POST')
    r.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    r.add_header('Authorization', 'Bearer ' + token)
    try:
        resp = urllib.request.urlopen(r, timeout=180)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode('utf-8'))


def start_server():
    log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                            cwd=ROOT, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(160):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            return proc
        except Exception:
            time.sleep(0.25)
    return proc


def stop_server(proc):
    try:
        proc.terminate()
        proc.wait(timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def q(sql, args=()):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def run_status(run_id):
    rows = q('SELECT status, run_no, approved_by, approved_at FROM report_runs WHERE id=?',
             (run_id,))
    return rows[0] if rows else {}


def main():
    proc = start_server()
    ctxs = []
    browser = None
    playwright = None
    errors = []
    try:
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        admin = login.get('token')
        check('管理员登录', code == 200 and bool(admin), login)

        state = {'v': 2, 'tickets': [], 'patrols': [], 'assets': {'devices': []},
                 'kb': {'articles': []},
                 'settings': {'engineers': [{'name': n} for n in
                                             ('张工', '李工', '王工', '陈工', '刘工')],
                              'rooms': [{'no': '1101', 'building': '一教', 'roomType': '多媒体教室'}],
                              'scheduleScope': {'zones': [
                                  {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$',
                                   'zone': '多媒体教室', 'enabled': True},
                                  {'id': 'z_lab', 'name': '机房', 'match': '机房', 'zone': '机房',
                                   'enabled': True}]}},
                 'baseRev': 0}
        code, r = req('/api/state', admin, state)
        check('写入基础配置', code == 200, r)

        tokens = {}
        for who, perms in PERMS.items():
            code, r = req('/api/users', admin, {'name': who, 'pwd': 'Test@12345',
                                                'display_name': DISPLAY[who], 'role': '工程师'})
            check('创建账号 ' + who, code == 200, r)
            code, r = req('/api/users/%s/permissions' % who, admin,
                          {'permissions': perms}, 'PUT')
            check('授权 ' + who, code == 200, r)
            code, r = req('/api/login', data={'name': who, 'pwd': 'Test@12345'})
            tokens[who] = r.get('token')
            check('登录 ' + who, code == 200 and bool(tokens[who]), r)

        code, r = req('/api/report/monthly/migrate', admin, {})
        check('执行数据迁移', code == 200, r)
        if os.path.exists(P1) and os.path.exists(P2):
            with open(P1, 'rb') as f:
                c1 = f.read()
            with open(P2, 'rb') as f:
                c2 = f.read()
            code, r = post_files('/api/schedule/import',
                                 [('toroomdetail(1).pdf', c1), ('toroomdetail02.pdf', c2)], admin)
            check('导入排课样本', code == 200, (code, r))
        else:
            con = sqlite3.connect(DB)
            for d, name in ((MONTH + '-01', '多媒体教室1101'), (MONTH + '-02', '多媒体教室1102')):
                con.execute('INSERT INTO schedule_rooms (date, name, building) VALUES (?,?,?)',
                            (d, name, '一教'))
                for slot in (1, 2, 3):
                    con.execute('INSERT INTO schedule_slot_occupancy (date, room_name, slot_index, '
                                'kind, course_name, teacher) VALUES (?,?,?,?,?,?)',
                                (d, name, slot, 'class', '测试课程', '张老师'))
                con.execute("INSERT OR REPLACE INTO schedule_coverage (date, expected, status, "
                            "source_type) VALUES (?,1,'imported','pdf')", (d,))
            con.commit()
            con.close()
            print('SKIP：排课样本 PDF 不存在，已直接写入规范化表')

        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '9号电池', 'usage_date': MONTH + '-03', 'unit': '节',
                       'quantity_type': 'exact', 'quantity_exact': 168, 'basis': '值班记录'})
        mat_id = (r.get('record') or {}).get('id')
        req('/api/report/monthly/review', admin,
            {'target': 'material_usages', 'id': mat_id, 'action': 'confirm'})
        check('准备已确认耗材记录', bool(mat_id), r)

        # ---------- 打开页面 ----------
        pw = sync_playwright().start()
        playwright = pw
        try:
            browser = pw.chromium.launch(channel='chrome', headless=True)
        except Exception:
            browser = pw.chromium.launch(headless=True)

        def open_as(who):
            ctx = browser.new_context()
            ctxs.append(ctx)
            ctx.add_init_script(
                "try{localStorage.setItem('dhu_ops_token', %s);"
                "localStorage.setItem('dhu_ops_user', %s)}catch(e){}"
                % (json.dumps(tokens[who]), json.dumps(who)))
            pg = ctx.new_page()
            pg.on('pageerror', lambda e: errors.append(who + ': ' + str(e)))
            pg.goto('http://127.0.0.1:%d/index.html#/monthly' % PORT, wait_until='load')
            pg.wait_for_timeout(1500)
            pg.evaluate("Views.monthly.setMonth(%s)" % json.dumps(MONTH))
            pg.wait_for_timeout(1200)
            pg.locator('.tabs button:has-text("正式月报")').click()
            pg.wait_for_timeout(800)
            return pg

        pg_maker = open_as('maker')
        check('V1 无运行版本时给出空态与生成引导',
              '本月还没有运行版本' in pg_maker.locator('.tabs ~ .card, .card').first.inner_text()
              or '本月还没有运行版本' in pg_maker.content(), pg_maker.content()[:120])
        check('V2 生成入口仅对有生成权限的账号可见',
              pg_maker.locator('button:has-text("生成新版月报")').count() >= 1)

        pg_maker.locator('.head-actions button:has-text("生成新版月报")').first.click()
        pg_maker.wait_for_timeout(400)
        check('V3 生成前填写版本备注', pg_maker.locator('#rp-note').count() == 1)
        pg_maker.fill('#rp-note', '界面验收首次生成')
        pg_maker.locator('.modal-foot button:has-text("生成新版本")').click()
        pg_maker.wait_for_selector('.card-title:has-text("正式月报 ·")', timeout=30000)
        pg_maker.wait_for_timeout(700)
        body = pg_maker.content()
        runs = q('SELECT id FROM report_runs ORDER BY generated_at DESC LIMIT 1')
        run_id = runs[0]['id'] if runs else ''
        check('V4 界面生成后出现正式月报快照', bool(run_id) and run_id in body, run_id)
        check('V5 新版本状态为草稿（未发布）', '草稿（未发布）' in body, body.count('草稿'))
        check('V6 快照写明口径 / 模板 / 公式',
              'monthly-v2' in body and 'monthly-template-v1' in body
              and 'monthly-formula-v1' in body)
        doc = req('/api/report/monthly/report/%s' % run_id, admin)[1].get('report') or {}
        titles = [ch['title'] for ch in doc.get('chapters', [])]
        check('V7 七章标题全部渲染', len(titles) == 7 and all(t in body for t in titles), titles)
        check('V8 生成账号看不到审核按钮',
              pg_maker.locator('button:has-text("提交审核")').count() == 0)
        check('V9 生成账号看不到导出按钮',
              pg_maker.locator('button:has-text("导出 Markdown")').count() == 0)

        # ---------- 只读账号 ----------
        pg_viewer = open_as('viewer')
        vbody = pg_viewer.content()
        check('V10 只读账号能查看已生成版本', run_id in vbody, vbody[:120])
        check('V11 只读账号无任何操作按钮',
              '当前账号无生成/审核/导出权限，只能查看' in vbody
              and pg_viewer.locator('button:has-text("导出")').count() == 0)

        # ---------- 提交 → 驳回 → 再提交 → 发布 ----------
        pg_appr = open_as('approver')
        check('V12 审核账号可见提交审核',
              pg_appr.locator('button:has-text("提交审核")').count() == 1)
        pg_appr.locator('button:has-text("提交审核")').click()
        pg_appr.wait_for_selector('text=待审核', timeout=15000)
        pg_appr.wait_for_timeout(600)
        check('V13 提交后状态为待审核', run_status(run_id)['status'] == 'submitted',
              run_status(run_id))
        check('V14 待审核后出现发布与驳回入口',
              pg_appr.locator('button:has-text("审核通过并发布")').count() == 1
              and pg_appr.locator('button:has-text("驳回")').count() >= 1)

        pg_appr.locator('button:has-text("驳回")').first.click()
        pg_appr.wait_for_timeout(400)
        check('V15 驳回需填写原因', pg_appr.locator('#st-note').count() == 1)
        pg_appr.locator('.modal-foot button:has-text("确认")').click()
        pg_appr.wait_for_timeout(900)
        check('V16 未填原因时驳回被拒绝', run_status(run_id)['status'] == 'submitted',
              run_status(run_id))
        pg_appr.fill('#st-note', '缺少 11-05 停电处置说明，请补充')
        pg_appr.locator('.modal-foot button:has-text("确认")').click()
        pg_appr.wait_for_timeout(1500)
        st = run_status(run_id)
        check('V17 填写原因后驳回成功', st['status'] == 'rejected', st)
        check('V18 驳回留痕写入审核轨迹',
              q("SELECT action FROM report_approvals WHERE run_id=? AND action='reject'",
                (run_id,)) != [], q(
                  "SELECT action, note FROM report_approvals WHERE run_id=?", (run_id,)))

        pg_appr.locator('button:has-text("提交审核")').click()
        pg_appr.wait_for_timeout(1500)
        pg_appr.locator('button:has-text("审核通过并发布")').click()
        pg_appr.wait_for_timeout(1800)
        st = run_status(run_id)
        check('V19 发布后状态为已发布', st['status'] == 'published', st)
        check('V20 发布写明审核人与审核时间',
              bool(st['approved_by']) and bool(st['approved_at']), st)
        check('V21 界面显示已发布与审核人',
              '已发布' in pg_appr.content() and st['approved_by'] in pg_appr.content())
        check('V22 发布后章节文字标记为已审核',
              '已审核' in pg_appr.content()
              or q("SELECT COUNT(*) n FROM report_narratives WHERE run_id=? AND status='reviewed'",
                   (run_id,))[0]['n'] > 0,
              q("SELECT status, COUNT(*) n FROM report_narratives WHERE run_id=? GROUP BY status",
                (run_id,)))
        check('V23 审核轨迹顺序完整',
              [x['action'] for x in q('SELECT action FROM report_approvals WHERE run_id=? '
                                      'ORDER BY acted_at, id', (run_id,))]
              == ['generate', 'submit', 'reject', 'submit', 'publish'],
              [x['action'] for x in q('SELECT action FROM report_approvals WHERE run_id=? '
                                      'ORDER BY acted_at, id', (run_id,))])

        # ---------- 导出 ----------
        pg_exp = open_as('exporter')
        check('V24 导出账号可见六种导出',
              all(pg_exp.locator('button:has-text("%s")' % t).count() >= 1 for t in
                  ('导出 PDF', '导出 Word', '导出 Markdown', '导出 HTML', '导出指标 CSV',
                   '导出证据包')))
        downloads = {}
        for label, key in (('导出 PDF', 'pdf'), ('导出 Word', 'docx'), ('导出 Markdown', 'md'),
                           ('导出 HTML', 'html'), ('导出指标 CSV', 'csv'), ('导出证据包', 'evidence')):
            with pg_exp.expect_download(timeout=60000) as info:
                pg_exp.locator('button:has-text("%s")' % label).first.click()
            dl = info.value
            path = os.path.join(TMP_DIR, 'dl_' + key + '_' + dl.suggested_filename)
            dl.save_as(path)
            downloads[key] = path
            pg_exp.wait_for_timeout(500)
        check('V25 六种导出均触发下载', len(downloads) == 6, list(downloads))
        pdf_bytes = open(downloads['pdf'], 'rb').read()
        docx_bytes = open(downloads['docx'], 'rb').read()
        check('V25b PDF 为真实 PDF 且文件名不带状态',
              pdf_bytes[:5] == b'%PDF-' and '已发布' not in os.path.basename(downloads['pdf']),
              os.path.basename(downloads['pdf']))
        check('V25c Word 为真实 docx 且文件名不带状态',
              docx_bytes[:2] == b'PK' and '已发布' not in os.path.basename(downloads['docx']),
              os.path.basename(downloads['docx']))
        import pymupdf
        pdf_doc = pymupdf.open(stream=pdf_bytes, filetype='pdf')
        pdf_text = '\n'.join(p.get_text() for p in pdf_doc)
        pdf_meta = pdf_doc.metadata or {}
        check('V25d PDF 含七章、模板标题与页码，页脚不展示内部版本',
              all(t in pdf_text for t in titles) and '运维工作月报' in pdf_text
              and '第 1 页 / 共' in pdf_text and run_id not in pdf_text
              and '状态：已发布' not in pdf_text, pdf_text[:160])
        check('V25d2 PDF 元数据保留运行版本与发布状态',
              run_id in (pdf_meta.get('subject') or '')
              and '已发布' in (pdf_meta.get('subject') or ''), pdf_meta.get('subject'))
        from docx import Document as _Docx
        dx = _Docx(io.BytesIO(docx_bytes))
        docx_text = '\n'.join([p.text for p in dx.paragraphs] +
                              [c.text for t in dx.tables for r in t.rows for c in r.cells])
        check('V25e Word 含七章与模板标题，正文不展示内部版本',
              all(t in docx_text for t in titles) and '运维工作月报' in docx_text
              and run_id not in docx_text, docx_text[:160])
        check('V25e2 Word 元数据保留运行版本与发布状态',
              run_id in (dx.core_properties.subject or '')
              and '已发布' in (dx.core_properties.subject or ''),
              dx.core_properties.subject)
        title_runs = [r for r in dx.paragraphs[0].runs if r.text.strip()]
        check('V25e3 Word 标题使用模板深蓝色',
              bool(title_runs) and all(str(r.font.color.rgb) == '1F497D'
                                       for r in title_runs if r.font.color and r.font.color.rgb),
              [str(r.font.color.rgb) if r.font.color and r.font.color.rgb else None
               for r in title_runs])
        md = open(downloads['md'], encoding='utf-8').read()
        html = open(downloads['html'], encoding='utf-8').read()
        csvt = open(downloads['csv'], encoding='utf-8').read()
        ev = open(downloads['evidence'], encoding='utf-8').read()
        check('V26 导出文件名带月份/版本/状态',
              MONTH in downloads['md'] and run_id in downloads['md'] and '已发布' in downloads['md'],
              os.path.basename(downloads['md']))
        check('V27 Markdown 导出含运行版本与口径',
              run_id in md and 'monthly-v2' in md and '已发布' in md, md[:160])
        check('V28 HTML 导出含七章与快照说明',
              all(t in html for t in titles) and '导出未重新查询业务表' in html)
        check('V29 CSV 导出含指标表头与快照行数',
              '指标ID' in csvt and '数据状态' in csvt
              and len(csvt.strip().splitlines()) > 60, len(csvt.strip().splitlines()))
        check('V30 证据包导出含明细附表与来源记录',
              '月报证据包' in ev and '明细附表' in ev and '逐日课时表' in ev
              and ('material_usages' in ev or 'schedule_' in ev), ev[:160])
        check('V30b 正文导出含逐日课时但无逐条/地点/批次明细',
              '全月逐日课时' in md
              and all(t not in md for t in ('安装项目分布明细', '数据来源与导入批次')),
              [t for t in ('全月逐日课时', '安装项目分布明细', '数据来源与导入批次') if t in md])
        leaked = [k for k in ('license', 'License', '授权指纹', '模型名称', 'system prompt',
                              'INTERNAL_PROMPT')
                  if k in md or k in html or k in csvt or k in ev
                  or k in pdf_text or k in docx_text]
        check('V31 导出不含授权 / 模型 / 内部提示', not leaked, leaked)

        # ---------- 指标调整：申请 → 审核 → 重新生成生效 ----------
        pg_edit = open_as('editor')
        check('V32 编辑账号可见提调整入口',
              pg_edit.locator('button:has-text("对本章指标提调整")').count() == 7)
        pg_edit.locator('button:has-text("对本章指标提调整")').nth(1).click()
        pg_edit.wait_for_selector('#aj-sel', timeout=15000)
        opts = pg_edit.locator('#aj-sel option').all_inner_texts()
        check('V33 调整弹窗只列本版快照真实存在的指标维度',
              len(opts) > 0 and all(o.startswith('OPS-') or o.startswith('TCH-') or
                                    o.startswith('MAT-') or o.startswith('SPC-') or
                                    o.startswith('CLM-') or o.startswith('DQ-') for o in opts),
              opts[:4])
        check('V34 编辑账号看不到发布按钮',
              pg_edit.locator('button:has-text("提交审核")').count() == 0)

        pg_edit.fill('#aj-after', '{"count": 5}')
        pg_edit.locator('.modal-foot button:has-text("提交调整")').click()
        pg_edit.wait_for_timeout(900)
        check('V35 未填原因时调整被拦下',
              q('SELECT COUNT(*) n FROM report_adjustments')[0]['n'] == 0,
              q('SELECT COUNT(*) n FROM report_adjustments'))
        pg_edit.fill('#aj-reason', '界面录入遗漏 3 条，按台账修正')
        pg_edit.fill('#aj-basis', '11 月耗材台账')
        pg_edit.locator('.modal-foot button:has-text("提交调整")').click()
        pg_edit.wait_for_timeout(1500)
        toast = pg_edit.locator('#toast').inner_text()
        try:
            pg_edit.wait_for_selector('text=人工补充与调整', timeout=8000)
        except Exception:
            print('DEBUG 提交调整提示：', toast)
            print('DEBUG server.log：',
                  open(os.path.join(TMP_DIR, 'server.log'), 'rb').read()
                  .decode('utf-8', 'replace')[-1200:])
            raise
        adj = q('SELECT id, metric_id, review_status FROM report_adjustments ORDER BY created_at')
        check('V36 调整已提交并处于待审核',
              len(adj) == 1 and adj[0]['review_status'] == 'pending', adj)
        adj_tbl = pg_edit.locator('table.data-table', has=pg_edit.locator('th:has-text("操作")'))
        adj_row = adj_tbl.locator('tbody tr').first
        row_text = adj_row.inner_text()
        check('V37 界面以中文状态展示待审核调整且编辑账号无批准按钮',
              '待审核' in row_text and '11 月耗材台账' in row_text and 'pending' not in row_text
              and pg_edit.locator('button:has-text("批准")').count() == 0,
              row_text.replace('\n', ' | '))
        ev_pending = req_raw('/api/report/monthly/report/%s/export?format=evidence' % run_id,
                             admin)[1]
        check('V37b 证据包调整状态同样使用中文',
              '待审核' in ev_pending and 'pending' not in ev_pending, ev_pending[:200])

        pg_appr.locator('button:has-text("刷新")').first.click()
        pg_appr.wait_for_timeout(1200)
        pg_appr.locator('.tabs button:has-text("正式月报")').click()
        pg_appr.wait_for_timeout(1000)
        check('V38 审核账号可见批准 / 驳回调整',
              pg_appr.locator('button:has-text("批准")').count() >= 1)
        pg_appr.locator('button:has-text("批准")').first.click()
        pg_appr.wait_for_timeout(1500)
        adj = q('SELECT id, metric_id, review_status, reviewed_by FROM report_adjustments')
        check('V39 调整后审核状态为 approved',
              len(adj) == 1 and adj[0]['review_status'] == 'approved', adj)

        pg_maker.locator('button:has-text("生成新版月报")').first.click()
        pg_maker.wait_for_timeout(400)
        pg_maker.locator('.modal-foot button:has-text("生成新版本")').click()
        pg_maker.wait_for_timeout(3000)
        pg_maker.wait_for_selector('.card-title:has-text("正式月报 ·")', timeout=30000)
        pg_maker.wait_for_timeout(800)
        runs2 = q('SELECT id, run_no, parent_run_id FROM report_runs ORDER BY run_no')
        new_run = runs2[-1]
        check('V40 重新生成产生新版本并记录父版本',
              len(runs2) == 2 and new_run['run_no'] == 2 and new_run['parent_run_id'] == run_id,
              runs2)
        eff = q("SELECT metric_id, dimension_json, raw_value_json, effective_value_json, "
                "data_status FROM report_metrics "
                "WHERE run_id=? AND adjustment_refs_json <> '[]'", (new_run['id'],))
        applied = [r for r in eff
                   if json.loads(r['effective_value_json']) == {'count': 5}]
        check('V41 已批准调整在新生效值中体现',
              len(applied) == 1 and applied[0]['data_status'] == 'manual',
              [(r['metric_id'], r['effective_value_json'], r['data_status']) for r in eff])
        check('V42 原始值未被覆盖',
              q("SELECT COUNT(*) n FROM report_metrics WHERE run_id=? AND raw_value_json <> "
                "effective_value_json", (new_run['id'],))[0]['n'] >= 1,
              q("SELECT COUNT(*) n FROM report_metrics WHERE run_id=? AND raw_value_json <> "
                "effective_value_json", (new_run['id'],)))
        check('V43 新版本的调整表列出本版生效',
              '本版生效' in pg_maker.content() or '已生效' in pg_maker.content(),
              pg_maker.content().count('已生效'))
        check('V44 旧版本仍为已发布且快照未变',
              run_status(run_id)['status'] == 'published'
              and q('SELECT COUNT(*) n FROM report_metrics WHERE run_id=?', (run_id,))[0]['n']
              == q('SELECT COUNT(*) n FROM report_metrics WHERE run_id=?',
                   (new_run['id'],))[0]['n'] - 0,
              (run_status(run_id)['status'],
               q('SELECT COUNT(*) n FROM report_metrics WHERE run_id=?', (run_id,))[0]['n'],
               q('SELECT COUNT(*) n FROM report_metrics WHERE run_id=?',
                 (new_run['id'],))[0]['n']))

        # ---------- 月份切换与运行版本列表 ----------
        pg_maker.evaluate("Views.monthly.setMonth('2020-01')")
        pg_maker.wait_for_timeout(1200)
        check('V45 切换到无数据月份不再残留上月快照',
              run_id not in pg_maker.content().split('运行版本列表')[0][:4000]
              or '本月还没有运行版本' in pg_maker.content(),
              pg_maker.content()[:200])
        pg_maker.evaluate("Views.monthly.setMonth(%s)" % json.dumps(MONTH))
        pg_maker.wait_for_timeout(1500)
        check('V46 运行版本列表可见两个版本',
              pg_maker.locator('.data-table tr:has-text("第 ")').count() >= 2,
              pg_maker.locator('.data-table tr').count())

        # ---------- 版本回滚：显式界面操作 ----------
        pg_maker.evaluate("Views.monthly.loadReport(%s)" % json.dumps(run_id))
        pg_maker.wait_for_timeout(1500)
        check('V46a 无审核权限账号看不到回滚入口',
              pg_maker.locator('button:has-text("回滚为草稿")').count() == 0
              and pg_maker.locator('button:has-text("版本回滚")').count() == 0)
        pg_appr.evaluate("Views.monthly.setTab('report')")
        pg_appr.wait_for_timeout(600)
        pg_appr.evaluate("Views.monthly.loadReport(%s)" % json.dumps(run_id))
        pg_appr.wait_for_timeout(1500)
        check('V46b 审核账号在列表与详情页均可见回滚入口',
              pg_appr.locator('button:has-text("回滚为草稿")').count() >= 1
              and pg_appr.locator('button:has-text("版本回滚")').count() >= 1)
        check('V46c 最新已发布版本标记为当前发布',
              pg_appr.locator('span.tag:has-text("当前发布")').count() == 1)
        pg_appr.locator('button:has-text("回滚为草稿")').first.click()
        pg_appr.wait_for_timeout(500)
        check('V46d 回滚弹窗说明影响并要求原因',
              pg_appr.locator('#st-note').count() == 1
              and '退回「草稿」' in pg_appr.content())
        pg_appr.locator('.modal-foot button:has-text("确认回滚")').click()
        pg_appr.wait_for_timeout(900)
        check('V46e 未填原因时回滚被拒绝', run_status(run_id)['status'] == 'published',
              run_status(run_id))
        pg_appr.fill('#st-note', '发布后发现 11-05 停电处置漏记，回滚后重新生成')
        pg_appr.locator('.modal-foot button:has-text("确认回滚")').click()
        pg_appr.wait_for_timeout(1800)
        st = run_status(run_id)
        check('V46f 回滚后版本退回草稿并清空审核人',
              st['status'] == 'draft' and not st['approved_at'] and not st['approved_by'], st)
        acts = [x['action'] for x in q('SELECT action FROM report_approvals WHERE run_id=? '
                                       'ORDER BY acted_at, id', (run_id,))]
        check('V46g 回滚写入审核轨迹', acts and acts[-1] == 'reopen', acts)
        check('V46h 回滚后列表不再标记当前发布',
              pg_appr.locator('span.tag:has-text("当前发布")').count() == 0)

        check('V47 全流程页面无脚本错误', not errors, errors[:3])
    finally:
        for c in ctxs:
            try:
                c.close()
            except Exception:
                pass
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if playwright:
            try:
                playwright.stop()
            except Exception:
                pass
        stop_server(proc)

    print('\n%d/%d 通过' % (sum(results), len(results)))
    print('临时目录：', TMP_DIR)
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
