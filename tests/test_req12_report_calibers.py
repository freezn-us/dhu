# -*- coding: utf-8 -*-
"""12月月报三口径改造验收测试（口径①②⑧）。

口径① 巡检班次：完成且非自动补录的巡视任务数，按多媒体/机房分区
口径② 课时统计范围配置化 + 合计课时 + 分区 + 逐日表 + 峰值/日均
口径③ 系统软件更新分类：维修总数（非巡检）与更新数（该分类）

运行：.build-venv/Scripts/python.exe tests/test_req12_report_calibers.py
"""
import datetime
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
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_req12_')
sys.path.insert(0, ROOT)
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

env = os.environ.copy()
env.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')
log = open(os.path.join(TMP_DIR, 'server.log'), 'ab', buffering=0)
srv = subprocess.Popen([sys.executable, os.path.join(ROOT, 'server.py')],
                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)

results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('PASS' if cond else 'FAIL'), '-', name, ('| ' + str(detail)[:240]) if detail else '')


def api(path, data=None, token=None, method=None):
    req = urllib.request.Request(
        'http://127.0.0.1:%d%s' % (PORT, path),
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json',
                 **({'Authorization': 'Bearer ' + token} if token else {})},
        method=method or ('POST' if data is not None else 'GET'))
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def wait_up():
    for _ in range(120):
        try:
            urllib.request.urlopen('http://127.0.0.1:%d/api/health' % PORT, timeout=1)
            return True
        except Exception:
            time.sleep(0.25)
    return False


def insert_schedule(dates):
    """直接写隔离库：每天 2 间多媒体 + 1 间机房，各占若干格。"""
    con = sqlite3.connect(DB)
    slots = [{'index': i, 'start': '08:00', 'end': '08:45', 'minutes': 45} for i in range(1, 14)]
    for d in dates:
        con.execute('DELETE FROM schedule_rooms WHERE date=?', (d,))
        con.execute('DELETE FROM schedule_days WHERE date=?', (d,))
        con.execute(
            'INSERT INTO schedule_days (date,weekday,slots_json,source_name,source_sha256,imported_at,imported_by,'
            'room_count,regular_rooms,class_count,borrow_count,exam_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (d, '周一', json.dumps(slots), 'test.pdf', 'sha', '2026-12-01T10:00:00', 'admin', 3, 2, 0, 0, 0))
        # 多媒体 2 间：松1101(3格) / 松2201(2格)；机房 1 间：5号机房(4格, special=1)
        for name, building, digits, special, mask in [
            ('松1101', '一教', '1101', 0, 0b111),
            ('松2201', '二教', '2201', 0, 0b011),
            ('5号机房', '机房', '', 1, 0b1111),
        ]:
            con.execute(
                'INSERT INTO schedule_rooms (date,name,building,digits,capacity,special,class_mask,borrow_mask,exam_mask) '
                'VALUES (?,?,?,?,?,?,?,?,?)',
                (d, name, building, digits, 50, special, mask, 0, 0))
    con.commit(); con.close()


def set_state_with_scope(scope_zones):
    """通过 API 写入带 scheduleScope 的 state。"""
    code, st = api('/api/state', token=ADMIN)
    obj = dict(st)
    obj.pop('rev', None)
    obj['baseRev'] = st.get('rev', 0)   # 已有数据必须带版本号，服务端会拒绝无版本号的整份覆盖
    # 首次 state 可能为空（仅 rev），补齐服务端要求的最小结构
    obj.setdefault('tickets', [])
    obj.setdefault('patrols', [])
    obj.setdefault('assets', {'devices': []})
    obj.setdefault('settings', {})
    obj.setdefault('kb', {'articles': []})
    obj['settings']['scheduleScope'] = {'zones': scope_zones}
    code, r = api('/api/state', obj, ADMIN)
    if code != 200: print('SET_SCOPE_ERR', code, r)
    return code, r


def main():
    global ADMIN
    if not wait_up():
        print('SERVER START FAILED')
        print(open(os.path.join(TMP_DIR, 'server.log'), encoding='utf-8', errors='replace').read()[-2000:])
        return
    code, login = api('/api/login', {'name': 'admin', 'pwd': 'admin123'})
    ADMIN = login['token']
    check('login', code == 200 and bool(ADMIN))

    # ---------- 口径②：默认配置（无机房）时机房不计入 ----------
    dates = ['2026-12-01', '2026-12-02']
    insert_schedule(dates)
    set_state_with_scope([
        {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$',
         'zone': '多媒体教室', 'enabled': True, 'color': '#1677ff'}
    ])
    code, days = api('/api/schedule/days?from=2026-12-01&to=2026-12-02', token=ADMIN)
    check('days 200', code == 200, code)
    if code == 200:
        sm = days['summary']
        # 每天多媒体 3+2=5 课时，2 天=10；机房被排除
        check('默认配置机房不计入', sm.get('class_count') == 10, sm)
        check('默认无 byZone 机房', '机房' not in (sm.get('byZone') or {}), sm.get('byZone'))
        check('默认 total_count=10', sm.get('total_count') == 10, sm)
        check('默认峰值=5', sm.get('peakCount') == 5, sm)
        check('默认日均=5', sm.get('avgCount') == 5.0, sm)

    # ---------- 口径②：配置纳入机房后即时生效 ----------
    set_state_with_scope([
        {'id': 'z_media', 'name': '多媒体教室', 'match': '^松[12]\\d{3}$', 'zone': '多媒体教室', 'enabled': True, 'color': '#1677ff'},
        {'id': 'z_lab', 'name': '机房', 'match': '机房', 'zone': '机房', 'enabled': True, 'color': '#52c41a'},
    ])
    code, days2 = api('/api/schedule/days?from=2026-12-01&to=2026-12-02', token=ADMIN)
    check('days 200 again', code == 200, code)
    if code == 200:
        sm = days2['summary']
        # 每天多媒体 5 + 机房 4 = 9，2 天=18
        check('纳入机房后合计=18', sm.get('total_count') == 18, sm)
        check('byZone 含机房=8', (sm.get('byZone') or {}).get('机房', {}).get('total_count') == 8, sm.get('byZone'))
        check('byZone 多媒体=10', (sm.get('byZone') or {}).get('多媒体教室', {}).get('total_count') == 10, sm.get('byZone'))
        check('峰值=9', sm.get('peakCount') == 9, sm)
        check('日均=9', sm.get('avgCount') == 9.0, sm)
        check('逐日表有 total_count', all('total_count' in d for d in days2.get('days', [])), days2.get('days'))
        check('逐日表有 byZone', all('byZone' in d for d in days2.get('days', [])), days2.get('days')[:1])

    # ---------- 口径①：巡检班次 ----------
    con = sqlite3.connect(DB)
    con.execute('DELETE FROM patrols_mart')
    # 造数：多媒体 done 3（含1条auto）、机房 done 2、多媒体 missed 1
    rows = [
        ('P1', '2026-12-01', 'am', '一教', 'done', 0),
        ('P2', '2026-12-01', 'pm', '二教', 'done', 0),
        ('P3', '2026-12-01', 'ev', '一教', 'done', 1),   # auto 补录，不计班次
        ('P4', '2026-12-01', 'am', '机房', 'done', 0),
        ('P5', '2026-12-02', 'pm', '机房', 'done', 0),
        ('P6', '2026-12-02', 'ev', '一教', 'missed', 0),
    ]
    for pid, date, period, building, status, auto in rows:
        con.execute(
            'INSERT INTO patrols_mart (id,date,period,building,status,auto,fail_count,total_count) '
            'VALUES (?,?,?,?,?,?,0,0)', (pid, date, period, building, status, auto))
    con.commit(); con.close()
    code, pr = api('/api/report/patrol?from=2026-12-01&to=2026-12-02', token=ADMIN)
    check('patrol 200', code == 200, code)
    if code == 200:
        sh = pr.get('shifts') or {}
        # 人工完成：P1/P2(多媒体) + P4/P5(机房) = 4；auto P3 排除；missed P6 排除
        check('班次总数=4', sh.get('total') == 4, sh)
        check('多媒体班次=2', sh.get('media') == 2, sh)
        check('机房班次=2', sh.get('lab') == 2, sh)

    # ---------- 口径③：系统软件更新分类 + 维修口径 ----------
    code, st = api('/api/state', token=ADMIN)
    obj = dict(st); obj.pop('rev', None)
    obj['baseRev'] = st.get('rev', 0)   # 已有数据必须带版本号
    obj['settings'] = obj.get('settings') or {}
    obj['settings']['categories'] = [
        {'id': 'repair', 'name': '报修处理', 'color': '#1677ff', 'builtinKey': 'repair', 'enabled': True},
        {'id': 'patrol', 'name': '日常巡检', 'color': '#52c41a', 'builtinKey': 'patrol', 'enabled': True},
        {'id': 'cat_sysupdate', 'name': '系统软件更新', 'color': '#13a8a8', 'builtinKey': None, 'enabled': True},
    ]
    obj['settings']['defaultCategory'] = 'repair'
    obj['tickets'] = [
        {'no': 'T-1', 'createdAt': '2026-12-01T09:00', 'stage': '报修处理', 'status': 'closed', 'fault': '中控'},
        {'no': 'T-2', 'createdAt': '2026-12-01T10:00', 'stage': '日常巡检', 'logType': 'patrol', 'status': 'closed', 'fault': ''},
        {'no': 'T-3', 'createdAt': '2026-12-02T09:00', 'stage': '系统软件更新', 'status': 'closed', 'fault': '网络/软件'},
    ]
    api('/api/state', obj, ADMIN)
    # 等 mart 同步
    time.sleep(1.2)
    code, rs = api('/api/report/summary?from=2026-12-01&to=2026-12-02', token=ADMIN)
    check('summary 200', code == 200, code)
    if code == 200:
        # 非巡检 2 条（T-1 + T-3）；系统更新 1 条（T-3）
        check('维修总数=2（非巡检）', rs.get('repairTotal') == 2,
              {'repairTotal': rs.get('repairTotal'), 'total': rs.get('total')})
        check('系统更新数=1', rs.get('sysUpdateCount') == 1, rs.get('sysUpdateCount'))
        stage_map = dict((x.get('name') or '未标注', x) for x in (rs.get('byStage') or []))
        check('阶段统计覆盖全部阶段', set(stage_map) == {'报修处理', '日常巡检', '系统软件更新'},
              sorted(stage_map))
        check('阶段统计数量/完成正确',
              all(x.get('count') == 1 and x.get('closed') == 1 for x in stage_map.values()),
              stage_map)
        # 顶部阶段筛选只影响明细指标，不影响阶段统计本身
        code, rf = api('/api/report/summary?from=2026-12-01&to=2026-12-02&stage=' + quote('报修处理'), token=ADMIN)
        check('阶段筛选后总量=1', code == 200 and rf.get('total') == 1, rf.get('total'))
        check('阶段筛选不影响阶段统计全集', len(rf.get('byStage') or []) == 3,
              [x.get('name') for x in (rf.get('byStage') or [])])

    # ---------- 汇总 ----------
    ok = sum(results)
    print('\n结果：%d/%d 通过' % (ok, len(results)))
    srv.terminate()
    try:
        srv.wait(timeout=8)
    except Exception:
        srv.kill()
    if ok != len(results):
        sys.exit(1)


if __name__ == '__main__':
    main()
