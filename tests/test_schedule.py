# -*- coding: utf-8 -*-
"""排课查询：解析器 + 导入/查询接口回归。

运行：python tests/test_schedule.py
样本缺失时解析器用例跳过，接口用例仍会用样例 PDF（若存在）。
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
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import schedule_parser  # noqa: E402

SAMPLE_DIR = r'D:\File\AI\class schudel'
P1 = os.path.join(SAMPLE_DIR, 'toroomdetail(1).pdf')
P2 = os.path.join(SAMPLE_DIR, 'toroomdetail02.pdf')
P3 = os.path.join(SAMPLE_DIR, 'toroomdetail.pdf')
results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)) if detail else '')


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def parser_checks():
    if not (os.path.exists(P1) and os.path.exists(P2)):
        print('SKIP parser checks: sample PDFs not found')
        return
    a = schedule_parser.parse_schedule_pdf(P1)
    check('11-01 date', a['date'] == '2026-11-01', a['date'])
    check('11-01 weekday', a['weekday'] == '周日', a['weekday'])
    check('11-01 13 slots', len(a['slots']) == 13, len(a['slots']))
    check('11-01 slot span', a['slots'][0]['start'] == '08:15' and a['slots'][-1]['end'] == '21:20',
          (a['slots'][0]['start'], a['slots'][-1]['end']))
    check('11-01 rooms', a['summary']['rooms'] == 160, a['summary'])
    check('11-01 borrow count', a['summary']['borrow_count'] == 132, a['summary'])
    check('11-01 total minutes', a['summary']['total_minutes'] == 5940, a['summary'])
    check('11-01 no class', a['summary']['class_count'] == 0, a['summary'])
    check('11-01 special rooms', a['summary']['special_rooms'] == 4, a['summary'])
    check('11-01 sha256', len(a['source_sha256']) == 64, a['source_sha256'][:12])
    b = schedule_parser.parse_schedule_pdf(P2)
    check('11-02 date', b['date'] == '2026-11-02', b['date'])
    check('11-02 class count', b['summary']['class_count'] == 675, b['summary'])
    check('11-02 borrow count', b['summary']['borrow_count'] == 20, b['summary'])
    check('11-02 class minutes', b['summary']['class_minutes'] == 30375, b['summary'])
    check('11-02 borrow minutes', b['summary']['borrow_minutes'] == 900, b['summary'])
    check('11-02 total minutes', b['summary']['total_minutes'] == 31275, b['summary'])
    check('11-02 regular/building', all(r['building'] in ('一教', '二教', '其他') for r in b['rooms']))
    # 考试类型：在样例 PDF 的空单元格上覆盖一个「考」字，确认解析器能识别
    try:
        import pymupdf
        target = next(r for r in b['rooms'] if not r['special'] and not r['slots'][0])
        doc = pymupdf.open(P2)
        page = doc[0]
        rect = page.search_for(target['name'])[0]
        col = page.search_for('8:15')[0]
        page.insert_text((col.x0 + 4, (rect.y0 + rect.y1) / 2 + 3), '考',
                         fontname='china-s', fontsize=9, color=(1, 0, 0))
        tmp = os.path.join(tempfile.gettempdir(), 'dhu_exam_%s.pdf' % uuid.uuid4().hex[:8])
        doc.save(tmp)
        doc.close()
        e = schedule_parser.parse_schedule_pdf(tmp)
        er = next(r for r in e['rooms'] if r['name'] == target['name'])
        check('exam count', e['summary']['exam_count'] == 1, e['summary'])
        check('exam slot', er['slots'][0] == 'exam', er['slots'][:3])
        check('exam minutes', e['summary']['exam_minutes'] == 45, e['summary'])
        os.remove(tmp)
    except Exception as ex:
        check('exam parsing', False, repr(ex))
    if os.path.exists(P3):
        c = schedule_parser.parse_schedule_pdf(P3)
        check('11-11 date', c['date'] == '2026-11-11', c['date'])
        check('11-11 two pages merged', c['page_count'] == 2, c['page_count'])
        check('11-11 rooms', c['summary']['rooms'] == 69, c['summary'])
        check('11-11 class count', c['summary']['class_count'] == 389, c['summary'])


def start_server(port, db, log):
    # 授权随临时数据库隔离，避免项目目录中的旧授权/签名影响接口回归。
    lic = os.environ.get('DHU_OPS_TEST_LICENSE')
    if lic:
        shutil.copyfile(lic, os.path.join(os.path.dirname(db), 'license.json'))
    else:
        __import__('license_key')._make_trial(os.path.dirname(db))
    env = os.environ.copy()
    env['DHU_OPS_PORT'] = str(port)
    env['DHU_OPS_DB'] = db
    env['DHU_OPS_HOST'] = '127.0.0.1'
    env['DHU_OPS_INITIAL_ADMIN_PWD'] = 'admin123'
    out = open(log, 'wb')
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                            cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d/api/health' % port, timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError('server did not start')


def req(path, token=None, data=None, method=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path), data=body,
                               headers={'Content-Type': 'application/json',
                                        **({'Authorization': 'Bearer ' + token} if token else {})},
                               method=method)
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        raw, code = resp.read(), resp.getcode()
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    try:
        payload = json.loads(raw.decode('utf-8'))
    except Exception:
        payload = raw
    return code, payload


def post_files(path, files, token, extra=None):
    boundary = '----dhu' + uuid.uuid4().hex
    chunks = []
    for name, content in files:
        chunks.append(('--' + boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="files"; filename="%s"' % name).encode('utf-8'))
        chunks.append(b'Content-Type: application/pdf')
        chunks.append(b'')
        chunks.append(content)
    for key, value in (extra or {}).items():
        chunks.append(('--' + boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="%s"' % key).encode())
        chunks.append(b'')
        chunks.append(str(value).encode())
    chunks.append(('--' + boundary + '--').encode())
    body = b'\r\n'.join(chunks)
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path), data=body, method='POST')
    r.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    r.add_header('Authorization', 'Bearer ' + token)
    try:
        resp = urllib.request.urlopen(r, timeout=60)
        raw, code = resp.read(), resp.getcode()
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    return code, json.loads(raw.decode('utf-8'))


def api_checks():
    code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
    check('login', code == 200 and login.get('token'), code)
    token = login['token']
    index_html = urllib.request.urlopen('http://127.0.0.1:%d/' % PORT, timeout=3).read().decode('utf-8')
    check('index injects build cache buster', '__BUILD__' not in index_html and 'views-reports.js?v=' in index_html and 'APP_BUILD_STAMP' in index_html, index_html[:220])
    idx2 = urllib.request.urlopen('http://127.0.0.1:%d/index.html' % PORT, timeout=3).read().decode('utf-8')
    check('index.html injects build cache buster', '__BUILD__' not in idx2 and 'views-reports.js?v=' in idx2, idx2[:220])
    lic_page = urllib.request.urlopen('http://127.0.0.1:%d/license' % PORT, timeout=3).read().decode('utf-8')
    check('license page served', '授权信息' in lic_page and '/api/license' in lic_page, len(lic_page))
    lic_local = json.load(urllib.request.urlopen('http://127.0.0.1:%d/api/license' % PORT, timeout=3))
    check('local license shows machine', bool(lic_local.get('machine')) and not lic_local.get('masked'), lic_local.get('state'))
    check('state requires auth', req('/api/state')[0] == 401)
    with open(P1, 'rb') as f:
        c1 = f.read()
    with open(P2, 'rb') as f:
        c2 = f.read()
    files = [('toroomdetail(1).pdf', c1), ('toroomdetail02.pdf', c2)]
    code, pv = post_files('/api/schedule/preview', files, token)
    check('preview 200', code == 200, code)
    check('preview two files', len(pv.get('files', [])) == 2, pv)
    check('preview 11-02 675', pv['files'][1]['summary']['class_count'] == 675, pv['files'][1].get('summary'))
    code, imp = post_files('/api/schedule/import', files, token)
    check('import 200', code == 200 and len(imp.get('imported') or []) == 2, (code, imp))
    code, days = req('/api/schedule/days?from=2026-11-01&to=2026-11-30', token)
    check('days 200/2', code == 200 and len(days.get('days', [])) == 2, days)
    check('days 11-01 borrow count', days['days'][0]['borrow_count'] == 132, days['days'][0])
    check('days 11-02 class count', days['days'][1]['class_count'] == 675, days['days'][1])
    check('days total minutes', days['summary']['total_minutes'] == 37215, days['summary'])
    check('days used rooms', 0 < days['summary']['used_rooms'] <= 160, days.get('summary'))
    code, day = req('/api/schedule/day?date=2026-11-02', token)
    check('day 200/160', code == 200 and len(day.get('rooms', [])) == 160, code)
    check('day slots 13', len(day.get('slots', [])) == 13, len(day.get('slots', [])))
    check('day summary', day['summary']['class_count'] == 675, day.get('summary'))
    check('day class minutes', day['summary']['class_minutes'] == 30375, day.get('summary'))
    check('day borrow minutes', day['summary']['borrow_minutes'] == 900, day.get('summary'))
    check('day total minutes', day['summary']['total_minutes'] == 31275, day.get('summary'))
    code, nf = req('/api/schedule/day?date=2026-11-03', token)
    check('not imported 404', code == 404 and nf.get('not_imported') is True, (code, nf))
    code, rep = post_files('/api/schedule/import', files, token)
    check('duplicate import 409', code == 409, (code, rep))
    code, rep = post_files('/api/schedule/import', files, token, {'replace': '1'})
    check('replace import 200', code == 200 and rep.get('replaced'), (code, rep))
    r = urllib.request.Request('http://127.0.0.1:%d/api/schedule/source?date=2026-11-02' % PORT)
    r.add_header('Authorization', 'Bearer ' + token)
    with urllib.request.urlopen(r, timeout=20) as resp:
        check('source pdf', resp.read(5) == b'%PDF-', resp.headers.get('Content-Type'))
    code, dele = req('/api/schedule/day?date=2026-11-01', token, method='DELETE')
    check('delete 200', code == 200, (code, dele))
    check('deleted 404', req('/api/schedule/day?date=2026-11-01', token)[0] == 404)
    summary_checks(DB_PATH, token)


def summary_checks(db_path, token):
    """用临时库覆盖教室并集、特殊行、考试、缺失日期与分钟兜底。"""
    slots = [
        {'start': '08:00', 'end': '08:50', 'minutes': 50},
        {'start': '09:00', 'end': '09:40', 'minutes': 40},
        {'start': '10:00', 'end': '10:45'},
    ]
    conn = sqlite3.connect(db_path)
    for date, weekday in [('2026-12-01', '周二'), ('2026-12-03', '周四')]:
        conn.execute(
            'INSERT INTO schedule_days (date, weekday, slots_json, source_name, source_sha256, '
            'imported_at, imported_by, room_count, regular_rooms, class_count, borrow_count, exam_count) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (date, weekday, json.dumps(slots), 'synthetic.pdf', '0' * 64,
             '2026-12-01T00:00:00', 'test', 3, 1, 999, 999, 999))
    rooms = [
        ('2026-12-01', '松1101', '一教', '1101', 0, 0b011, 0, 0),
        ('2026-12-01', '松1102', '一教', '1102', 0, 0, 0b010, 0),
        ('2026-12-01', '体育馆', '其他', '', 1, 0b111, 0b111, 0b111),
        ('2026-12-03', '松1102', '一教', '1102', 0, 0, 0, 0b100),
        ('2026-12-03', '松2201', '二教', '2201', 0, 0, 0, 0),
        ('2026-12-03', '体育馆', '其他', '', 1, 0b111, 0b111, 0),
    ]
    for date, name, building, digits, special, cm, bm, em in rooms:
        conn.execute(
            'INSERT INTO schedule_rooms (date, name, building, digits, capacity, special, '
            'class_mask, borrow_mask, exam_mask) VALUES (?,?,?,?,?,?,?,?,?)',
            (date, name, building, digits, 100, special, cm, bm, em))
    conn.commit()
    conn.close()
    meta_conn = sqlite3.connect(db_path)
    first_imported_date, last_imported_date, total_imported_days = meta_conn.execute(
        'SELECT MIN(date), MAX(date), COUNT(*) FROM schedule_days').fetchone()
    meta_conn.close()

    code, result = req('/api/schedule/days?from=2026-12-01&to=2026-12-03', token)
    summary = result.get('summary') or {}
    check('range summary 200/2 imported days', code == 200 and len(result.get('days') or []) == 2, result)
    check('range selected/imported days inclusive', summary.get('selected_days') == 3 and summary.get('imported_days') == 2, summary)
    check('available rooms use range union not daily max', summary.get('available_rooms') == 3, summary)
    check('used rooms include exam and exclude special', summary.get('used_rooms') == 2, summary)
    check('usage rate one decimal', summary.get('usage_rate') == 66.7, summary)
    check('continuous slots count as two class periods', summary.get('class_count') == 2, summary)
    check('special rows excluded from all period counts', summary.get('borrow_count') == 1 and summary.get('exam_count') == 1, summary)
    check('actual minutes and missing minutes fallback', summary.get('class_minutes') == 90 and summary.get('borrow_minutes') == 40 and summary.get('exam_minutes') == 45, summary)
    check('total minutes include class borrow exam', summary.get('total_minutes') == 175, summary)
    check('non-empty summary exposes imported coverage', summary.get('total_imported_days') == total_imported_days and summary.get('first_imported_date') == first_imported_date and summary.get('last_imported_date') == last_imported_date, summary)
    check('non-empty range nearest date is first imported in range', summary.get('nearest_imported_date') == result['days'][0]['date'], summary)
    day1 = result['days'][0]
    check('day rows share range metric definitions', day1.get('available_rooms') == 2 and day1.get('used_rooms') == 2 and day1.get('usage_rate') == 100.0, day1)
    check('old stored counts are recomputed', day1.get('class_count') == 2 and day1.get('borrow_count') == 1 and day1.get('exam_count') == 0, day1)

    code, day = req('/api/schedule/day?date=2026-12-01', token)
    check('single day shares recomputed summary', code == 200 and day['summary']['class_count'] == 2 and day['summary']['total_minutes'] == 130, day.get('summary'))
    check('single day regular/special room counts', day['summary']['regular_rooms'] == 2 and day['summary']['special_rooms'] == 1, day.get('summary'))
    code, one_day = req('/api/schedule/days?from=2026-12-01&to=2026-12-01', token)
    check('same range day and days endpoints agree', one_day['summary']['class_minutes'] == day['summary']['class_minutes'] and one_day['summary']['total_minutes'] == day['summary']['total_minutes'], one_day.get('summary'))
    code, end_day = req('/api/schedule/days?from=2026-12-03&to=2026-12-03', token)
    check('to date is inclusive', end_day['summary']['imported_days'] == 1 and end_day['summary']['exam_count'] == 1, end_day.get('summary'))
    code, empty = req('/api/schedule/days?from=2026-12-10&to=2026-12-11', token)
    check('empty range has no imported data and null rate', empty['summary']['imported_days'] == 0 and empty['summary']['selected_days'] == 2 and empty['summary']['usage_rate'] is None, empty.get('summary'))
    check('empty range still exposes imported coverage', empty['summary'].get('total_imported_days') == total_imported_days and empty['summary'].get('first_imported_date') == first_imported_date and empty['summary'].get('last_imported_date') == last_imported_date, empty.get('summary'))
    check('empty range nearest date prefers latest imported before range', empty['summary'].get('nearest_imported_date') == last_imported_date, empty.get('summary'))
    pdf_checks(summary)


def pdf_checks(summary):
    import report_pdf
    blob = report_pdf.build_report_pdf({
        'tx': '2026-12-01 至 2026-12-03', 'days': 3, 'kpi': {},
        'types': [], 'buildings': [], 'rooms': [], 'statuses': [], 'trend': [],
        'engineers': [], 'schedule': summary,
    })
    check('PDF with schedule generated', blob.startswith(b'%PDF-') and len(blob) > 3000, len(blob))
    try:
        import pymupdf
        doc = pymupdf.open(stream=blob, filetype='pdf')
        text = ''.join(page.get_text() for page in doc)
        doc.close()
        check('PDF contains schedule chapter', '排课使用统计' in text, text[-500:])
        check('PDF contains schedule metrics', '66.7%' in text and '175' in text, text[-500:])
    except Exception as ex:
        check('PDF schedule text readable', False, repr(ex))


PORT = free_port()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_sched_')
DB_PATH = os.path.join(TMP_DIR, 'dhu_ops.db')
proc = None
try:
    proc = start_server(PORT, DB_PATH, os.path.join(TMP_DIR, 'server.log'))
    if os.path.exists(P1) and os.path.exists(P2):
        parser_checks()
        api_checks()
    else:
        parser_checks()
        print('SKIP sample PDF checks: sample PDFs not found')
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        check('login for synthetic checks', code == 200 and login.get('token'), code)
        summary_checks(DB_PATH, login['token'])
finally:
    if proc:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    shutil.rmtree(TMP_DIR, ignore_errors=True)

ok = sum(1 for x in results if x)
print('\n%d/%d passed' % (ok, len(results)))
sys.exit(0 if ok == len(results) else 1)

