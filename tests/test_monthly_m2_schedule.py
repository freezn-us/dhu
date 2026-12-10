# -*- coding: utf-8 -*-
"""月报改造 M2 验收：排课导入血缘（批次、覆盖、站点判定、时段占用、解析问题）。

运行：.build-venv/Scripts/python.exe tests/test_monthly_m2_schedule.py
样本 PDF 缺失时整份跳过；使用临时数据库和试用授权，不触碰生产库。
"""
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
import schedule_parser  # noqa: E402

SAMPLE_DIR = r'D:\File\AI\class schudel'
P1 = os.path.join(SAMPLE_DIR, 'toroomdetail(1).pdf')   # 2026-11-01
P2 = os.path.join(SAMPLE_DIR, 'toroomdetail02.pdf')    # 2026-11-02

s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_m2_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:300]) if detail else '')


def req(path, token=None, data=None, method=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path), data=body,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method)
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except Exception:
            return e.code, {}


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
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT, path),
                               data=b'\r\n'.join(chunks), method='POST')
    r.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    r.add_header('Authorization', 'Bearer ' + token)
    try:
        resp = urllib.request.urlopen(r, timeout=120)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode('utf-8'))


def start_server():
    log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                            cwd=ROOT, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            return proc
        except Exception:
            time.sleep(0.25)
    return proc


def stop_server(proc):
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main():
    if not (os.path.exists(P1) and os.path.exists(P2)):
        print('SKIP：样本 PDF 不存在（%s）' % SAMPLE_DIR)
        return

    proc = start_server()
    try:
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        token = login.get('token')
        check('登录成功', code == 200 and bool(token), login)

        # 预置覆盖状态：11-01 为缺失、11-02 为人工确认「无课」，验证导入后的状态流转
        con = sqlite3.connect(DB)
        con.execute('DELETE FROM schedule_coverage')
        con.execute("INSERT INTO schedule_coverage (date, expected, status, source_type, note) "
                    "VALUES ('2026-11-01', 1, 'missing', 'calendar', '预置缺失')")
        con.execute("INSERT INTO schedule_coverage (date, expected, status, source_type, confirmed_by) "
                    "VALUES ('2026-11-02', 1, 'confirmed_empty', 'manual', '业务确认')")
        state = {'v': 1, 'tickets': [], 'patrols': [], 'assets': {'devices': []},
                 'kb': {'articles': []},
                 'settings': {'scheduleScope': {'zones': [
                     {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$',
                      'zone': '多媒体教室', 'enabled': True},
                     {'id': 'z_lab', 'name': '机房', 'match': '机房', 'zone': '机房',
                      'enabled': True},
                 ]}}}
        con.execute('INSERT OR REPLACE INTO state (id, json, updated_at, rev) VALUES (1,?,?,0)',
                    (json.dumps(state, ensure_ascii=False), '2026-11-01T00:00:00'))
        con.commit()
        con.close()

        with open(P1, 'rb') as f:
            c1 = f.read()
        with open(P2, 'rb') as f:
            c2 = f.read()
        files = [('toroomdetail(1).pdf', c1), ('toroomdetail02.pdf', c2)]
        code, imp = post_files('/api/schedule/import', files, token)
        check('导入返回 200', code == 200 and len(imp.get('imported') or []) == 2, (code, imp))
        lineage = imp.get('lineage') or {}
        check('导入响应带出血缘批次与解析器版本',
              bool(lineage.get('batchId')) and lineage.get('parserVersion') == schedule_parser.PARSER_VERSION,
              lineage)
        check('规范化落库未报错', imp.get('lineageError') is None, imp.get('lineageError'))

        con = sqlite3.connect(DB)
        con.row_factory = sqlite3.Row

        def q(sql, args=()):
            return con.execute(sql, args).fetchall()

        cov = dict((r['date'], r['status']) for r in q('SELECT date, status FROM schedule_coverage'))
        check('原缺失日期导入后转为已导入', cov.get('2026-11-01') == 'imported', cov)
        check('人工确认「无课」的日期被数据覆盖并留痕',
              cov.get('2026-11-02') == 'imported' and
              q("SELECT COUNT(*) FROM schedule_parse_issues WHERE date='2026-11-02' "
                "AND issue_type='人工确认被覆盖'")[0][0] == 1,
              q("SELECT issue_type, detail FROM schedule_parse_issues WHERE date='2026-11-02'"))

        days = {r['date']: r for r in q('SELECT date, parser_version, coverage_status, quality_status '
                                        'FROM schedule_days')}
        check('排课表写入解析器版本与覆盖状态',
              all(d['parser_version'] == schedule_parser.PARSER_VERSION
                  and d['coverage_status'] == 'imported' for d in days.values()), days)

        occ = q('SELECT COUNT(*) FROM schedule_slot_occupancy')[0][0]
        check('时段占用已落库', occ > 0, occ)
        cls = dict((r['room_class'], r['c']) for r in q(
            'SELECT room_class, COUNT(*) AS c FROM schedule_rooms GROUP BY room_class'))
        check('课时范围内的教室判为多媒体区域',
              q("SELECT COUNT(*) FROM schedule_rooms WHERE site_type='media'")[0][0] > 0, cls)
        check('松字头教室不再停留在未判定',
              q("SELECT COUNT(*) FROM schedule_rooms WHERE room_class='unknown' "
                "AND name LIKE '松%'")[0][0] == 0, cls)
        check('版式行不产生课时占用',
              q("SELECT COUNT(*) FROM schedule_slot_occupancy o JOIN schedule_rooms r "
                "ON o.date=r.date AND o.room_name=r.name WHERE r.room_class='layout'")[0][0] == 0)

        batch = q('SELECT id, source_type, parser_version, row_count, status FROM import_batches '
                  'WHERE id=?', (lineage.get('batchId'),))
        check('导入批次登记完整',
              len(batch) == 1 and batch[0]['source_type'] == 'pdf'
              and batch[0]['parser_version'] == schedule_parser.PARSER_VERSION
              and batch[0]['row_count'] == 2, [dict(r) for r in batch])
        check('行级血缘已记录',
              q('SELECT COUNT(*) FROM import_rows WHERE batch_id=?', (lineage.get('batchId'),))[0][0] == 2)

        # 重复导入：派生数据按日重建，不产生重复占用
        code, imp2 = post_files('/api/schedule/import', files, token, extra={'replace': '1'})
        check('覆盖导入返回 200', code == 200, (code, imp2))
        occ2 = q('SELECT COUNT(*) FROM schedule_slot_occupancy')[0][0]
        check('重复导入不产生重复占用', occ2 == occ, (occ, occ2))
        check('重复导入后覆盖状态仍为已导入',
              dict((r['date'], r['status']) for r in q('SELECT date, status FROM schedule_coverage'))
              .get('2026-11-01') == 'imported')
        con.close()

        code, m = req('/api/report/monthly?month=2026-11', token)
        sch = (m.get('readiness') or {}).get('schedule') or {}
        check('月报概览按自然月给出预期与缺失',
              code == 200 and sch.get('expectedDays') == 30 and sch.get('importedDays') == 2
              and sch.get('missingDays') == 28, sch)
    finally:
        stop_server(proc)

    bad = [i for i, ok in enumerate(results) if not ok]
    print('\n%d/%d 通过' % (len(results) - len(bad), len(results)))
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
