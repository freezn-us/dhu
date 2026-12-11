# -*- coding: utf-8 -*-
"""月报工作台前端验收：菜单入口、完整性概览、待审核队列、人工录入与权限分离。

运行：.build-venv/Scripts/python.exe tests/test_monthly_m3_ui.py
使用临时数据库和试用授权，不触碰生产库、生产授权和任何生产凭据。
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

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

s = socket.socket(); s.bind(('127.0.0.1', 0)); PORT = s.getsockname()[1]; s.close()
TMP_DIR = tempfile.mkdtemp(prefix='dhu_monthly_ui_')
__import__('license_key')._make_trial(TMP_DIR)
DB = os.path.join(TMP_DIR, 'dhu_ops.db')

ENV = os.environ.copy()
ENV.update(DHU_OPS_PORT=str(PORT), DHU_OPS_DB=DB,
           DHU_OPS_INITIAL_ADMIN_PWD='admin123', DHU_OPS_HOST='127.0.0.1')

TODAY = datetime.date.today()
MONTH = TODAY.strftime('%Y-%m')
D1 = MONTH + '-05'
D2 = MONTH + '-06'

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
        method=method or ('POST' if data is not None else 'GET'))
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        return resp.getcode(), json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except Exception:
            return e.code, {}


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


def status_of(table, row_id):
    con = sqlite3.connect(DB)
    try:
        row = con.execute('SELECT status FROM %s WHERE id=?' % table, (row_id,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


MIG_KEY = 'monthly_backfill_v2'


def meta_of(key):
    con = sqlite3.connect(DB)
    try:
        row = con.execute('SELECT value FROM state_meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def main():
    proc = start_server()
    try:
        code, login = req('/api/login', data={'name': 'admin', 'pwd': 'admin123'})
        admin = login.get('token')
        check('管理员登录', code == 200 and bool(admin), login)

        state = {'v': 2, 'tickets': [], 'patrols': [], 'assets': {'devices': []},
                 'kb': {'articles': []},
                 'settings': {'engineers': [{'name': n} for n in
                                             ('editor', 'approver', 'viewer', 'noreports')],
                              'rooms': [{'no': '1101', 'building': '一教', 'roomType': '多媒体教室'}]}}
        state['baseRev'] = 0
        code, r = req('/api/state', admin, state)
        check('写入基础配置', code == 200, r)

        tokens = {}
        for name, perms in (('editor', ['reports', 'monthly_report_edit']),
                            ('approver', ['reports', 'monthly_report_approve']),
                            ('viewer', ['reports']),
                            ('noreports', ['dashboard'])):
            code, r = req('/api/users', admin, {'name': name, 'pwd': 'Test@12345',
                                                'display_name': name, 'role': '工程师'})
            check('创建用户 ' + name, code == 200, r)
            code, r = req('/api/users/%s/permissions' % name, admin, {'permissions': perms}, 'PUT')
            check('设置权限 ' + name, code == 200, r)
            code, r = req('/api/login', data={'name': name, 'pwd': 'Test@12345'})
            tokens[name] = r.get('token')
            check('登录 ' + name, code == 200 and bool(tokens[name]), r)

        # ---------- 造待审核数据 ----------
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '9号电池', 'usage_date': D1, 'unit': '节',
                       'quantity_type': 'exact', 'quantity_exact': 168, 'basis': '值班记录'})
        mat_ok = (r.get('record') or {}).get('id')
        check('准备待确认耗材', code == 200 and bool(mat_ok), r)
        code, r = req('/api/report/monthly/manual/materials', admin,
                      {'material_name': '网线', 'usage_date': D1, 'unit': '米',
                       'quantity_type': 'exact', 'quantity_exact': 30, 'basis': '现场领用'})
        mat_rej = (r.get('record') or {}).get('id')
        check('准备第二条耗材', code == 200 and bool(mat_rej), r)
        code, r = req('/api/report/monthly/manual/assets', admin,
                      {'asset_name': '功放', 'asset_category': '功放', 'replacement_date': D2,
                       'quantity': 1, 'unit': '台', 'basis': '更换工单', 'room': '1101',
                       'building': '一教'})
        asset_id = (r.get('record') or {}).get('id')
        check('准备待确认关键设备', code == 200 and bool(asset_id), r)
        code, r = req('/api/report/monthly/manual/events', admin,
                      {'event_type': 'exam_support', 'title': '期中考试保障',
                       'start_date': D1, 'end_date': D2, 'basis': '考试通知',
                       'sessions': [{'session_date': D1, 'session_label': '上午场'}],
                       'items': [{'item_type': 'device', 'item_name': '屏蔽仪', 'quantity': 12,
                                  'unit': '台'}]})
        event_id = (r.get('record') or {}).get('id')
        check('准备待确认专项事件', code == 200 and bool(event_id), r)

        errors = []
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel='chrome', headless=True)
            except Exception:
                b = p.chromium.launch(headless=True)

            def open_as(token, user, route='monthly'):
                ctx = b.new_context()
                ctx.add_init_script(
                    "try{localStorage.setItem('dhu_ops_token', %s);"
                    "localStorage.setItem('dhu_ops_user', %s)}catch(e){}"
                    % (json.dumps(token), json.dumps(user)))
                pg = ctx.new_page()
                pg.on('pageerror', lambda e: errors.append(str(e)))
                pg.goto('http://127.0.0.1:%d/index.html#/%s' % (PORT, route), wait_until='load')
                pg.wait_for_timeout(1500)
                return ctx, pg

            # ---------- U1 菜单与概览 ----------
            ctx, pg = open_as(admin, 'admin')
            check('U1 菜单出现「月报工作台」',
                  pg.locator('.menu-item[data-route="monthly"]').count() == 1)
            check('U2 页面标题正确', '月报工作台' in pg.locator('.page-title').first.inner_text())
            check('U3 概览显示口径版本', 'monthly-v2' in pg.content())
            check('U4 概览含排课缺失提示（未导入不按 0 计）',
                  '未导入按缺失计' in pg.content())
            check('U5 四个标签页齐全（含正式月报）',
                  pg.locator('.tabs button').count() == 4,
                  pg.locator('.tabs button').all_inner_texts())

            # ---------- U6 待审核队列 ----------
            pg.locator('.tabs button:has-text("待审核")').click()
            pg.wait_for_timeout(600)
            body = pg.content()
            check('U6 待审核页列出耗材 / 关键设备 / 专项事件',
                  '9号电池' in body and '功放' in body and '期中考试保障' in body)
            check('U7 管理员可见审核按钮',
                  pg.locator('.data-table button:has-text("确认")').count() >= 3)

            # 确认第一条耗材
            row = pg.locator('.data-table tr', has_text='9号电池').first
            row.locator('button:has-text("确认")').click()
            pg.wait_for_timeout(900)
            check('U8 确认后耗材状态变为 confirmed',
                  status_of('material_usages', mat_ok) == 'confirmed',
                  status_of('material_usages', mat_ok))

            # 排除第二条耗材：必须填原因
            row = pg.locator('.data-table tr', has_text='网线').first
            row.locator('button:has-text("排除")').click()
            pg.wait_for_timeout(400)
            check('U9 排除弹窗要求原因', pg.locator('#mr-note').count() == 1)
            pg.locator('.modal-foot button:has-text("确认排除")').click()
            pg.wait_for_timeout(600)
            check('U10 未填原因时排除被拒绝',
                  status_of('material_usages', mat_rej) == 'pending',
                  status_of('material_usages', mat_rej))
            pg.locator('#mr-note').fill('重复登记，与值班记录不符')
            pg.locator('.modal-foot button:has-text("确认排除")').click()
            pg.wait_for_timeout(900)
            check('U11 填写原因后排除成功',
                  status_of('material_usages', mat_rej) == 'rejected',
                  status_of('material_usages', mat_rej))

            # ---------- U12 人工补充记录 ----------
            pg.locator('.tabs button:has-text("人工补充记录")').click()
            pg.wait_for_timeout(500)
            body = pg.content()
            check('U12 记录页显示已确认与已排除状态',
                  '已确认' in body and '已排除' in body)

            # ---------- U13 录入弹窗 ----------
            pg.locator('button:has-text("新增耗材")').click()
            pg.wait_for_timeout(400)
            pg.locator('#mf-name').fill('HDMI 线')
            pg.locator('#mf-unit').fill('根')
            pg.locator('#mf-qexact').fill('6')
            pg.locator('#mf-building').fill('一教')
            pg.locator('#mf-room').fill('1101')
            pg.locator('#mf-basis').fill('现场补充记录')
            pg.locator('.modal-foot button:has-text("保存")').click()
            pg.wait_for_timeout(1000)
            code, r = req('/api/report/monthly/manual?month=%s' % MONTH, admin)
            names = [m.get('material_name') for m in (r.get('materials') or [])]
            check('U13 界面录入的耗材已落库且为待确认',
                  code == 200 and 'HDMI 线' in names, names)
            check('U14 录入后待审核计数更新',
                  pg.locator('.tabs button:has-text("待审核") .n').inner_text().strip() not in ('', '0'),
                  pg.locator('.tabs button:has-text("待审核") .n').inner_text())
            ctx.close()

            # ---------- 权限分离 ----------
            ctx, pg = open_as(tokens['editor'], 'editor')
            check('U15 编辑账号可见录入按钮',
                  pg.locator('button:has-text("新增耗材")').count() == 1)
            pg.locator('.tabs button:has-text("待审核")').click()
            pg.wait_for_timeout(600)
            check('U16 编辑账号不可审核',
                  pg.locator('.data-table button:has-text("确认")').count() == 0
                  and '需「月报审核发布」权限' in pg.content())
            ctx.close()

            ctx, pg = open_as(tokens['approver'], 'approver')
            pg.locator('.tabs button:has-text("待审核")').click()
            pg.wait_for_timeout(500)
            check('U17 审核账号可见审核按钮',
                  pg.locator('.data-table button:has-text("确认")').count() >= 1)
            check('U18 审核账号不可录入',
                  pg.locator('button:has-text("新增耗材")').count() == 0
                  and '录入需「月报人工补充」权限' in pg.content())
            ctx.close()

            ctx, pg = open_as(tokens['viewer'], 'viewer')
            check('U19 只读账号既不能录入也不能审核',
                  pg.locator('button:has-text("新增耗材")').count() == 0
                  and pg.locator('.data-table button:has-text("确认")').count() == 0)
            ctx.close()

            ctx, pg = open_as(tokens['noreports'], 'noreports', route='monthly')
            check('U20 无统计报表权限的账号看不到月报菜单',
                  pg.locator('.menu-item[data-route="monthly"]').count() == 0)
            check('U21 直接访问月报路由被守卫拦截',
                  '月报工作台' not in pg.locator('#crumb').inner_text(),
                  pg.locator('#crumb').inner_text())
            ctx.close()

            # ---------- 界面触发数据迁移（替代命令行 --migrate-monthly）----------
            ctx, pg = open_as(tokens['editor'], 'editor')
            check('U22 非管理员看不到迁移按钮',
                  pg.locator('button:has-text("执行数据迁移")').count() == 0)
            check('U23 非管理员看到需管理员执行的提示',
                  '需管理员' in pg.content())
            ctx.close()
            code, r = req('/api/report/monthly/migrate', tokens['editor'], {})
            check('U24 非管理员调用迁移接口被拒', code == 403, r)

            ctx, pg = open_as(admin, 'admin')
            check('U25 管理员可见迁移入口',
                  pg.locator('button:has-text("执行数据迁移")').count() == 1)
            mig_card = pg.locator('.card', has_text='口径与迁移').first.inner_text()
            check('U26 未迁移时给出缺失提醒',
                  '尚未回填' in mig_card and '尚未执行' in mig_card, mig_card[:200])
            pg.locator('button:has-text("执行数据迁移")').click()
            pg.wait_for_timeout(300)
            check('U27 迁移前有确认弹窗', pg.locator('#confirm-ok').count() == 1)
            pg.locator('#confirm-ok').click()
            pg.wait_for_timeout(2500)
            check('U28 迁移留痕写入 state_meta',
                  meta_of(MIG_KEY) is not None, meta_of(MIG_KEY))
            mig_card = pg.locator('.card', has_text='口径与迁移').first.inner_text()
            check('U29 界面显示迁移已完成',
                  pg.locator('button:has-text("重新执行数据迁移")').count() == 1
                  and '尚未执行' not in mig_card, mig_card[:200])
            ctx.close()

            b.close()

        check('U30 页面无脚本错误', not errors, errors[:3])
    finally:
        stop_server(proc)

    bad = [i for i, ok in enumerate(results) if not ok]
    print('\n%d/%d 通过' % (len(results) - len(bad), len(results)))
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
