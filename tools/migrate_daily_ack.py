# -*- coding: utf-8 -*-
"""历史状态迁移（B13）：状态归一化 + 初始处置流水 + 当前态字段 + 配件明细回填。

改造点对应《修订实施排期与逐文件改动清单_四需求_v1.1》§3.8：
  M2  waiting + result='unfixed' → unfixed；其余 → follow
  M3′ 为有 action / assignee 但无 handlingRecords 的历史记录补 migrated=true 流水
       （带 byUser/byName/byDisplayName/bound/nextAssignee/partsItems 新身份字段）
  M4′ 补 currentResult / lastHandledAt / lastHandledBy / locked / unfixedSince；**不写 assignee**
  M7  按 state 里已有的 partsItems 回填 part_usage_mart；历史 parts 自由文本**不解析**
  M-D 对账报告：条数、assignee 逐条比对、字段完整率、明细行数、不可自动恢复清单
  M-E 默认 dry-run、--apply 显式、--rollback 可用

用法：
  python tools/migrate_daily_ack.py --db <副本路径>                      # dry-run（默认，只读）
  python tools/migrate_daily_ack.py --db <副本路径> --apply              # 落库（自动备份）
  python tools/migrate_daily_ack.py --db <副本路径> --rollback           # 清 migrated 流水并还原
  python tools/migrate_daily_ack.py --db <副本路径> --json-report <路径>  # 额外输出对账 JSON

⚠️ --apply 必须在服务停止时执行；执行后重启服务做冒烟。回滚优先直接还原 M0 备份。
"""
import argparse
import copy
import datetime
import json
import os
import shutil
import sqlite3
import sys
import time

DEFAULT_DB = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'),
                          'DHU-Ops', 'dhu_ops.db')

PART_USAGE_MART_COLS = (
    'id', 'ticket_no', 'part_name', 'qty', 'unit', 'custom',
    'date', 'room', 'building', 'assignee', 'fault', 'stage', 'updated_at')
PU_DDL = ('CREATE TABLE IF NOT EXISTS part_usage_mart ('
          'id TEXT PRIMARY KEY, ticket_no TEXT, part_name TEXT, qty INTEGER, unit TEXT, '
          'custom INTEGER NOT NULL DEFAULT 0, date TEXT, room TEXT, building TEXT, '
          'assignee TEXT, fault TEXT, stage TEXT, updated_at TEXT)')
PU_IDX = (
    'CREATE INDEX IF NOT EXISTS idx_pum_name ON part_usage_mart(part_name)',
    'CREATE INDEX IF NOT EXISTS idx_pum_date ON part_usage_mart(date)',
    'CREATE INDEX IF NOT EXISTS idx_pum_room ON part_usage_mart(room)',
)
META_DDL = ('CREATE TABLE IF NOT EXISTS state_meta ('
            'key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)')

# 现场错误留下的文本痕迹：脚本不会自动改写，需人工知悉（不可自动恢复清单）
SCAR_TOKENS = ('不在当日待确认清单', '确认失败', 'DATE_MISMATCH', 'NOT_IN_CARRY')


def _now():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _safe_int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def read_state(conn):
    row = conn.execute('SELECT json, rev FROM state WHERE id=1').fetchone()
    if not row:
        return None, 0
    try:
        obj = json.loads(row[0])
        return (obj if isinstance(obj, dict) else None), row[1]
    except (ValueError, TypeError):
        return None, row[1]


def initial_record(t):
    """M3′：一条历史记录的首轮处置流水，身份字段按 B9 双轨模型生成。"""
    created = str(t.get('createdAt') or '')[:19]
    date = str(t.get('date') or created[:10] or time.strftime('%Y-%m-%d'))
    owner = str(t.get('assignee') or '')
    items = t.get('partsItems')
    return {
        'seq': 1, 'at': created or (date + 'T00:00:00'), 'date': date,
        # 历史记录无法追溯登录账号，byUser 留空，绝不伪造
        'byUser': '', 'byName': owner, 'byDisplayName': owner, 'bound': False,
        # B9 兼容键语义为「后续责任人 / 改派」，初始流水不带值
        'nextAssignee': '', 'assignee': '', 'helpers': t.get('helpers') or '',
        'result': t.get('result') or 'follow',
        'action': t.get('action') or '', 'detail': t.get('detail') or '',
        # 已有结构化明细就原样留痕；历史自由文本 parts 不解析
        'parts': t.get('parts') or '',
        'partsItems': copy.deepcopy(items) if isinstance(items, list) else [],
        'followUpDate': t.get('followUpDate') or '',
        'followUpPlan': t.get('followUpPlan') or t.get('remark') or '',
        'fromStatus': str(t.get('status') or ''), 'toStatus': str(t.get('status') or ''),
        'type': 'handling', 'migrated': True,
    }


def parts_rows(obj, now):
    """M7：与 server.py mart_sync() 完全同口径；只认 partsItems，不解析文本。"""
    rows = []
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict):
            continue
        items = t.get('partsItems')
        if not isinstance(items, list):
            continue
        no = str(t.get('no') or '')
        for idx, p in enumerate(items[:20], 1):
            if not isinstance(p, dict):
                continue
            rows.append((
                '%s#%d' % (no, idx), no,
                str(p.get('name') or ''), _safe_int(p.get('qty')),
                str(p.get('unit') or ''), 1 if p.get('custom') else 0,
                str(t.get('createdAt') or '')[:10], t.get('room') or '',
                t.get('building') or '', t.get('assignee') or '',
                t.get('fault') or '', t.get('stage') or '', now,
            ))
    return rows


def _scar_text(t):
    parts = []
    for r in (t.get('timeline') or []):
        if isinstance(r, dict):
            parts.append(str(r.get('text') or ''))
    for r in (t.get('handlingRecords') or []):
        if isinstance(r, dict):
            parts.append(str(r.get('action') or ''))
    return '\n'.join(parts)


def migrate(obj):
    """返回迁移明细报告；只改结构化字段，绝不写 t['assignee']。"""
    tickets = obj.get('tickets') or []
    rep = {
        'statusChanges': [], 'addedInitialRecords': [], 'filledCurrentFields': [],
        'unrecoverable': [], 'assigneeDiff': [], 'ticketCount': len(tickets),
    }
    before_assignee = dict(
        (str(t.get('no') or ''), t.get('assignee'))
        for t in tickets if isinstance(t, dict))

    for t in tickets:
        if not isinstance(t, dict):
            continue
        no = str(t.get('no') or '')
        old_status = str(t.get('status') or '')
        result = t.get('result') or ''

        # ---- M2：waiting 状态归一化 ----
        if old_status == 'waiting':
            new_status = 'unfixed' if result == 'unfixed' else 'follow'
            t['status'] = new_status
            rep['statusChanges'].append((no, old_status, new_status))
            t['solved'] = False
            t['closedAt'] = ''
        else:
            new_status = old_status

        # ---- M4′：当前态字段（仅三态记录；已结案 locked 状态不动）----
        if new_status in ('unfixed', 'follow'):
            created = str(t.get('createdAt') or '')[:10] or time.strftime('%Y-%m-%d')
            t.setdefault('currentResult', result or new_status)
            t.setdefault('lastHandledAt', t.get('resolvedAt') or t.get('createdAt') or '')
            t.setdefault('lastHandledBy', t.get('assignee') or '')
            if 'locked' not in t:
                t['locked'] = False
            if new_status == 'unfixed' and not t.get('unfixedSince'):
                t['unfixedSince'] = created
            if new_status == 'follow':
                t.setdefault('followUpDate', '')
                t.setdefault('followUpPlan', t.get('remark') or '')
            rep['filledCurrentFields'].append(no)

        # ---- M3′：补初始处置流水 ----
        hist = t.get('handlingRecords')
        if not isinstance(hist, list):
            hist = []
            t['handlingRecords'] = hist
        if not hist and (t.get('action') or t.get('assignee')):
            rec = initial_record(t)
            rec['fromStatus'] = old_status
            rec['toStatus'] = new_status
            hist.append(rec)
            t['handlingSeq'] = 1
            rep['addedInitialRecords'].append(no)

        # ---- M-D：不可自动恢复清单 ----
        if any(tok in _scar_text(t) for tok in SCAR_TOKENS):
            rep['unrecoverable'].append(no)

    after_assignee = dict(
        (str(t.get('no') or ''), t.get('assignee'))
        for t in tickets if isinstance(t, dict))
    rep['assigneeDiff'] = [
        (no, before_assignee.get(no), after_assignee.get(no))
        for no in before_assignee if before_assignee.get(no) != after_assignee.get(no)
    ]
    rep['beforeAssignee'] = before_assignee
    return rep


def rollback(obj):
    """只还原带 migrated 流水的记录；迁移后新产生的记录一律不动。"""
    restored = []
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict):
            continue
        hist = t.get('handlingRecords') or []
        if not any(isinstance(r, dict) and r.get('migrated') for r in hist):
            continue
        kept = [r for r in hist if not (isinstance(r, dict) and r.get('migrated'))]
        t['handlingRecords'] = kept
        t['handlingSeq'] = len(kept)
        t['status'] = 'waiting'
        for k in ('currentResult', 'lastHandledAt', 'lastHandledBy', 'locked',
                  'unfixedSince', 'followUpDate', 'followUpPlan'):
            t.pop(k, None)
        restored.append(str(t.get('no') or ''))
    return restored


def reconcile(before, after, rep, conn=None, applied=False):
    """M6 对账：零差异才允许进 M7。返回 [(名称, 是否通过, 明细)]。"""
    bt, at = before.get('tickets') or [], after.get('tickets') or []
    checks = []
    checks.append(('工单条数一致', len(bt) == len(at), '%d → %d' % (len(bt), len(at))))
    checks.append(('assignee 逐条一致', not rep['assigneeDiff'],
                   rep['assigneeDiff'][:5] if rep['assigneeDiff'] else '零差异'))
    residual = sum(1 for t in at if isinstance(t, dict) and t.get('status') == 'waiting')
    checks.append(('waiting 残留为 0', residual == 0, residual))
    miss = [str(t.get('no') or '') for t in at if isinstance(t, dict)
            and t.get('status') in ('unfixed', 'follow')
            and any(k not in t for k in ('currentResult', 'lastHandledAt',
                                         'lastHandledBy', 'locked'))]
    checks.append(('当前态字段完整率 100%', not miss, miss[:5] if miss else '100%'))
    expected = len(parts_rows(after, _now()))
    if applied and conn is not None:
        try:
            actual = conn.execute('SELECT COUNT(*) FROM part_usage_mart').fetchone()[0]
        except sqlite3.Error:
            actual = -1
        checks.append(('part_usage_mart 行数 = partsItems 总数', actual == expected,
                       '表 %d / 预期 %d' % (actual, expected)))
    else:
        checks.append(('part_usage_mart 预计回填行数（apply 后复核）', True,
                       '预期 %d 行' % expected))
    over = [str(t.get('no') or '') for t in at if isinstance(t, dict)
            and sum(1 for r in (t.get('handlingRecords') or [])
                    if isinstance(r, dict) and r.get('migrated')) > 1]
    added = set(rep['addedInitialRecords'])
    missing = [str(t.get('no') or '') for t in at if isinstance(t, dict)
               and str(t.get('no') or '') in added
               and not any(isinstance(r, dict) and r.get('migrated')
                           for r in (t.get('handlingRecords') or []))]
    checks.append(('初始流水补齐（每条恰 1 条 migrated）', not over and not missing,
                   ('重复 %s / 缺失 %s' % (over[:3], missing[:3])) if (over or missing)
                   else '%d 条记录补流水' % len(rep['addedInitialRecords'])))
    checks.append(('不可自动恢复清单（人工知悉，不计入失败）', True,
                   rep['unrecoverable'] or '无'))
    return checks


def print_report(args, rev, before_obj, after_obj, rep, checks, mode):
    tickets_before = before_obj.get('tickets') or []
    waiting = [t for t in tickets_before
               if isinstance(t, dict) and t.get('status') == 'waiting']
    print('=' * 68)
    print('迁移对账报告 · %s' % mode)
    print('=' * 68)
    print('数据库      :', args.db)
    print('state.rev   :', rev)
    print('迁移前条数  :', len(tickets_before))
    print('waiting 条数:', len(waiting),
          '（未解决 %d / 待跟进 %d）' % (
              sum(1 for t in waiting if t.get('result') == 'unfixed'),
              sum(1 for t in waiting if t.get('result') != 'unfixed')))
    print('\n[M2] 状态归一化 %d 条：' % len(rep['statusChanges']))
    for no, old, new in rep['statusChanges'][:20]:
        print('  %-22s %s → %s' % (no, old, new))
    if len(rep['statusChanges']) > 20:
        print('  …等共 %d 条' % len(rep['statusChanges']))
    print('[M3′] 补初始处置流水 %d 条（新身份字段齐全）' % len(rep['addedInitialRecords']))
    print('[M4′] 补当前态字段 %d 条（assignee 未写入）' % len(rep['filledCurrentFields']))
    print('[M7] part_usage_mart 预计写入 %d 行（历史 parts 文本不解析）'
          % len(parts_rows(after_obj, _now())))
    print('[M-D] 不可自动恢复清单：%s' % (rep['unrecoverable'] or '无'))
    print('\n[M6] 对账：')
    for name, ok, detail in checks:
        print('  %-4s %-42s %s' % ('OK' if ok else 'FAIL', name, detail))
    return all(ok for _, ok, _ in checks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--rollback', action='store_true')
    ap.add_argument('--json-report', default='')
    args = ap.parse_args()

    if args.apply and args.rollback:
        print('--apply 与 --rollback 不能同时使用')
        return 2
    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return 2

    conn = sqlite3.connect(args.db)
    obj, rev = read_state(conn)
    if obj is None:
        print('state 为空或无法解析，无需迁移')
        conn.close()
        return 0
    before_obj = copy.deepcopy(obj)

    if args.rollback:
        restored = rollback(obj)
        rep = {'statusChanges': [], 'addedInitialRecords': [],
               'filledCurrentFields': [], 'unrecoverable': [], 'assigneeDiff': [],
               'ticketCount': len(obj.get('tickets') or []),
               'beforeAssignee': {}}
        mode = 'ROLLBACK'
        print('[rollback] 将还原 %d 条，清除 migrated 流水' % len(restored))
    else:
        rep = migrate(obj)
        mode = 'APPLY' if args.apply else 'DRY-RUN'

    checks = reconcile(before_obj, obj, rep, conn=None, applied=False)
    ok = print_report(args, rev, before_obj, obj, rep, checks, mode)

    if args.json_report:
        payload = {
            'mode': mode, 'db': args.db, 'rev': rev, 'passed': ok,
            'ticketCount': rep['ticketCount'],
            'statusChanges': rep['statusChanges'],
            'addedInitialRecords': rep['addedInitialRecords'],
            'filledCurrentFields': rep['filledCurrentFields'],
            'unrecoverable': rep['unrecoverable'],
            'assigneeDiff': rep['assigneeDiff'],
            'expectedPartRows': len(parts_rows(obj, _now())),
            'checks': [{'name': n, 'ok': bool(o), 'detail': str(d)} for n, o, d in checks],
        }
        with open(args.json_report, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print('\n对账 JSON：', args.json_report)

    if not ok:
        print('\n对账未通过，已中止（未写入任何数据）')
        conn.close()
        return 1

    if not (args.apply or args.rollback):
        print('\n[dry-run] 未写入任何数据。确认无误后加 --apply 才会落库。')
        conn.close()
        return 0

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = args.db + '.bak-' + stamp
    conn.close()
    shutil.copy2(args.db, backup)
    print('\n已备份：', backup)

    now = _now()
    rows = parts_rows(obj, now)
    conn = sqlite3.connect(args.db)
    try:
        conn.execute('BEGIN IMMEDIATE')
        cur = conn.execute('UPDATE state SET json=?, updated_at=?, rev=rev+1 '
                           'WHERE id=1 AND rev=?',
                           (json.dumps(obj, ensure_ascii=False), now, rev))
        if cur.rowcount != 1:
            conn.rollback()
            print('写入失败：state 版本已变化，请重新执行')
            return 1
        if not args.rollback:
            # M7：明细表与 state 同一事务，口径与 mart_sync 一致
            conn.execute(PU_DDL)
            conn.execute(META_DDL)
            for idx_sql in PU_IDX:
                conn.execute(idx_sql)
            conn.execute('DELETE FROM part_usage_mart')
            placeholders = ','.join('?' for _ in PART_USAGE_MART_COLS)
            conn.executemany(
                'INSERT INTO part_usage_mart (%s) VALUES (%s)'
                % (','.join(PART_USAGE_MART_COLS), placeholders), rows)
            conn.execute('INSERT OR REPLACE INTO state_meta VALUES (?,?,?)',
                         ('mart_synced_at', now, now))
        conn.commit()
    finally:
        conn.close()

    final_checks, final_ok = None, True
    if args.apply:
        conn2 = sqlite3.connect(args.db)
        final_checks = reconcile(before_obj, obj, rep, conn=conn2, applied=True)
        final_ok = all(o for _, o, _ in final_checks)
        print('\n[落库后复核]')
        for name, o, detail in final_checks:
            print('  %-4s %-42s %s' % ('OK' if o else 'FAIL', name, detail))
        conn2.close()

    print('[%s] 完成，state.rev %d → %d' % (mode.lower(), rev, rev + 1))
    if args.apply:
        print('请重启服务并执行冒烟 7/7。')
    return 0 if final_ok else 1


if __name__ == '__main__':
    sys.exit(main())
