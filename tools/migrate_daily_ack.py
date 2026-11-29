# -*- coding: utf-8 -*-
"""历史 waiting 记录迁移到「未解决 / 待跟进」新状态，并补初始处置流水。

默认 dry-run，只打印将要变更的内容，不写任何数据。
本轮开发采用「读取层兼容」策略，生产库无需执行本脚本即可正常工作。

用法：
  python tools/migrate_daily_ack.py --db <副本路径>                 # dry-run（默认）
  python tools/migrate_daily_ack.py --db <副本路径> --apply         # 落库（会先自动备份）
  python tools/migrate_daily_ack.py --db <副本路径> --rollback      # 清除 migrated 流水并还原状态

注意：--apply 必须在服务停止时执行，执行后重启服务让 mart 表回填。
"""
import argparse
import datetime
import json
import os
import shutil
import sqlite3
import sys
import time

DEFAULT_DB = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'),
                          'DHU-Ops', 'dhu_ops.db')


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
    created = str(t.get('createdAt') or '')[:19]
    date = str(t.get('date') or created[:10] or time.strftime('%Y-%m-%d'))
    result = t.get('result') or ''
    return {
        'seq': 1, 'at': created or (date + 'T00:00:00'), 'date': date,
        'byUser': t.get('createdBy') or '', 'byName': t.get('assignee') or '',
        'assignee': t.get('assignee') or '', 'helpers': t.get('helpers') or '',
        'result': result or 'follow',
        'action': t.get('action') or '', 'detail': t.get('detail') or '',
        'parts': t.get('parts') or '',
        'followUpDate': t.get('followUpDate') or '',
        'followUpPlan': t.get('followUpPlan') or t.get('remark') or '',
        'fromStatus': 'waiting', 'toStatus': '',
        'type': 'handling', 'migrated': True,
    }


def migrate(obj):
    changed = []
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict) or t.get('status') != 'waiting':
            continue
        old_status = t.get('status')
        result = t.get('result') or ''
        new_status = 'unfixed' if result == 'unfixed' else 'follow'
        t['status'] = new_status
        t['currentResult'] = result or 'follow'
        t['locked'] = False
        t['solved'] = False
        t['closedAt'] = ''
        created = str(t.get('createdAt') or '')[:10] or time.strftime('%Y-%m-%d')
        if new_status == 'unfixed' and not t.get('unfixedSince'):
            t['unfixedSince'] = created
        if new_status == 'follow':
            t.setdefault('followUpDate', '')
            t.setdefault('followUpPlan', t.get('remark') or '')
        t['lastHandledAt'] = t.get('resolvedAt') or t.get('createdAt') or ''
        t['lastHandledBy'] = t.get('assignee') or ''
        hist = t.get('handlingRecords')
        if not isinstance(hist, list):
            hist = []
            t['handlingRecords'] = hist
        if not hist:
            rec = initial_record(t)
            rec['toStatus'] = new_status
            hist.append(rec)
            t['handlingSeq'] = 1
        changed.append((t.get('no'), old_status, new_status, len(hist)))
    return changed


def rollback(obj):
    restored = []
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict):
            continue
        hist = t.get('handlingRecords') or []
        kept = [r for r in hist if not (isinstance(r, dict) and r.get('migrated'))]
        if len(kept) != len(hist) or t.get('status') in ('unfixed', 'follow'):
            t['status'] = 'waiting'
            t['handlingRecords'] = kept
            t['handlingSeq'] = len(kept)
            t.pop('currentResult', None)
            t.pop('locked', None)
            t.pop('unfixedSince', None)
            restored.append(t.get('no'))
    return restored


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--rollback', action='store_true')
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return 2
    conn = sqlite3.connect(args.db)
    obj, rev = read_state(conn)
    if obj is None:
        print('state 为空或无法解析，无需迁移')
        conn.close()
        return 0
    tickets = obj.get('tickets') or []
    print('数据库      :', args.db)
    print('迁移前条数  :', len(tickets), ' state.rev =', rev)
    waiting = [t for t in tickets if isinstance(t, dict) and t.get('status') == 'waiting']
    print('waiting 条数:', len(waiting))
    print('其中未解决  :', sum(1 for t in waiting if t.get('result') == 'unfixed'))
    print('其中待跟进  :', sum(1 for t in waiting if t.get('result') != 'unfixed'))

    if args.rollback:
        restored = rollback(obj)
        print('\n[rollback] 将还原 %d 条，清除 migrated 流水' % len(restored))
        action = 'rollback'
    else:
        changed = migrate(obj)
        print('\n[迁移明细] 共 %d 条：' % len(changed))
        for no, old, new, n in changed[:20]:
            print('  %-22s %s → %s（流水 %d 条）' % (no, old, new, n))
        if len(changed) > 20:
            print('  …等共 %d 条' % len(changed))
        action = 'apply'

    after = obj.get('tickets') or []
    print('\n对账：迁移前后工单数 %d → %d（必须相等）' % (len(tickets), len(after)))
    if len(tickets) != len(after):
        print('对账失败，已中止')
        conn.close()
        return 1
    print('对账：waiting 残留 %d 条' %
          sum(1 for t in after if isinstance(t, dict) and t.get('status') == 'waiting'))

    if not (args.apply or args.rollback):
        print('\n[dry-run] 未写入任何数据。确认无误后加 --apply 才会落库。')
        conn.close()
        return 0

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = args.db + '.bak-' + stamp
    conn.close()
    shutil.copy2(args.db, backup)
    print('\n已备份：', backup)

    conn = sqlite3.connect(args.db)
    try:
        conn.execute('BEGIN IMMEDIATE')
        cur = conn.execute('UPDATE state SET json=?, updated_at=?, rev=rev+1 '
                           'WHERE id=1 AND rev=?',
                           (json.dumps(obj, ensure_ascii=False),
                            time.strftime('%Y-%m-%dT%H:%M:%S'), rev))
        if cur.rowcount != 1:
            conn.rollback()
            print('写入失败：state 版本已变化，请重新执行')
            return 1
        conn.commit()
    finally:
        conn.close()
    print('[%s] 完成，state.rev %d → %d' % (action, rev, rev + 1))
    if action == 'apply':
        print('请重启服务让 mart 表回填，并执行全量回归。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
