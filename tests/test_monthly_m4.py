# -*- coding: utf-8 -*-
"""月报改造 M4/M5 验收：正式月报生成、审核发布、导出与既有 schema 兼容。

运行：.build-venv/Scripts/python.exe tests/test_monthly_m4.py
使用临时数据库、临时副本和试用授权，绝不读写生产库（生产库仅按只读方式复制一份副本）。
"""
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
import urllib.parse
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SAMPLE_DIR = r'D:\File\AI\class schudel'
P1 = os.path.join(SAMPLE_DIR, 'toroomdetail(1).pdf')   # 2026-11-01
P2 = os.path.join(SAMPLE_DIR, 'toroomdetail02.pdf')    # 2026-11-02
LEGACY_DB = os.path.join(ROOT, 'data', 'dhu_ops.db')

s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_m4_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

results = []

PERMS = {
    'viewer': ['reports'],
    'editor': ['reports', 'monthly_report_edit'],
    'maker': ['reports', 'monthly_report_generate'],
    'approver': ['reports', 'monthly_report_approve'],
    'exporter': ['reports', 'monthly_report_export'],
}


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:260]) if detail else '')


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
        resp = urllib.request.urlopen(r, timeout=120)
        return resp.getcode(), resp.read().decode('utf-8'), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace'), {}


def req_bin(path, token):
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                               headers={'Authorization': 'Bearer ' + token})
    try:
        resp = urllib.request.urlopen(r, timeout=180)
        return resp.getcode(), resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {}


def _pdf_text(data):
    import pymupdf
    d = pymupdf.open(stream=data, filetype='pdf')
    text = '\n'.join(p.get_text() for p in d)
    big = []
    for page in d:
        for blk in page.get_text('dict')['blocks']:
            for line in blk.get('lines', []):
                for sp in line['spans']:
                    if sp['size'] > 50:
                        big.append(sp['text'].strip())
    return text, big


def _docx_text(data):
    import io as _io
    from docx import Document
    d = Document(_io.BytesIO(data))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts += [c.text for c in row.cells]
    return '\n'.join(parts)


def _docx_header(data):
    import io as _io
    import zipfile
    with zipfile.ZipFile(_io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.startswith('word/header')]
        return ''.join(z.read(n).decode('utf-8') for n in names)


def _pdf_meta(data):
    import pymupdf
    return pymupdf.open(stream=data, filetype='pdf').metadata or {}


def post_files(path, files, token, extra=None):
    boundary = '----dhu' + uuid.uuid4().hex
    chunks = []
    for name, content in files:
        chunks.append(('--' + boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="files"; filename="%s"' % name)
                      .encode('utf-8'))
        chunks.append(b'Content-Type: application/pdf')
        chunks.append(b'')
        chunks.append(content)
    for key, value in (extra or {}).items():
        chunks.append(('--' + boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="%s"' % key).encode())
        chunks.append(b'')
        chunks.append(str(value).encode())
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


# ---------- 第一部分：旧库快照兼容性（只读复制，不触碰原文件） ----------

def publication_style_test():
    print('\n== 发布视图口径 ==')
    import monthly_doc as DOC
    partial = DOC._pub_period('2026-12', {'cutoff_at': '2026-12-11T21:30:40'})
    full = DOC._pub_period('2026-11', {'cutoff_at': '2026-12-12T15:19:00'})
    check('月中生成标题带截止日期',
          partial['partial'] and partial['suffix'] == '（截至12月11日）'
          and partial['date_range'] == '2026年12月1日—12月11日', partial)
    check('完整月份标题保持标准月报',
          not full['partial'] and full['suffix'] == ''
          and full['date_range'] == '2026年11月1日—11月30日', full)


def legacy_compat_test():
    print('\n== 旧库快照兼容性 ==')
    if not os.path.exists(LEGACY_DB):
        check('旧库样本存在（跳过）', True, LEGACY_DB)
        return
    stat0 = os.stat(LEGACY_DB)
    copy = os.path.join(TMP_DIR, 'legacy_copy.db')
    shutil.copy2(LEGACY_DB, copy)
    conn = sqlite3.connect(copy)
    conn.row_factory = sqlite3.Row
    import monthly_report as MR
    legacy_tables = set(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    check('旧库副本本身没有月报表', len([t for t in legacy_tables if t.startswith('report_')]) == 0,
          sorted(legacy_tables)[:6])
    added = MR.ensure_schema(conn)
    conn.commit()
    now_tables = set(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    check('ensure_schema 幂等补齐月报表与字段', len(now_tables - legacy_tables) >= 25 and added is not None,
          '新增表 %d' % len(now_tables - legacy_tables))
    MR.ensure_schema(conn)
    conn.commit()
    check('重复执行 ensure_schema 不报错', True)
    row = conn.execute('SELECT json FROM state WHERE id=1').fetchone()
    state_obj = json.loads(row['json']) if row and row['json'] else {}
    stats = MR.migrate(conn, state_obj, actor='legacy-compat')
    conn.commit()
    check('旧库迁移成功并记录缺失 mart', stats.get('caliberVersion') == MR.CALIBER_VERSION,
          stats.get('skippedMissingMart'))
    conn.close()

    conn = sqlite3.connect(copy)
    conn.row_factory = sqlite3.Row
    import monthly_generate as MG
    month = conn.execute('SELECT substr(work_date,1,7) m FROM work_records WHERE work_date IS NOT NULL '
                        'GROUP BY m ORDER BY COUNT(*) DESC LIMIT 1').fetchone()
    month = month['m'] if month else time.strftime('%Y-%m')
    doc = MG.generate_report(conn, month, 'legacy-compat', '旧库兼容性验证')
    conn.commit()
    check('旧库可直接生成正式月报', doc['run']['status'] == 'draft' and len(doc['chapters']) == 7,
          'month=%s metrics=%s' % (month, doc['metricCount']))
    check('旧库生成的对账规则全部通过', doc['stats']['rules']['failed'] == [],
          doc['stats']['rules'])
    import monthly_export as EXP
    md = EXP.render_markdown(doc)
    check('旧库导出包含运行版本与口径', doc['run']['id'] in md and 'monthly-v2' in md, md[:120])
    conn.close()
    stat1 = os.stat(LEGACY_DB)
    check('原生产库文件未被写入', (stat0.st_size, stat0.st_mtime) == (stat1.st_size, stat1.st_mtime),
          '%s -> %s' % (stat0.st_size, stat1.st_size))


# ---------- 第二部分：API 全链路 ----------

def api_flow_test():
    print('\n== 生成 / 审核 / 导出接口 ==')
    proc = start_server()
    try:
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        admin = login.get('token')
        check('管理员登录', code == 200 and bool(admin), login)

        state = {'v': 2, 'tickets': [], 'patrols': [], 'assets': {'devices': []},
                 'kb': {'articles': []},
                 'settings': {'engineers': [{'name': '张工'}, {'name': '李工'}, {'name': '王工'},
                                            {'name': '陈工'}, {'name': '刘工'}],
                              'rooms': [{'no': '1101', 'building': '一教', 'roomType': '多媒体教室'}],
                              'scheduleScope': {'zones': [
                                  {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$',
                                   'zone': '多媒体教室', 'enabled': True},
                                  {'id': 'z_lab', 'name': '机房', 'match': '机房', 'zone': '机房',
                                   'enabled': True}]}}}
        state['baseRev'] = 0
        code, r = req('/api/state', admin, state)
        check('写入基础配置', code == 200, r)

        # 登录名用 ASCII，display_name 必须取自基础配置·工程师名单
        tokens = {}
        for name, who, display in (('viewer', 'viewer', '王工'), ('editor', 'editor', '张工'),
                                   ('maker', 'maker', '陈工'), ('approver', 'approver', '李工'),
                                   ('exporter', 'exporter', '刘工')):
            code, r = req('/api/users', admin, {'name': name, 'pwd': 'Test@12345',
                                                'display_name': display, 'role': '工程师'})
            check('创建账号 ' + who, code == 200, r)
            code, r = req('/api/users/%s/permissions' % name, admin,
                          {'permissions': PERMS[who]}, 'PUT')
            check('设置权限 ' + who, code == 200, r)
            code, r = req('/api/login', data={'name': name, 'pwd': 'Test@12345'})
            tokens[who] = r.get('token')
            check('登录 ' + who, code == 200 and bool(tokens[who]), r)

        # 权限分离
        code, r = req('/api/report/monthly/generate', tokens['viewer'], {'month': '2026-11'})
        check('只读账号不能生成月报', code == 403, r)
        code, r = req('/api/report/monthly/generate', tokens['editor'], {'month': '2026-11'})
        check('录入账号不能生成月报', code == 403, r)

        # 未迁移即生成：应给出阻塞项而不是空表
        code, r = req('/api/report/monthly/generate', tokens['maker'], {'month': '2026-11'})
        empty = (r.get('report') or {})
        check('未迁移也可生成并标记历史数据未回填',
              code == 200 and any(b['issue_type'] == '历史数据未回填'
                                  for b in empty.get('quality', {}).get('blockers', [])),
              (code, [b['issue_type'] for b in empty.get('quality', {}).get('blockers', [])]))
        unmig_run = (empty.get('run') or {}).get('id')
        code, r = req('/api/report/monthly/report/%s/status' % unmig_run, admin,
                      {'action': 'submit'})
        check('空数据版本可以提交', code == 200 and r['run']['status'] == 'submitted', r)
        code, r = req('/api/report/monthly/report/%s/status' % unmig_run, admin,
                      {'action': 'publish'})
        check('存在阻塞项时禁止发布', code == 400 and r.get('blockers'), (code, r.get('error')))

        # 迁移 + 排课导入
        code, r = req('/api/report/monthly/migrate', admin, {})
        check('执行数据迁移', code == 200, r)
        have_pdf = os.path.exists(P1) and os.path.exists(P2)
        if have_pdf:
            with open(P1, 'rb') as f:
                c1 = f.read()
            with open(P2, 'rb') as f:
                c2 = f.read()
            code, r = post_files('/api/schedule/import',
                                 [('toroomdetail(1).pdf', c1), ('toroomdetail02.pdf', c2)], admin)
            check('导入两天排课样本', code == 200 and len(r.get('imported') or []) == 2, (code, r))
        else:
            print('SKIP：排课样本 PDF 不存在，改用直接写入规范化表')
            con = sqlite3.connect(DB)
            for d, name in (('2026-11-01', '多媒体教室1101'), ('2026-11-02', '多媒体教室1102')):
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

        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '9号电池', 'usage_date': '2026-11-03', 'unit': '节',
                       'quantity_type': 'exact', 'quantity_exact': 168, 'basis': '值班记录'})
        mat_id = (r.get('record') or {}).get('id')
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'material_usages', 'id': mat_id, 'action': 'confirm'})
        check('耗材记录已确认并进入证据采集范围',
              code == 200 and r['record']['status'] == 'confirmed', r)
        code, r = req('/api/report/monthly/manual/assets', admin,
                      {'asset_name': '功放', 'asset_category': '功放',
                       'replacement_date': '2026-11-05', 'quantity': 1, 'unit': '台',
                       'basis': '更换工单', 'room': '1101', 'building': '一教'})
        asset_id = (r.get('record') or {}).get('id')
        code, r = req('/api/report/monthly/manual/events', admin,
                      {'event_type': 'exam_support', 'title': '期中考试保障',
                       'start_date': '2026-11-08', 'end_date': '2026-11-09', 'basis': '考试通知',
                       'sessions': [{'session_date': '2026-11-08', 'session_label': '上午场'},
                                    {'session_date': '2026-11-09', 'session_label': '下午场'}],
                       'items': [{'item_type': 'device', 'item_name': '投影灯泡', 'quantity': 6,
                                  'unit': '只'}]})
        code, r = req('/api/report/monthly/review', admin,
                      {'target': 'asset_replacements', 'id': asset_id, 'action': 'confirm'})
        check('关键设备更换已确认', code == 200 and r['record']['status'] == 'confirmed', r)

        code, r = req('/api/report/monthly/generate', tokens['maker'],
                      {'month': '2026-11', 'note': 'M4 验收'})
        doc = r.get('report') or {}
        run_id = (doc.get('run') or {}).get('id')
        check('迁移后生成成功', code == 200 and bool(run_id) and doc.get('status') == 'draft',
              (code, doc.get('stats')))
        check('七章齐全', len(doc.get('chapters') or []) == 7,
              [c['title'] for c in doc.get('chapters', [])])
        check('指标快照与证据已落库',
              doc['stats']['metrics'] > 60 and doc['stats']['evidence'] > 0, doc['stats'])
        check('对账规则全部通过', doc['stats']['rules']['failed'] == [], doc['stats']['rules'])
        check('章节文字均带指标引用',
              all(n.get('citations') for ch in doc['chapters'] for n in ch['narratives']),
              [(ch['key'], [len(n.get('citations') or []) for n in ch['narratives']])
               for ch in doc['chapters']])
        check('生成版本记录口径/模板/公式',
              doc['caliberVersion'] == 'monthly-v2' and doc['formulaVersion'] == 'monthly-formula-v1',
              doc.get('caliberVersion'))
        ch2 = [c for c in doc['chapters'] if c['key'] == 'ch2'][0]
        titles = [t['title'] for t in ch2['tables']]
        check('第二章输出核心指标表与区域汇总表',
              any('核心指标' in t for t in titles) and any('区域汇总' in t for t in titles), titles)
        ch4 = [c for c in doc['chapters'] if c['key'] == 'ch4'][0]
        blob4 = json.dumps(ch4, ensure_ascii=False)
        check('典型问题标注待人工确认', '待人工确认' in blob4 or not any(
            t['title'].startswith('典型问题') for t in ch4['tables']), blob4[:200])
        check('导出与文档不含授权/模型信息',
              all(k not in blob4 for k in ('license', '授权指纹', 'secret')) and
              'model_name' not in json.dumps(doc['run'], ensure_ascii=False), '')

        # 正文保留全月汇总与逐日课时，逐条/逐地点/批次/稽核明细不进正文
        all_titles = [t['title'] for ch in doc['chapters'] for t in ch['tables']]
        detail_titles = ('典型问题候选（教室级）', '耗材明细', '安装项目分布明细',
                         '数据来源与导入批次', '缺失、重复、未分类与冲突', '对账结果',
                         '人工补充与调整', '区域明细表')
        leaked_detail = [t for t in all_titles if t in detail_titles]
        check('正文不含逐条/逐地点/批次与稽核明细表', not leaked_detail, leaked_detail)
        check('第三章正文包含全月逐日课时表', '全月逐日课时' in all_titles, all_titles)
        ch7 = [c for c in doc['chapters'] if c['key'] == 'ch7'][0]
        check('第七章改为统计说明', ch7['title'].endswith('统计说明')
              and any(t['title'] == '数据质量汇总' for t in ch7['tables']), ch7['title'])
        pub_blob = json.dumps(doc.get('publication') or {}, ensure_ascii=False)
        check('正文采用模板标题且关键设备显示具体名称',
              '运维工作月报' in pub_blob and '功放1台' in pub_blob
              and '音频设备 1（1 台）' not in pub_blob, pub_blob[:200])
        check('正文给出构成与占比统计',
              any('占比' in ' '.join(t['columns']) for ch in doc['chapters'] for t in ch['tables']),
              all_titles)

        # 缺失日期不按 0 计（明细在证据包）
        code, d2 = req('/api/report/monthly/report/%s' % run_id, tokens['viewer'])
        check('只读账号可读取月报文档', code == 200, code)
        code, ev_body, _ = req_raw('/api/report/monthly/report/%s/export?format=evidence' % run_id,
                                   tokens['exporter'])
        check('证据包含明细附表',
              code == 200 and '明细附表' in ev_body and '逐日课时表' in ev_body
              and '典型问题候选（教室级）' in ev_body and '对账结果' in ev_body,
              (code, len(ev_body), ev_body[:200]))
        daily_lines = [ln for ln in ev_body.splitlines() if ln.startswith('| 2026-11-')]
        zero_missing = [ln for ln in daily_lines
                        if not ln.startswith('| 2026-11-01 |') and not ln.startswith('| 2026-11-02 |')
                        and '| 0 |' in ln]
        check('未导入日期显示为「—」而不是 0', bool(daily_lines) and not zero_missing,
              daily_lines[:3] if daily_lines else 'no daily rows')

        # 人工调整
        code, r = req('/api/report/monthly/report/%s/adjustments' % run_id, tokens['editor'],
                      {'metric_id': 'MAT-004', 'dimension': {'scope': 'global', 'unit': 'ALL'},
                       'adjustment_mode': 'replace',
                       'after_value': {'events': 3, 'byUnit': {'台': 3},
                                       'overlapInstallItem': 0, 'pending': 0},
                       'reason': '现场盘点补充 2 台', 'basis': '资产盘点表 11 月版',
                       'formula': '1（已确认）+ 2（盘点补充）'})
        adj_id = (r.get('record') or {}).get('id')
        check('新增指标调整并保留原值',
              code == 200 and r['record']['review_status'] == 'pending'
              and json.loads(r['record']['before_json']) is not None, r)
        code, r = req('/api/report/monthly/report/%s/adjustments' % run_id, admin,
                      {'metric_id': 'OPS-001', 'dimension': {'site_type': 'zzz'},
                       'adjustment_mode': 'replace', 'after_value': {'days': 1}, 'reason': 'x'})
        check('不存在的指标维度被拒绝', code == 400, r)
        code, r = req('/api/report/monthly/report/%s/adjustments' % run_id, admin,
                      {'metric_id': 'MAT-004', 'dimension': {'scope': 'global', 'unit': 'ALL'},
                       'adjustment_mode': 'replace', 'after_value': {'events': 9},
                       'reason': '重复调整'})
        check('已人工调整的指标不能重复调整', code == 400, r)
        code, r = req('/api/report/monthly/adjustment/%s/review' % adj_id, tokens['editor'],
                      {'action': 'confirm'})
        check('编辑账号不能审核调整', code == 403, r)
        code, r = req('/api/report/monthly/adjustment/%s/review' % adj_id, admin,
                      {'action': 'reject'})
        check('驳回调整必须填写原因', code == 400, r)
        code, r = req('/api/report/monthly/adjustment/%s/review' % adj_id, admin,
                      {'action': 'confirm', 'note': '同意'})
        check('调整审核通过', code == 200 and r['record']['review_status'] == 'approved', r)

        code, r = req('/api/report/monthly/generate', admin, {'month': '2026-11'})
        doc2 = r.get('report') or {}
        run2 = (doc2.get('run') or {}).get('id')
        check('重新生成形成新版本并链接父版本',
              doc2['run']['run_no'] == doc['run']['run_no'] + 1
              and doc2['run']['parent_run_id'] == run_id, doc2.get('run'))
        con = sqlite3.connect(DB)
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT * FROM report_metrics WHERE run_id=? AND metric_id='MAT-004' "
                          "AND dimension_json=?",
                          (run2, json.dumps({'scope': 'global', 'unit': 'ALL'},
                                            ensure_ascii=False, sort_keys=True))).fetchone()
        con.close()
        eff = json.loads(row['effective_value_json'])
        check('已批准调整在新版本生效', eff.get('events') == 3
              and row['data_status'] == 'manual' and json.loads(row['adjustment_refs_json']) == [adj_id],
              dict(row))
        check('调整不覆盖原始值', json.loads(row['raw_value_json']) is not None
              and json.loads(row['raw_value_json']).get('events') != 3, row['raw_value_json'])
        dq6 = doc2.get('adjustments') or []
        check('第七章列出人工补充与调整', len(dq6) >= 1, len(dq6))

        # 提交 → 发布 → 导出
        code, r = req('/api/report/monthly/report/%s/publish' % run2, admin, {})
        check('未提交不能直接发布（路由不暴露该动作）', code in (400, 404, 405), code)
        code, r = req('/api/report/monthly/report/%s/status' % run2, tokens['editor'],
                      {'action': 'submit'})
        check('编辑账号不能提交审核', code == 403, r)
        code, r = req('/api/report/monthly/report/%s/status' % run2, admin, {'action': 'submit'})
        check('提交审核', code == 200 and r['run']['status'] == 'submitted', r)
        code, r = req('/api/report/monthly/report/%s/status' % run2, admin, {'action': 'publish'})
        check('无阻塞项时发布成功', code == 200 and r['run']['status'] == 'published', (code, r))
        check('发布写入审核人与时间',
              r['run']['approved_by'] == 'admin' and bool(r['run']['approved_at']), r['run'])
        con = sqlite3.connect(DB)
        nar_status = [x[0] for x in con.execute(
            'SELECT status FROM report_narratives WHERE run_id=?', (run2,))]
        approvals = [x[0] for x in con.execute(
            'SELECT action FROM report_approvals WHERE run_id=? ORDER BY acted_at', (run2,))]
        con.close()
        check('发布后章节文字标记为已审核', set(nar_status) == {'reviewed'}, nar_status)
        check('审核轨迹完整', approvals == ['generate', 'submit', 'publish'], approvals)

        for fmt, needle in (('md', '已发布'), ('html', '已发布'), ('csv', 'monthly-formula-v1')):
            code, body, headers = req_raw('/api/report/monthly/report/%s/export?format=%s'
                                          % (run2, fmt), tokens['exporter'])
            cd = headers.get('Content-Disposition', '')
            check('%s 导出可用且带运行版本信息' % fmt,
                  code == 200 and needle in body and run2 in body and 'monthly-v2' in body,
                  (code, len(body), cd[:80]))
            check('%s 导出不含授权/模型/内部提示' % fmt,
                  all(k not in body for k in ('license', 'License', '模型名称', 'system prompt',
                                              'INTERNAL_PROMPT')), '')
        code, body, headers = req_raw('/api/report/monthly/report/%s/export?format=evidence'
                                      % run2, tokens['exporter'])
        check('证据包导出列出来源记录',
              code == 200 and '月报证据包' in body and 'material_usages' in body
              and 'schedule_coverage' in body, (code, len(body), body[:200]))
        code, doc2 = req('/api/report/monthly/report/%s' % run2, tokens['exporter'])
        ch_titles = [c['title'] for c in (doc2.get('report') or {}).get('chapters', [])]
        leak_keys = ('license', 'License', '模型名称', 'system prompt', 'INTERNAL_PROMPT')

        code, pdf_pub, _ = req_bin('/api/report/monthly/report/%s/export?format=pdf' % run2,
                                   tokens['exporter'])
        check('PDF 导出可用', code == 200 and pdf_pub[:5] == b'%PDF-', (code, len(pdf_pub)))
        ptext, big = _pdf_text(pdf_pub)
        pmeta = _pdf_meta(pdf_pub)
        miss_titles = [t for t in ch_titles if t not in ptext]
        check('PDF 含七章、模板标题与页码，页脚不展示内部版本',
              not miss_titles and '运维工作月报' in ptext and '第 1 页 / 共' in ptext
              and run2 not in ptext and '状态：已发布' not in ptext,
              {'缺章节': miss_titles, '标题': '运维工作月报' in ptext,
               '页码': '第 1 页 / 共' in ptext, '正文含版本': run2 in ptext})
        check('PDF 元数据保留运行版本与发布状态',
              run2 in (pmeta.get('subject') or '') and '已发布' in (pmeta.get('subject') or ''),
              pmeta.get('subject'))
        check('已发布 PDF 不带草稿水印', big == [], big)
        check('PDF 不含授权/模型/内部提示',
              not any(k in ptext for k in leak_keys), '')

        code, dx_pub, _ = req_bin('/api/report/monthly/report/%s/export?format=docx' % run2,
                                  tokens['exporter'])
        check('Word 导出可用', code == 200 and dx_pub[:2] == b'PK', (code, len(dx_pub)))
        dtext = _docx_text(dx_pub)
        import io as _io
        from docx import Document as _Docx
        dx = _Docx(_io.BytesIO(dx_pub))
        check('Word 含七章、模板标题，正文不展示内部版本',
              all(t in dtext for t in ch_titles) and '运维工作月报' in dtext
              and run2 not in dtext, dtext[:200])
        check('Word 元数据保留运行版本与发布状态',
              run2 in (dx.core_properties.subject or '')
              and '已发布' in (dx.core_properties.subject or ''),
              dx.core_properties.subject)
        title_runs = [r for r in dx.paragraphs[0].runs if r.text.strip()]
        check('Word 标题使用模板深蓝色',
              bool(title_runs) and all(str(r.font.color.rgb) == '1F497D'
                                       for r in title_runs if r.font.color and r.font.color.rgb),
              [str(r.font.color.rgb) if r.font.color and r.font.color.rgb else None
               for r in title_runs])
        first_table = dx.tables[0]
        from docx.oxml.ns import qn
        shd = first_table.rows[2].cells[0]._tc.tcPr.find(qn('w:shd'))
        check('Word 表格恢复模板隔行浅蓝底纹',
              shd is not None and shd.get(qn('w:fill')) == 'EEF3F8',
              shd.get(qn('w:fill')) if shd is not None else None)
        check('Word 不含授权/模型/内部提示',
              not any(k in dtext for k in leak_keys), '')
        check('已发布 Word 不带草稿水印',
              'PowerPlusWaterMarkObject' not in _docx_header(dx_pub), '')

        code, body, _ = req_raw('/api/report/monthly/report/%s/export?format=xlsx' % run2,
                                tokens['exporter'])
        check('未知导出格式被拒绝', code == 400, code)
        code, r = req('/api/report/monthly/report/%s/status' % run2, admin,
                      {'action': 'reopen', 'note': '需要补充'})
        check('已发布版本可退回草稿', code == 200 and r['run']['status'] == 'draft', r)

        code, pdf_draft, _ = req_bin('/api/report/monthly/report/%s/export?format=pdf' % run2,
                                     tokens['exporter'])
        _, big = _pdf_text(pdf_draft)
        check('未发布 PDF 打草稿水印', code == 200 and '草稿' in big, big)
        code, dx_draft, _ = req_bin('/api/report/monthly/report/%s/export?format=docx' % run2,
                                    tokens['exporter'])
        hdr = _docx_header(dx_draft)
        check('未发布 Word 打草稿水印',
              code == 200 and 'PowerPlusWaterMarkObject' in hdr and '草稿' in hdr, hdr[:120])
        code, r = req('/api/report/monthly/report/RRNOPE/status', admin, {'action': 'submit'})
        check('不存在的运行版本返回 404', code == 404, r)

        # 幂等：同月重复生成只追加新版本，不修改旧版本快照
        con = sqlite3.connect(DB)
        before = con.execute('SELECT COUNT(*) FROM report_metrics WHERE run_id=?',
                             (run2,)).fetchone()[0]
        con.close()
        code, r = req('/api/report/monthly/generate', admin, {'month': '2026-11'})
        run3 = (r.get('report') or {}).get('run', {}).get('id')
        con = sqlite3.connect(DB)
        after = con.execute('SELECT COUNT(*) FROM report_metrics WHERE run_id=?', (run2,)).fetchone()[0]
        same = con.execute('SELECT COUNT(*) FROM report_metrics WHERE run_id=?', (run3,)).fetchone()[0]
        con.close()
        check('旧版本快照不被修改且新版本指标数一致',
              before == after and same == before, (before, after, same))
    finally:
        stop_server(proc)


def main():
    publication_style_test()
    legacy_compat_test()
    api_flow_test()
    print('\n结果：%d/%d 通过' % (sum(results), len(results)))
    if not all(results):
        print('失败项索引：', [i + 1 for i, v in enumerate(results) if not v])
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
