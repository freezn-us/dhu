# -*- coding: utf-8 -*-
"""东华大学多媒体教室运维系统 · 后端服务

Flask + SQLite：静态文件托管 + 登录鉴权 + 状态持久化。
所有业务数据（settings/tickets/patrols）整体存为单行 JSON，
账号密码以 SHA-256+salt 哈希存储在 users 表，会话 token 存 sessions 表。

运行：python server.py           （默认 http://127.0.0.1:8420）
环境变量：DHU_OPS_PORT 端口；DHU_OPS_DB 数据库文件路径
"""
import base64
import csv
import datetime
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from functools import wraps
from logging.handlers import RotatingFileHandler
from urllib.parse import quote

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

# PyInstaller 打包后，静态资源在 sys._MEIPASS 临时目录；数据库落到可写的 ProgramData
if getattr(sys, 'frozen', False):
    ROOT = sys._MEIPASS
    CONFIG_DIR = os.path.dirname(os.path.abspath(sys.executable))
    _DEFAULT_DB = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'), 'DHU-Ops', 'dhu_ops.db')
else:
    ROOT = os.path.dirname(os.path.abspath(__file__))
    CONFIG_DIR = ROOT
    _DEFAULT_DB = os.path.join(ROOT, 'data', 'dhu_ops.db')
DB = os.environ.get('DHU_OPS_DB', _DEFAULT_DB)


def _read_port_file():
    """安装时选择的端口写在程序目录 port.txt，便于安装脚本自定义端口。"""
    try:
        with open(os.path.join(CONFIG_DIR, 'port.txt'), 'r') as f:
            return int(f.read().strip().lstrip('\ufeff'))
    except Exception:
        return None


def _read_access_file():
    """读取安装器写入的访问范围：lan=允许局域网，local=仅本机；文件缺失返回 None。

    该文件由安装程序写入程序目录（打包运行时即 exe 所在目录），服务启动时读取，
    避免「安装时选了仅本机，服务却仍监听 0.0.0.0」的不一致。
    """
    try:
        with open(os.path.join(CONFIG_DIR, 'access.txt'), 'r', encoding='utf-8-sig') as f:
            v = f.read().strip().lower()
        if v in ('lan', '1', 'true', 'yes', 'on'):
            return 'lan'
        if v in ('local', '0', 'false', 'no', 'off'):
            return 'local'
    except Exception:
        pass
    return None


def _default_host():
    """监听地址优先级：DHU_OPS_HOST > access.txt > 升级兼容 > 新装仅本机。

    - 有 access.txt：按安装时的选择；
    - 无 access.txt 且数据库已存在：视为旧部署升级，保持原来的 0.0.0.0 行为，
      避免升级后同事突然无法访问；
    - 无 access.txt 且是全新安装：默认 127.0.0.1，只有本机可访问。
    """
    mode = _read_access_file()
    if mode == 'lan':
        return '0.0.0.0'
    if mode == 'local':
        return '127.0.0.1'
    return '0.0.0.0' if os.path.exists(DB) else '127.0.0.1'


# 端口优先级：DHU_OPS_PORT > IIS HttpPlatformHandler 注入的 HTTP_PLATFORM_PORT > port.txt > 8420
PORT = int(os.environ.get('DHU_OPS_PORT') or os.environ.get('HTTP_PLATFORM_PORT') or _read_port_file() or '8420')
# 监听地址默认仅本机；安装时勾选「允许局域网访问」后由 access.txt 切换为 0.0.0.0
HOST = os.environ.get('DHU_OPS_HOST') or _default_host()


def _read_version():
    """读取随包发布的版本号（assets/version.json）。"""
    try:
        with open(os.path.join(ROOT, 'assets', 'version.json'), 'r', encoding='utf-8') as f:
            return json.load(f).get('version', '0.0.0')
    except Exception:
        return '0.0.0'


VERSION = _read_version()


def _build_stamp():
    """生成前端资源缓存戳：版本号 + 构建时间，确保升级后浏览器不会继续用旧 JS/CSS。"""
    try:
        with open(os.path.join(ROOT, 'assets', 'version.json'), 'r', encoding='utf-8') as f:
            data = json.load(f)
        bt = str(data.get('buildTime') or '')
        stamp = ''.join(ch for ch in bt if ch.isdigit())[:14]
        return (data.get('version') or VERSION) + (('-' + stamp) if stamp else '')
    except Exception:
        return VERSION


BUILD_STAMP = _build_stamp()

# ---------- 运行日志：数据目录下 logs/server.log，5MB × 3 份滚动 ----------
# 与业务审计（audit_logs 表）分离：这里记录启动、保存、备份恢复、授权等运行事件，
# 便于客户现场在无法远程时直接取日志排查。
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(DB)), 'logs')
LOG_PATH = os.path.join(LOG_DIR, 'server.log')


def _setup_logger():
    lg = logging.getLogger('dhu_ops')
    lg.setLevel(logging.INFO)
    lg.propagate = False
    if lg.handlers:
        return lg
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        fh = RotatingFileHandler(LOG_PATH, maxBytes=5 * 1024 * 1024,
                                 backupCount=3, encoding='utf-8')
        fh.setFormatter(fmt)
        lg.addHandler(fh)
    except Exception as e:
        sys.stderr.write('[log] 日志文件不可写（%s）：%s\n' % (LOG_PATH, e))
    if not getattr(sys, 'frozen', False):
        # 开发模式：控制台只显示 WARNING 以上，避免每次保存刷屏
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.setLevel(logging.WARNING)
        lg.addHandler(sh)
    return lg


log = _setup_logger()

app = Flask(__name__, static_folder=None)


# ---------- 统一错误响应：/api/ 下所有错误一律返回 JSON ----------
@app.errorhandler(400)
def _err_400(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '请求参数不正确'}), 400
    return e


@app.errorhandler(401)
def _err_401(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '未登录或会话已过期'}), 401
    return e


@app.errorhandler(403)
def _err_403(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '没有权限执行该操作'}), 403
    return e


@app.errorhandler(404)
def _err_404(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '接口不存在'}), 404
    return e


@app.errorhandler(405)
def _err_405(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '请求方法不允许'}), 405
    return e


@app.errorhandler(500)
def _err_500(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': '服务器内部错误，请稍后重试'}), 500
    return e


@app.errorhandler(Exception)
def _err_unexpected(e):
    # 兜底：未捕获异常记录日志；API 返回统一 JSON，页面请求交给 Flask 默认处理
    import traceback
    traceback.print_exc()
    if request.path.startswith('/api/'):
        return jsonify({'error': '服务器内部错误，请稍后重试'}), 500
    raise e


# ---------- 数据库 ----------
def get_db():
    conn = sqlite3.connect(DB, timeout=5)
    conn.row_factory = sqlite3.Row
    # busy_timeout：并发写入瞬时锁冲突时等待而不是直接报 database is locked；
    # foreign_keys 为连接级开关，需每个连接显式开启（WAL 在 init_db 中设置并持久化）
    conn.execute('PRAGMA busy_timeout=5000')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


# ---------- 初始口令与密码策略 ----------
INITIAL_PWD_FILENAME = '初始管理员密码.txt'
PWD_MIN_LEN = 6
PWD_MAX_LEN = 64


def generate_initial_password():
    """生成 12 位随机初始密码（排除 0/O、1/I/l 等易混淆字符）。"""
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(12))


def validate_password(pwd, name):
    """校验密码策略，返回错误文案；空字符串表示通过。"""
    pwd = pwd or ''
    if len(pwd) < PWD_MIN_LEN:
        return '密码至少 %d 位' % PWD_MIN_LEN
    if len(pwd) > PWD_MAX_LEN:
        return '密码不能超过 %d 位' % PWD_MAX_LEN
    if pwd.lower() == str(name or '').lower():
        return '密码不能与登录名相同'
    if pwd.strip() != pwd:
        return '密码首尾不能包含空格'
    return ''


def _initial_pwd_path():
    return os.path.join(os.path.dirname(DB), INITIAL_PWD_FILENAME)


def _write_initial_password(pwd):
    """把首次登录用的初始密码写入数据目录的一次性文件（修改密码后删除）。"""
    path = _initial_pwd_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = ('东华大学多媒体教室运维系统 · 初始管理员密码\r\n'
            '用户名：admin\r\n'
            '初始密码：%s\r\n'
            '首次登录后必须修改密码；修改成功后本文件会自动删除。\r\n' % pwd)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(text)
    return path


def _remove_initial_pwd_file():
    try:
        os.remove(_initial_pwd_path())
    except OSError:
        pass


def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    conn = get_db()
    # WAL：读写不再互相阻塞，多终端同时保存时明显更稳（模式写入库文件，后续连接自动沿用）
    try:
        conn.execute('PRAGMA journal_mode=WAL')
    except sqlite3.DatabaseError as e:
        log.warning('开启 WAL 失败，继续使用默认日志模式：%s', e)
    c = conn.cursor()
    c.execute('CREATE TABLE IF NOT EXISTS state ('
              'id INTEGER PRIMARY KEY CHECK (id = 1), '
              'json TEXT NOT NULL, '
              'updated_at TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS users ('
              'name TEXT PRIMARY KEY, '
              'pwd_hash TEXT NOT NULL, '
              'salt TEXT NOT NULL, '
              'role TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS sessions ('
              'token TEXT PRIMARY KEY, '
              'name TEXT NOT NULL, '
              'created_at TEXT NOT NULL, '
              'expires_at INTEGER NOT NULL DEFAULT 0)')
    # 升级：为已有 sessions 表补 expires_at（旧会话无过期时间，升级后视为已过期，需重新登录）
    sess_cols = [r[1] for r in c.execute('PRAGMA table_info(sessions)').fetchall()]
    if 'expires_at' not in sess_cols:
        c.execute('ALTER TABLE sessions ADD COLUMN expires_at INTEGER NOT NULL DEFAULT 0')
    # 审计日志表：登录、页面访问与各项业务操作（仅管理员可查询）
    c.execute('CREATE TABLE IF NOT EXISTS audit_logs ('
              'id INTEGER PRIMARY KEY AUTOINCREMENT, '
              'ts TEXT NOT NULL, '
              'user TEXT NOT NULL, '
              'category TEXT NOT NULL, '
              'action TEXT NOT NULL, '
              'target TEXT, '
              'detail TEXT, '
              'ip TEXT, '
              'ua TEXT)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts)')
    # 每日挂账确认：未解决事项每天由当班人员点一次「已知悉」，只追加、不改业务状态。
    # 独立表而非 state JSON，避免每天追加把整份状态反复全量重写。
    c.execute("CREATE TABLE IF NOT EXISTS daily_acks ("
              "id INTEGER PRIMARY KEY AUTOINCREMENT, "
              "date TEXT NOT NULL, "
              "period TEXT NOT NULL DEFAULT 'all', "
              "ticket_no TEXT NOT NULL, "
              "ack_user TEXT NOT NULL, "
              "ack_name TEXT NOT NULL, "
              "duty_source TEXT NOT NULL, "
              "ack_at TEXT NOT NULL, "
              "source TEXT NOT NULL DEFAULT 'manual', "
              "late INTEGER NOT NULL DEFAULT 0, "
              "late_reason TEXT NOT NULL DEFAULT '', "
              "ip TEXT NOT NULL DEFAULT '')")
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_acks_unique '
              'ON daily_acks(date, period, ticket_no)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_daily_acks_ticket ON daily_acks(ticket_no)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_daily_acks_date ON daily_acks(date)')
    # 权限系统相关表
    c.execute('CREATE TABLE IF NOT EXISTS user_groups ('
              'id INTEGER PRIMARY KEY AUTOINCREMENT, '
              'name TEXT NOT NULL UNIQUE, '
              'created_at TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS group_members ('
              'group_id INTEGER NOT NULL, '
              'user_name TEXT NOT NULL, '
              'PRIMARY KEY (group_id, user_name))')
    c.execute('CREATE TABLE IF NOT EXISTS user_permissions ('
              'user_name TEXT NOT NULL, '
              'permission TEXT NOT NULL, '
              'PRIMARY KEY (user_name, permission))')
    c.execute('CREATE TABLE IF NOT EXISTS group_permissions ('
              'group_id INTEGER NOT NULL, '
              'permission TEXT NOT NULL, '
              'PRIMARY KEY (group_id, permission))')
    # 升级：为已有 users 表增加 is_admin 列与 active 列
    cols = [r[1] for r in c.execute('PRAGMA table_info(users)').fetchall()]
    if 'is_admin' not in cols:
        c.execute('ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0')
    if 'active' not in cols:
        c.execute('ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
    if 'display_name' not in cols:
        c.execute('ALTER TABLE users ADD COLUMN display_name TEXT')
    # 登录账号绑定「工程师名单」里的真实姓名，用于每日挂账确认记到正确的人
    if 'engineer_name' not in cols:
        c.execute('ALTER TABLE users ADD COLUMN engineer_name TEXT')
    # 升级：首次登录强制改密标记（老用户默认 0，不强制全站改密）
    if 'must_change_pwd' not in cols:
        c.execute('ALTER TABLE users ADD COLUMN must_change_pwd INTEGER NOT NULL DEFAULT 0')
    # 升级：state 表增加 rev 列（乐观锁版本号，防多端并发保存互相覆盖）
    state_cols = [r[1] for r in c.execute('PRAGMA table_info(state)').fetchall()]
    if 'rev' not in state_cols:
        c.execute('ALTER TABLE state ADD COLUMN rev INTEGER NOT NULL DEFAULT 0')
    if not c.execute('SELECT COUNT(*) FROM users').fetchone()[0]:
        # 首次启动初始化管理员账号：随机初始密码写入一次性文件，首次登录必须修改。
        # DHU_OPS_INITIAL_ADMIN_PWD 用于自动化测试/离线引导：明确指定已知初始口令时
        # 视为已完成口令交付，不再强制改密；正常安装始终走随机口令 + 强制改密。
        env_pwd = os.environ.get('DHU_OPS_INITIAL_ADMIN_PWD')
        initial_pwd = env_pwd or generate_initial_password()
        salt = secrets.token_hex(16)
        c.execute('INSERT INTO users (name, pwd_hash, salt, role, is_admin, active, display_name, must_change_pwd) '
                  'VALUES (?,?,?,?,1,1,?,?)',
                  ('admin', hash_pwd(salt, initial_pwd), salt, '管理员', '管理员', 0 if env_pwd else 1))
        conn.commit()
        if not env_pwd:
            try:
                pwd_file = _write_initial_password(initial_pwd)
                if not getattr(sys, 'frozen', False):
                    print('[init] 初始管理员密码已写入：%s' % pwd_file)
            except Exception as e:
                sys.stderr.write('[init] 初始密码文件写入失败：%s\n' % e)
    else:
        # 老系统管理员升级：内置 admin 账号固定为超级管理员
        c.execute("UPDATE users SET is_admin=1 WHERE name='admin'")
    # 系统只允许一个超级管理员：除内置 admin 外一律不是超管
    c.execute("UPDATE users SET is_admin=0 WHERE name <> 'admin' AND is_admin <> 0")
    # 显示名兜底：admin 固定为「管理员」，其他缺省用登录名
    c.execute("UPDATE users SET display_name='管理员' WHERE name='admin' AND (display_name IS NULL OR display_name='')")
    c.execute("UPDATE users SET display_name=name WHERE display_name IS NULL OR display_name=''")
    # ---- 数据仓库 mart 表：把 state JSON 中的核心实体拆出来，做 SQL 聚合 ----
    c.execute('CREATE TABLE IF NOT EXISTS tickets_mart ('
              'id TEXT PRIMARY KEY, '
              'created_at TEXT, caller TEXT, phone TEXT, '
              'room TEXT, building TEXT, device TEXT, devices TEXT, '
              'fault TEXT, urgency TEXT, status TEXT, source TEXT, '
              'period TEXT, stage TEXT, log_type TEXT, '
              'assignee TEXT, assigned_at TEXT, accepted_at TEXT, arrived_at TEXT, '
              'resolved_at TEXT, closed_at TEXT, duration_min INTEGER, '
              'solved INTEGER, satisfaction REAL, parts TEXT, helpers TEXT, remark TEXT, '
              'updated_at TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS patrols_mart ('
              'id TEXT PRIMARY KEY, '
              'date TEXT, period TEXT, name TEXT, plan TEXT, '
              'assignee TEXT, status TEXT, at TEXT, by TEXT, remark TEXT, '
              'abnormal TEXT, log_no TEXT, repair_no TEXT, '
              'fail_count INTEGER, total_count INTEGER, results_json TEXT, '
              'updated_at TEXT)')
    # 升级：巡视 mart 增加楼栋字段（历史行留空，不影响原有报表）
    pcols = [r[1] for r in c.execute('PRAGMA table_info(patrols_mart)').fetchall()]
    if 'building' not in pcols:
        c.execute('ALTER TABLE patrols_mart ADD COLUMN building TEXT NOT NULL DEFAULT ""')
    # 升级：auto 标记超时自动补录的任务，班次口径需排除（附件口径只数人工巡视）
    if 'auto' not in pcols:
        c.execute('ALTER TABLE patrols_mart ADD COLUMN auto INTEGER NOT NULL DEFAULT 0')
    c.execute('CREATE TABLE IF NOT EXISTS devices_mart ('
              'id TEXT PRIMARY KEY, '
              'name TEXT, category TEXT, brand TEXT, sn TEXT, '
              'room TEXT, building TEXT, bought_at TEXT, warranty_to TEXT, '
              'repair_count INTEGER, status TEXT, note TEXT, created_at TEXT, updated_at TEXT)')
    # 需求④：配件消耗明细表。id 用 '<工单号>#<序号>' 复合键，
    # 可直接复用 _sync_mart_table 的按主键增量同步（不新增一套同步逻辑）。
    c.execute('CREATE TABLE IF NOT EXISTS part_usage_mart ('
              'id TEXT PRIMARY KEY, '
              'ticket_no TEXT, part_name TEXT, qty INTEGER, unit TEXT, '
              'custom INTEGER NOT NULL DEFAULT 0, '
              'date TEXT, room TEXT, building TEXT, assignee TEXT, '
              'fault TEXT, stage TEXT, updated_at TEXT)')
    # state_meta 记录 mart 表的数据来源版本（做幂等迁移）
    c.execute('CREATE TABLE IF NOT EXISTS state_meta ('
              'key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)')
    # ---- 排课表：独立表，不写入 state JSON ----
    # 每天一行 + 每间教室一行，时段用位掩码保存（第 i 位对应第 i 节）。
    c.execute('CREATE TABLE IF NOT EXISTS schedule_days ('
              'date TEXT PRIMARY KEY, '
              'weekday TEXT NOT NULL, '
              'slots_json TEXT NOT NULL, '
              'source_name TEXT, source_sha256 TEXT, '
              'imported_at TEXT NOT NULL, imported_by TEXT, '
              'room_count INTEGER NOT NULL DEFAULT 0, '
              'regular_rooms INTEGER NOT NULL DEFAULT 0, '
              'class_count INTEGER NOT NULL DEFAULT 0, '
              'borrow_count INTEGER NOT NULL DEFAULT 0, '
              'exam_count INTEGER NOT NULL DEFAULT 0)')
    c.execute('CREATE TABLE IF NOT EXISTS schedule_rooms ('
              'date TEXT NOT NULL, '
              'name TEXT NOT NULL, '
              'building TEXT NOT NULL, '
              'digits TEXT, '
              'capacity INTEGER, '
              'special INTEGER NOT NULL DEFAULT 0, '
              'class_mask INTEGER NOT NULL DEFAULT 0, '
              'borrow_mask INTEGER NOT NULL DEFAULT 0, '
              'exam_mask INTEGER NOT NULL DEFAULT 0, '
              'PRIMARY KEY (date, name))')
    c.execute('CREATE INDEX IF NOT EXISTS idx_sr_date ON schedule_rooms(date)')
    # 兼容旧库：排课表新增考试类型
    for tbl, col, ddl in [
        ('schedule_days', 'regular_rooms', 'ALTER TABLE schedule_days ADD COLUMN regular_rooms INTEGER NOT NULL DEFAULT 0'),
        ('schedule_days', 'exam_count', 'ALTER TABLE schedule_days ADD COLUMN exam_count INTEGER NOT NULL DEFAULT 0'),
        ('schedule_rooms', 'exam_mask', 'ALTER TABLE schedule_rooms ADD COLUMN exam_mask INTEGER NOT NULL DEFAULT 0'),
    ]:
        try:
            c.execute(ddl)
        except sqlite3.OperationalError:
            pass
    c.execute('UPDATE schedule_days SET regular_rooms = ('
              'SELECT COUNT(*) FROM schedule_rooms WHERE schedule_rooms.date=schedule_days.date AND special=0'
              ') WHERE regular_rooms=0')
    # 为报表查询加索引
    for idx_sql in [
        'CREATE INDEX IF NOT EXISTS idx_tm_created ON tickets_mart(created_at)',
        'CREATE INDEX IF NOT EXISTS idx_tm_status ON tickets_mart(status)',
        'CREATE INDEX IF NOT EXISTS idx_tm_room ON tickets_mart(room)',
        'CREATE INDEX IF NOT EXISTS idx_tm_fault ON tickets_mart(fault)',
        'CREATE INDEX IF NOT EXISTS idx_tm_assignee ON tickets_mart(assignee)',
        'CREATE INDEX IF NOT EXISTS idx_tm_urgency ON tickets_mart(urgency)',
        'CREATE INDEX IF NOT EXISTS idx_tm_stage ON tickets_mart(stage)',
        'CREATE INDEX IF NOT EXISTS idx_pm_date ON patrols_mart(date)',
        'CREATE INDEX IF NOT EXISTS idx_pm_status ON patrols_mart(status)',
        'CREATE INDEX IF NOT EXISTS idx_pm_building ON patrols_mart(building)',
        'CREATE INDEX IF NOT EXISTS idx_dm_room ON devices_mart(room)',
        'CREATE INDEX IF NOT EXISTS idx_dm_category ON devices_mart(category)',
        'CREATE INDEX IF NOT EXISTS idx_dm_status ON devices_mart(status)',
        'CREATE INDEX IF NOT EXISTS idx_dm_warranty ON devices_mart(warranty_to)',
        'CREATE INDEX IF NOT EXISTS idx_pum_name ON part_usage_mart(part_name)',
        'CREATE INDEX IF NOT EXISTS idx_pum_date ON part_usage_mart(date)',
        'CREATE INDEX IF NOT EXISTS idx_pum_room ON part_usage_mart(room)',
    ]:
        c.execute(idx_sql)
    # 月报改造：新增规范化表和现有表的新增字段（幂等；恢复旧备份后也会自动补齐）
    try:
        import monthly_report
        monthly_report.ensure_schema(conn)
    except Exception as e:
        log.warning('月报表结构初始化失败：%s', e)
    conn.commit()
    conn.close()


# ---------- 数据仓库同步：从 state JSON blob 增量/全量同步到 mart 表 ----------

def _now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _count_results(results):
    """巡视 results{} 字典：返回 (fail_count, total_count)"""
    if not isinstance(results, dict):
        return 0, 0
    total = len(results)
    fail = sum(1 for v in results.values() if v not in ('pass', True, None, ''))
    return fail, total


TICKETS_MART_COLS = (
    'id', 'created_at', 'caller', 'phone', 'room', 'building', 'device', 'devices',
    'fault', 'urgency', 'status', 'source', 'period', 'stage', 'log_type',
    'assignee', 'assigned_at', 'accepted_at', 'arrived_at', 'resolved_at', 'closed_at',
    'duration_min', 'solved', 'satisfaction', 'parts', 'helpers', 'remark', 'updated_at')
PATROLS_MART_COLS = (
    'id', 'date', 'period', 'name', 'plan', 'building', 'assignee', 'status', 'at', 'by', 'remark',
    'abnormal', 'log_no', 'repair_no', 'fail_count', 'total_count', 'results_json', 'auto', 'updated_at')
DEVICES_MART_COLS = (
    'id', 'name', 'category', 'brand', 'sn', 'room', 'building', 'bought_at', 'warranty_to',
    'repair_count', 'status', 'note', 'created_at', 'updated_at')
PART_USAGE_MART_COLS = (
    'id', 'ticket_no', 'part_name', 'qty', 'unit', 'custom',
    'date', 'room', 'building', 'assignee', 'fault', 'stage', 'updated_at')


def _safe_int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


# ---------- 需求④：配件字典与结构化明细 ----------

def _part_catalog(obj):
    """返回 {名称: 字典项}，仅含启用项。初始为空数组由管理员维护。"""
    st = obj.get('settings') or {} if isinstance(obj, dict) else {}
    out = {}
    for p in (st.get('partCatalog') or []):
        if isinstance(p, dict) and p.get('name') and p.get('active') is not False:
            out[str(p['name']).strip()] = p
    return out


def _normalize_parts_items(items, obj):
    """校验并规范化配件明细，返回 (明细列表, 错误文案)。

    规则（v1.2 §5.2）：≤20 条、qty 正整数、name 必填≤50 字、unit ≤10 字；
    命中字典回填 catalogId 与默认单位，未命中标记 custom=1 但不拦截。
    """
    if items is None:
        return [], None
    if not isinstance(items, list):
        return None, '配件明细格式不正确'
    if len(items) > 20:
        return None, '单条记录最多登记 20 种配件'
    catalog = _part_catalog(obj)
    out = []
    for p in items:
        if not isinstance(p, dict):
            return None, '配件明细格式不正确'
        name = str(p.get('name') or '').strip()
        if not name or len(name) > 50:
            return None, '配件名称必填且不超过 50 字'
        raw_q = p.get('qty')
        if isinstance(raw_q, bool):
            return None, '配件数量必须为正整数：%s' % name
        s = str(raw_q if raw_q is not None else '').strip()
        try:
            q = int(s)
        except ValueError:
            return None, '配件数量必须为正整数：%s' % name
        if q < 1 or s != str(q):
            return None, '配件数量必须为正整数：%s' % name
        unit = str(p.get('unit') or '').strip()[:10]
        hit = catalog.get(name)
        if hit:
            catalog_id = str(hit.get('id') or '')
            custom = 0
            if not unit:
                unit = str(hit.get('unit') or '')[:10]
        else:
            catalog_id, custom = '', 1
        out.append({'name': name, 'qty': q, 'unit': unit,
                    'catalogId': catalog_id, 'custom': custom})
    return out, None


def _parts_text(items):
    """结构化明细 → 兼容旧导出 / 旧界面的文本镜像。"""
    return '、'.join('%s ×%d%s' % (p['name'], p['qty'], p.get('unit') or '')
                    for p in (items or []))


def _validate_state_parts(obj):
    """/api/state 入口：对显式带 partsItems 的记录做规范化；历史自由文本 parts 不动。"""
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict) or 'partsItems' not in t:
            continue
        items, err = _normalize_parts_items(t.get('partsItems'), obj)
        if err:
            return '%s（%s）' % (err, t.get('no') or '')
        t['partsItems'] = items
        t['parts'] = _parts_text(items) if items else ''
    return None


def _sync_mart_table(c, table, cols, rows):
    """按主键增量同步一张 mart 表，返回 (写入数, 删除数)。

    只写入内容真正变化的行并删除源数据中已不存在的行，避免每次保存都把整表
    DELETE + 重插（数据量大时会产生大量 WAL 页并拉长写锁）。updated_at 为最后一列，
    仅用于记录实际变更时间，不参与“内容是否变化”的比较。
    """
    existing = {}
    for r in c.execute('SELECT %s FROM %s' % (','.join(cols), table)):
        existing[r[0]] = tuple(r)
    if not rows:
        if existing:
            c.execute('DELETE FROM %s' % table)
        return 0, len(existing)
    cmp_len = len(cols) - 1
    incoming = set()
    changed = []
    for row in rows:
        key = row[0]
        incoming.add(key)
        old = existing.get(key)
        if old is None or old[:cmp_len] != tuple(row)[:cmp_len]:
            changed.append(row)
    stale = [k for k in existing if k not in incoming]
    if stale:
        c.executemany('DELETE FROM %s WHERE id=?' % table, [(k,) for k in stale])
    if changed:
        ph = ','.join(['?'] * len(cols))
        c.executemany('INSERT OR REPLACE INTO %s (%s) VALUES (%s)'
                      % (table, ','.join(cols), ph), changed)
    return len(changed), len(stale)


def mart_sync(conn, state_obj, changed_fields=None):
    """增量同步 mart；changed_fields 缺省为全量回填，否则只处理实际变化域。"""
    now = _now_iso()
    c = conn.cursor()
    stats = {}
    sync_all = changed_fields is None
    fields = set(changed_fields or [])
    # 1) tickets
    tickets = (state_obj.get('tickets') if isinstance(state_obj, dict) else None) \
        if sync_all or 'tickets' in fields else None
    if isinstance(tickets, list):
        rows = []
        for t in tickets:
            rows.append((
                t.get('no', ''), t.get('createdAt', ''), t.get('caller', ''), t.get('phone', ''),
                t.get('room', ''), t.get('building', ''), t.get('device', ''), t.get('devices', '') or t.get('device', ''),
                t.get('fault', ''), t.get('urgency', ''), t.get('status', ''), t.get('source', ''),
                t.get('period', ''), t.get('stage', ''), t.get('logType', ''),
                t.get('assignee', ''), t.get('assignedAt', ''), t.get('acceptedAt', ''), t.get('arrivedAt', ''),
                t.get('resolvedAt', ''), t.get('closedAt', ''), t.get('durationMin') or 0,
                1 if t.get('solved') is True else (0 if t.get('solved') is False else None),
                t.get('satisfaction') or None, t.get('parts', ''), t.get('helpers', ''), t.get('remark', ''),
                now,
            ))
        stats['tickets'] = _sync_mart_table(c, 'tickets_mart', TICKETS_MART_COLS, rows)
    # 2) patrols
    patrols = (state_obj.get('patrols') if isinstance(state_obj, dict) else None) \
        if sync_all or 'patrols' in fields else None
    if isinstance(patrols, list):
        rows = []
        for p in patrols:
            fc, tc = _count_results(p.get('results'))
            rows.append((
                p.get('id', ''), p.get('date', ''), p.get('period', ''), p.get('name', ''), p.get('plan', ''),
                p.get('building', ''),
                p.get('assignee', ''), p.get('status', ''), p.get('at', ''), p.get('by', ''), p.get('remark', ''),
                p.get('abnormal', ''), p.get('logNo', ''), p.get('repairNo', ''),
                fc, tc, json.dumps(p.get('results') or {}, ensure_ascii=False),
                1 if p.get('auto') else 0,
                now,
            ))
        stats['patrols'] = _sync_mart_table(c, 'patrols_mart', PATROLS_MART_COLS, rows)
    # 3) devices
    assets = (state_obj.get('assets') if isinstance(state_obj, dict) else None) \
        if sync_all or 'assets' in fields else None
    devices = assets.get('devices') if isinstance(assets, dict) else None
    if isinstance(devices, list):
        rows = []
        for d in devices:
            rows.append((
                d.get('id', ''), d.get('name', ''), d.get('category', ''), d.get('brand', ''), d.get('sn', ''),
                d.get('room', ''), d.get('building', ''), d.get('boughtAt', ''), d.get('warrantyTo', ''),
                d.get('repairCount') or 0, d.get('status', ''), d.get('note', ''), d.get('createdAt', ''), now,
            ))
        stats['devices'] = _sync_mart_table(c, 'devices_mart', DEVICES_MART_COLS, rows)
    # 4) 配件消耗随 tickets 同步；其他域变化时不得读取或清空配件表。
    if sync_all or 'tickets' in fields:
        parts_rows = []
        if isinstance(tickets, list):
            for t in tickets:
                if not isinstance(t, dict):
                    continue
                items = t.get('partsItems')
                if not isinstance(items, list):
                    continue
                no = str(t.get('no') or '')
                for idx, p in enumerate(items[:20], 1):
                    if not isinstance(p, dict):
                        continue
                    parts_rows.append((
                        '%s#%d' % (no, idx), no,
                        str(p.get('name') or ''), _safe_int(p.get('qty')),
                        str(p.get('unit') or ''), 1 if p.get('custom') else 0,
                        str(t.get('createdAt') or '')[:10], t.get('room') or '',
                        t.get('building') or '', t.get('assignee') or '',
                        t.get('fault') or '', t.get('stage') or '', now,
                    ))
        stats['parts'] = _sync_mart_table(c, 'part_usage_mart', PART_USAGE_MART_COLS, parts_rows)
    # 记录 mart 最后一次同步时间，便于诊断
    c.execute('INSERT OR REPLACE INTO state_meta VALUES (?,?,?)', ('mart_synced_at', now, now))
    # 事务由调用方统一提交：state JSON 与 mart 表必须同成同败
    return stats


def mart_backfill():
    """服务启动时执行：如果 state JSON 里有数据但 mart 表为空，则做一次全量回填（幂等）。"""
    try:
        conn = get_db()
        row = conn.execute('SELECT json FROM state WHERE id = 1').fetchone()
        if not row or not row['json']:
            conn.close()
            return False
        try:
            obj = json.loads(row['json'])
        except Exception:
            conn.close()
            return False
        t_count = conn.execute('SELECT COUNT(*) FROM tickets_mart').fetchone()[0]
        p_count = conn.execute('SELECT COUNT(*) FROM patrols_mart').fetchone()[0]
        d_count = conn.execute('SELECT COUNT(*) FROM devices_mart').fetchone()[0]
        pu_count = conn.execute('SELECT COUNT(*) FROM part_usage_mart').fetchone()[0]
        # 只要 state JSON 有数据且 mart 有任一表空，就同步
        s_t = len(obj.get('tickets', []) or []) if isinstance(obj, dict) else 0
        s_p = len(obj.get('patrols', []) or []) if isinstance(obj, dict) else 0
        s_d = len((obj.get('assets') or {}).get('devices', []) or []) if isinstance(obj, dict) else 0
        # RK-16：老库升级后 part_usage_mart 为空但 state 已有 partsItems 时必须回填
        s_pu = sum(len(t.get('partsItems') or []) for t in (obj.get('tickets') or [])
                   if isinstance(t, dict) and isinstance(t.get('partsItems'), list)) \
            if isinstance(obj, dict) else 0
        if ((s_t > 0 and t_count == 0) or (s_p > 0 and p_count == 0) or
                (s_d > 0 and d_count == 0) or (s_pu > 0 and pu_count == 0)):
            stats = mart_sync(conn, obj)
            conn.commit()
            conn.close()
            log.info('mart 回填完成：%s', stats)
            return True
        conn.close()
        return False
    except Exception as e:
        log.warning('mart 回填失败：%s', e)
        return False


# 可用权限点（大多与左侧菜单项一一对应；log-all-edit 为行为开关，不映射菜单；
# 用户管理仅管理员可见，不进入勾选列表）
PERMISSIONS = [
    {'key': 'dashboard', 'name': '工作台'},
    {'key': 'intake', 'name': '来电登记'},
    {'key': 'daily-log', 'name': '每日工作日志'},
    {'key': 'log-all-edit', 'name': '编辑/删除全部日志（含历史）'},
    {'key': 'log-entry', 'name': '单条日志录入'},
    {'key': 'patrol', 'name': '巡视管理'},
    {'key': 'tickets', 'name': '日志查询'},
    {'key': 'reports', 'name': '统计报表'},
    {'key': 'assets', 'name': '教室/设备档案'},
    {'key': 'kb', 'name': '知识库'},
    {'key': 'data', 'name': '导入 / 导出'},
    {'key': 'settings', 'name': '基础配置'},
    {'key': 'help', 'name': '使用说明'},
    # 月报编制权限：生成 / 编辑 / 审核 / 导出分离（改造清单 5.6）
    {'key': 'monthly_report_generate', 'name': '月报生成'},
    {'key': 'monthly_report_edit', 'name': '月报人工补充'},
    {'key': 'monthly_report_approve', 'name': '月报审核发布'},
    {'key': 'monthly_report_export', 'name': '月报导出'},
]
PERMISSION_KEYS = [p['key'] for p in PERMISSIONS]
PERMISSION_NAMES = dict((p['key'], p['name']) for p in PERMISSIONS)

# ---------- 服务端权限校验（补上「12 个权限点只在前端菜单生效」的缺口） ----------
# state 是一次性整体覆盖写入，给接口挂固定权限点会误伤只改自己模块的普通用户。
# 因此按「本次提交中发生变化的顶层域」动态校验：只拦无对应菜单权限的那部分，
# 未改动的字段原样带回不受影响；元数据字段（v/createdAt/rev）不参与校验。
STATE_FIELD_PERMS = {
    'tickets':  ('intake', 'daily-log', 'log-entry', 'tickets', 'patrol'),
    'patrols':  ('patrol', 'daily-log'),
    'assets':   ('assets', 'settings'),
    'settings': ('settings', 'assets'),
    'kb':       ('kb',),
}
STATE_FIELD_LABELS = {
    'tickets': '工作日志', 'patrols': '巡视管理', 'assets': '教室/设备档案',
    'settings': '基础配置', 'kb': '知识库',
}

# 读取投影与写入权限分开定义：报表只能读服务端聚合结果，不能借此下载原始日志；
# data 本身包含完整备份/导出能力，因此允许读取全部业务域。settings 是各页面共享字典，
# 任意有效菜单权限均可读取；零权限账号不返回业务配置。
# 月报类权限不是菜单权限，不能借此读取业务配置。
SETTINGS_READ_PERMS = tuple(k for k in PERMISSION_KEYS if not k.startswith('monthly_report_'))
STATE_READ_PERMS = {
    'tickets': ('dashboard', 'intake', 'daily-log', 'log-entry', 'tickets', 'patrol', 'data'),
    'patrols': ('dashboard', 'daily-log', 'patrol', 'data'),
    'assets': ('dashboard', 'intake', 'daily-log', 'log-entry', 'tickets', 'patrol',
               'assets', 'settings', 'data'),
    'settings': SETTINGS_READ_PERMS,
    'kb': ('intake', 'daily-log', 'log-entry', 'tickets', 'patrol', 'kb', 'data'),
}


def state_hidden_fields(user):
    """返回该用户不可读取的 state 顶层域；服务端权限是唯一判定依据。"""
    if is_admin_user(user):
        return set()
    perms = set(effective_permissions(user))
    return {field for field, needed in STATE_READ_PERMS.items()
            if not perms.intersection(needed)}


def state_for_user(user, obj):
    """生成读取投影；__scoped 仅供受限客户端写回时请求服务端合并隐藏域。"""
    out = dict(obj) if isinstance(obj, dict) else {}
    hidden = state_hidden_fields(user)
    for field in hidden:
        out.pop(field, None)
    if hidden:
        out['__scoped'] = True
    return out


def require_perm(*keys):
    """要求登录用户至少具备一个指定权限点；管理员恒放行。须放在 @require_auth 之下。"""
    def deco(fn):
        @wraps(fn)
        def wrapper(user, *args, **kwargs):
            if is_admin_user(user):
                return fn(user, *args, **kwargs)
            if not set(effective_permissions(user)).intersection(keys):
                return jsonify({'error': '没有权限执行该操作：需要「%s」' %
                                PERMISSION_NAMES.get(keys[0], keys[0])}), 403
            return fn(user, *args, **kwargs)
        return wrapper
    return deco


def _kb_append_only(old_kb, new_kb):
    """判断 kb 域是否只做了「追加文章」这一种改动。

    用于放行有日志权限的工程师在录日志时顺手沉淀经验（结案沉淀），
    同时保证他们无法改写、删除、重排别人已有的知识库文章。
    条件：articles 以外的键完全一致；原有文章按 id 逐一比对内容不变；articles 数量增加。
    """
    o = old_kb if isinstance(old_kb, dict) else {}
    n = new_kb if isinstance(new_kb, dict) else {}
    for k in set(o.keys()) | set(n.keys()):
        if k == 'articles':
            continue
        if o.get(k) != n.get(k):
            return False
    oa = [a for a in (o.get('articles') or []) if isinstance(a, dict)]
    na = [a for a in (n.get('articles') or []) if isinstance(a, dict)]
    if len(na) <= len(oa):
        return False
    omap = {a.get('id'): a for a in oa}
    nmap = {a.get('id'): a for a in na}
    for aid, art in omap.items():
        if nmap.get(aid) != art:
            return False
    return True


def _removed_entity_count(old_rows, new_rows, id_key):
    """计算一次整体写回中删除的实体数，用于识别绕过专用接口的批量删除。"""
    if not isinstance(old_rows, list) or not isinstance(new_rows, list):
        return 0
    new_ids = {str(x.get(id_key) or '') for x in new_rows if isinstance(x, dict)}
    return sum(1 for x in old_rows if isinstance(x, dict)
               and str(x.get(id_key) or '') not in new_ids)


def denied_state_fields(user, old, new, has_old=True):
    """返回用户无权修改的顶层域中文名列表；管理员与首次写入恒为空。"""
    if not has_old or is_admin_user(user):
        return []
    perms = set(effective_permissions(user))
    denied = []
    for field, needed in STATE_FIELD_PERMS.items():
        if old.get(field) == new.get(field):
            continue
        # 单条档案维护仍按菜单权限放行；一次删除多条必须走管理员专用接口。
        bulk_delete = False
        if field == 'settings':
            old_settings = old.get('settings') if isinstance(old.get('settings'), dict) else {}
            new_settings = new.get('settings') if isinstance(new.get('settings'), dict) else {}
            bulk_delete = _removed_entity_count(
                old_settings.get('rooms'), new_settings.get('rooms'), 'no') > 1
        elif field == 'assets':
            old_assets = old.get('assets') if isinstance(old.get('assets'), dict) else {}
            new_assets = new.get('assets') if isinstance(new.get('assets'), dict) else {}
            bulk_delete = _removed_entity_count(
                old_assets.get('devices'), new_assets.get('devices'), 'id') > 1
        if bulk_delete:
            denied.append(STATE_FIELD_LABELS.get(field, field))
            continue
        # 结案沉淀：有日志写入权限的工程师，允许「只追加」知识库文章（不可改 / 删已有文章）
        if field == 'kb' and 'daily-log' in perms and _kb_append_only(old.get('kb'), new.get('kb')):
            continue
        if not perms.intersection(needed):
            denied.append(STATE_FIELD_LABELS.get(field, field))
    return sorted(set(denied))


def perm_names(keys):
    """权限点转成菜单名称，避免审计日志出现英文标识。"""
    return [PERMISSION_NAMES.get(k, k) for k in (keys or [])]


def perm_change_text(before, after):
    """生成权限调整说明：新增/收回哪些页面，以及调整后的可访问清单。"""
    b, a = set(before or []), set(after or [])
    added = [k for k in (after or []) if k not in b]
    removed = [k for k in (before or []) if k not in a]
    parts = []
    if added:
        parts.append('新增「' + '」「'.join(perm_names(added)) + '」')
    if removed:
        parts.append('收回「' + '」「'.join(perm_names(removed)) + '」')
    head = '、'.join(parts) if parts else '可访问页面未变化'
    if after:
        return head + '；当前可访问 ' + str(len(a)) + ' 项：' + '、'.join(perm_names(after))
    return head + '；当前无任何菜单权限'


def is_admin_user(name):
    """判断指定账号是否为管理员。"""
    try:
        conn = get_db()
        row = conn.execute('SELECT is_admin FROM users WHERE name=?', (name,)).fetchone()
        conn.close()
        return bool(row and row['is_admin'])
    except Exception:
        return False


def effective_permissions(name):
    """计算用户有效权限：用户自身权限 ∪ 所在用户组的权限；管理员返回全部。"""
    if is_admin_user(name):
        return list(PERMISSION_KEYS)
    conn = get_db()
    perms = set()
    for r in conn.execute('SELECT permission FROM user_permissions WHERE user_name=?', (name,)):
        if r['permission'] in PERMISSION_KEYS:
            perms.add(r['permission'])
    for r in conn.execute(
            'SELECT gp.permission FROM group_permissions gp '
            'JOIN group_members gm ON gm.group_id=gp.group_id '
            'WHERE gm.user_name=?', (name,)):
        if r['permission'] in PERMISSION_KEYS:
            perms.add(r['permission'])
    conn.close()
    return sorted(perms)


def safe_user_row(row):
    """去除敏感字段后的用户信息。"""
    return {
        'name': row['name'],
        'display_name': row['display_name'] or row['name'],
        'role': row['role'],
        'is_admin': bool(row['is_admin']),
        'active': bool(row['active'])
    }


def valid_login_name(name):
    """登录名仅允许英文、数字、点、下划线、短横。"""
    import re
    return bool(re.match(r'^[A-Za-z0-9_.\-]{1,32}$', name or ''))


PWD_ITERATIONS = 200000   # PBKDF2-HMAC-SHA256 迭代次数
SESSION_TTL_SEC = 24 * 3600  # 会话有效期：24 小时

# 登录失败限流：同一「用户名 + 来源 IP」5 分钟内失败 5 次，锁定 5 分钟
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SEC = 300
_login_guard = {}


def hash_pwd(salt, pwd):
    """口令慢哈希：PBKDF2-HMAC-SHA256，格式 pbkdf2_sha256$<迭代数>$<hex>。"""
    dk = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt.encode('utf-8'), PWD_ITERATIONS)
    return 'pbkdf2_sha256$%d$%s' % (PWD_ITERATIONS, dk.hex())


def verify_pwd(salt, pwd, stored):
    """校验口令，返回 (是否正确, 是否为旧版单轮 SHA-256 哈希)。

    旧哈希在登录成功后由调用方就地升级为 PBKDF2，避免存量账号无法登录。
    """
    stored = stored or ''
    if stored.startswith('pbkdf2_sha256$'):
        try:
            _, iters, hexdig = stored.split('$', 2)
            dk = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt.encode('utf-8'), int(iters))
            return secrets.compare_digest(dk.hex(), hexdig), False
        except (TypeError, ValueError):
            return False, False
    legacy = hashlib.sha256((salt + pwd).encode('utf-8')).hexdigest()
    return secrets.compare_digest(legacy, stored), True


def _login_key(name):
    return '%s|%s' % ((name or '').lower()[:64], request.remote_addr or '')


def _login_lock_left(key):
    """返回剩余锁定秒数，0 表示未锁定。"""
    rec = _login_guard.get(key)
    if not rec:
        return 0
    left = rec.get('locked_until', 0) - time.time()
    return int(left) + 1 if left > 0 else 0


def _login_fail(key):
    """记录一次失败；达到阈值后锁定，返回锁定剩余秒数。"""
    now = time.time()
    if len(_login_guard) > 2000:  # 防止字典无限增长
        for k in [k for k, v in _login_guard.items()
                  if v.get('locked_until', 0) < now and not [t for t in v.get('fails', []) if now - t < LOGIN_WINDOW_SEC]]:
            _login_guard.pop(k, None)
    rec = _login_guard.setdefault(key, {'fails': [], 'locked_until': 0})
    rec['fails'] = [t for t in rec['fails'] if now - t < LOGIN_WINDOW_SEC]
    rec['fails'].append(now)
    if len(rec['fails']) >= LOGIN_MAX_FAILS:
        rec['locked_until'] = now + LOGIN_WINDOW_SEC
        rec['fails'] = []
        return LOGIN_WINDOW_SEC
    return 0


# ---------- 鉴权 ----------
def bearer_token():
    h = request.headers.get('Authorization', '')
    if h.startswith('Bearer '):
        return h[7:].strip()
    return ''


def auth_user():
    """返回当前会话行（name/expires_at/must_change_pwd），无效或过期返回 None。"""
    token = bearer_token()
    if not token:
        return None
    conn = get_db()
    row = conn.execute(
        'SELECT s.name AS name, s.expires_at AS expires_at, '
        'COALESCE(u.must_change_pwd, 0) AS must_change_pwd '
        'FROM sessions s LEFT JOIN users u ON u.name = s.name WHERE s.token = ?',
        (token,)).fetchone()
    if not row:
        conn.close()
        return None
    try:
        expires_at = int(row['expires_at'] or 0)
    except (TypeError, ValueError):
        expires_at = 0
    # 过期会话（含升级前无过期字段的旧会话）一律失效并清理
    if expires_at <= time.time():
        conn.execute('DELETE FROM sessions WHERE token = ?', (token,))
        conn.commit()
        conn.close()
        return None
    conn.close()
    return row


# 首次登录未改密时仍放行的接口：查身份、改密、退出；其余业务接口一律 403
MUST_CHANGE_ALLOWED = ('/api/login', '/api/logout', '/api/me', '/api/change-password',
                       '/api/health', '/api/license')


def _must_change_block(row):
    """强制改密中间件：返回 403 响应或 None。"""
    try:
        if int(row['must_change_pwd'] or 0) and request.path not in MUST_CHANGE_ALLOWED:
            return jsonify({'error': '首次登录需先修改初始密码',
                            'code': 'must_change_password'}), 403
    except (KeyError, TypeError, ValueError):
        pass
    return None


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        row = auth_user()
        if not row:
            abort(401)
        blocked = _must_change_block(row)
        if blocked is not None:
            return blocked
        return fn(row['name'], *args, **kwargs)
    return wrapper


# ---------- 授权（License） ----------
import license_key  # noqa: E402

_LIC_DATA_DIR = os.path.dirname(DB) or CONFIG_DIR   # 授权落盘目录（导入/状态写入）
_LIC_DIR = _LIC_DATA_DIR
if not os.path.exists(os.path.join(_LIC_DIR, 'license.json')):
    # 兜底：数据目录没有授权时，依次尝试程序目录与打包内置资源（exe 内嵌通用授权）
    for _d in (CONFIG_DIR, ROOT):
        if _d and os.path.exists(os.path.join(_d, 'license.json')):
            _LIC_DIR = _d
            break
_lic_cache = {'ts': 0, 'st': None}

# 授权信息直达页（/license）：本机可匿名查看；其他设备需管理员登录后显示完整信息
LICENSE_PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>授权信息 · 东华大学多媒体教室运维系统</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f2f5fa;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#1f2329}
.wrap{max-width:620px;margin:48px auto;padding:0 16px}
.card{background:#fff;border-radius:12px;box-shadow:0 8px 30px rgba(0,0,0,.08);padding:26px 28px}
h1{font-size:19px;margin:0 0 4px}.sub{font-size:13px;color:#8f959e;margin-bottom:18px}
.badge{display:inline-block;border-radius:4px;padding:3px 10px;font-size:12.5px;font-weight:600;margin-bottom:14px}
.row{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid #f0f1f3;font-size:14px}
.row:last-child{border-bottom:0}.row .k{color:#646a73}.row .v{font-weight:600;text-align:right;word-break:break-all}
.mono{font-family:ui-monospace,Consolas,monospace;letter-spacing:.5px}
.hint{margin-top:14px;font-size:13px;color:#8f959e;line-height:1.9}
.btn{display:inline-block;margin-top:14px;padding:8px 16px;border-radius:6px;background:#1677ff;color:#fff;text-decoration:none;font-size:14px;border:0;cursor:pointer}
.btn.ghost{background:#f2f3f5;color:#1f2329;margin-left:8px}
.err{color:#cf1322}
</style>
</head>
<body>
<div class="wrap"><div class="card">
<h1>授权信息</h1>
<div class="sub">东华大学多媒体教室运维系统</div>
<div id="content"><div class="hint">正在读取授权信息...</div></div>
</div></div>
<script>
(function(){
  var token='';
  try{token=localStorage.getItem('dhu_ops_token')||'';}catch(e){}
  var map={valid:['已授权','#389e0d','#f6ffed'],trial:['授权有效','#d46b08','#fff7e6'],
    grace:['已到期 · 宽限期（只读）','#d4380d','#fff2e8'],expired:['已过期 · 停止服务','#cf1322','#fff1f0'],
    invalid:['授权异常','#cf1322','#fff1f0']};
  function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function row(k,v){return '<div class="row"><span class="k">'+k+'</span><span class="v">'+v+'</span></div>';}
  function render(st){
    var m=map[st.state]||map.invalid, box=document.getElementById('content');
    var days=st.days_left, dtxt='—';
    if(typeof days==='number'){
      if(days>0)dtxt='剩余 '+days+' 天';else if(days===0)dtxt='今天到期';else dtxt='已过期 '+Math.abs(days)+' 天';
    }
    var html='<span class="badge" style="background:'+m[2]+';color:'+m[1]+'">'+m[0]+'</span>';
    if(st.masked){
      html+='<div class="hint">当前设备未登录管理员，仅显示授权状态。<br>如需查看授权单位、有效期与机器码，请先登录管理后台，再刷新本页。</div>'+
        '<a class="btn" href="/index.html">去登录</a>';
      box.innerHTML=html;return;
    }
    html+='<div style="margin-top:6px">'+
      row('授权单位',esc(st.org||'—'))+
      row('版本 / 用户数',esc(st.edition||'—')+' · '+esc(st.max_users||'—')+' 用户')+
      row('有效期',esc(st.issued||'—')+' 至 <b>'+esc(st.expires||'—')+'</b>')+
      row('剩余天数',esc(dtxt))+
      row('本机机器码','<span class="mono" id="mc">'+esc(st.machine||'—')+'</span>')+
      '</div>';
    if(st.reason) html+='<div class="hint err">'+esc(st.reason)+'</div>';
    html+='<button class="btn ghost" onclick="copyMc()">复制机器码</button>'+
      '<a class="btn" href="/index.html">返回系统</a>'+
      '<div class="hint">续期方式：把「本机机器码」发给厂商，收到新授权文件后在「基础配置」中导入即可，无需重装系统。</div>';
    box.innerHTML=html;
  }
  window.copyMc=function(){
    var el=document.getElementById('mc'),t=el?el.textContent:'';
    if(!t||t==='—')return;
    if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t);}
    alert('机器码：'+t);
  };
  fetch('/api/license',{headers:token?{'Authorization':'Bearer '+token}:{}})
    .then(function(r){return r.json();})
    .then(render)
    .catch(function(e){document.getElementById('content').innerHTML='<div class="hint err">读取失败：'+esc(e.message||e)+'</div>';});
})();
</script>
</body>
</html>"""


def license_status(force=False):
    now = time.time()
    if force or not _lic_cache['st'] or now - _lic_cache['ts'] > 3:
        try:
            _lic_cache['st'] = license_key.load_status(_LIC_DIR)
        except Exception as e:
            _lic_cache['st'] = {'state': 'invalid', 'reason': '授权模块异常：%s' % e,
                                'machine': '', 'org': '', 'edition': '', 'expires': '',
                                'days_left': 0, 'trial': False, 'max_users': 0, 'modules': []}
        _lic_cache['ts'] = now
    return _lic_cache['st']


@app.before_request
def _license_gate():
    p = request.path
    if not p.startswith('/api/'):
        return None
    # 这几个接口任何授权状态都放行：登录页/退出/健康检查/授权读写（导入后即可恢复）
    if p in ('/api/login', '/api/logout', '/api/health', '/api/me', '/api/license'):
        return None
    st = license_status()
    if st['state'] == 'expired':
        return jsonify({'error': '授权已过期，系统已停止服务。请联系厂商续期后重新导入授权。',
                        'license': st, 'locked': True}), 403
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH') and not license_key.can_write(st):
        return jsonify({'error': (st.get('reason') or '授权异常，当前为只读模式'),
                        'readonly': True, 'license': st}), 403
    return None


# ---------- 授权功能位 ----------
# 授权文件的 modules 字段声明可用业务模块；字段缺失、为空或含 all 时全部放行（兼容升级前的存量授权）。
_MODULE_PATHS = (
    ('/api/report', 'report'),
    ('/api/audit', 'audit'),
)
_MODULE_LABELS = {'report': '统计报表', 'audit': '审计日志', 'kb': '知识库', 'device': '教室/设备档案'}


def module_enabled(mod):
    mods = license_status().get('modules') or []
    return (not mods) or ('all' in mods) or (mod in mods)


@app.before_request
def _module_gate():
    p = request.path
    for prefix, mod in _MODULE_PATHS:
        if p == prefix or p.startswith(prefix + '/'):
            if not module_enabled(mod):
                return jsonify({'error': '当前授权未包含「%s」模块，请联系厂商升级授权'
                                         % _MODULE_LABELS.get(mod, mod),
                                'module': mod, 'license': license_status()}), 403
    return None


def _is_local_request():
    """判断请求是否来自本机（用于授权直达页的匿名只读展示）。"""
    ip = (request.remote_addr or '').strip()
    return ip in ('127.0.0.1', '::1') or ip.startswith('127.')


@app.route('/api/license', methods=['GET'])
def api_license_get():
    st = license_status(force=True)
    try:
        row = auth_user()
        admin = bool(row) and is_admin_user(row['name'])
    except Exception:
        admin = False
    # 非本机且未登录管理员：只返回概要，隐藏机构与机器码，避免内网信息泄露
    if not _is_local_request() and not admin:
        return jsonify({
            'state': st.get('state'),
            'days_left': st.get('days_left'),
            'reason': st.get('reason') or '',
            'masked': True,
        })
    return jsonify(st)


@app.route('/license')
def license_page():
    """授权信息直达页：本机打开可匿名查看；其他设备需登录管理员后才显示完整信息。"""
    resp = Response(LICENSE_PAGE_HTML, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/license', methods=['POST'])
@require_auth
def api_license_post(user):
    if not is_admin_user(user):
        return jsonify({'error': '仅管理员可导入授权'}), 403
    data = request.get_json(force=True, silent=True) or {}
    text = data.get('license')
    if isinstance(text, dict):
        text = json.dumps(text, ensure_ascii=False)
    text = (text or '').strip()
    if not text:
        return jsonify({'error': '授权内容为空'}), 400
    ok, res = license_key.import_license(_LIC_DATA_DIR, text)
    _lic_cache['st'] = None
    if not ok:
        log.warning('导入授权失败：%s', res)
        return jsonify({'error': res}), 400
    log.info('导入授权成功')
    return jsonify({'ok': True, 'license': res})


@app.route('/api/report/pdf', methods=['POST'])
@require_auth
@require_perm('reports')
def api_report_pdf(user):
    data = request.get_json(force=True, silent=True) or {}
    try:
        import report_pdf
        pdf = report_pdf.build_report_pdf(data)
    except Exception as e:
        return jsonify({'error': 'PDF 生成失败：%s' % e}), 500
    fname = '东华大学运维统计报告_%s_%s.pdf' % (data.get('from') or '', data.get('to') or '')
    resp = Response(pdf, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = "attachment; filename*=UTF-8''%s" % quote(fname)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ---------- 排课查询（独立表 / 独立接口，不写 state JSON） ----------
SCHEDULE_DIR = os.path.join(os.path.dirname(os.path.abspath(DB)), 'schedules')
SCHEDULE_MAX_FILE = 20 * 1024 * 1024       # 单个 PDF / ZIP 20MB
SCHEDULE_MAX_TOTAL = 80 * 1024 * 1024      # 一次上传合计 80MB
SCHEDULE_MAX_FILES = 40                    # 一次最多 40 个 PDF


def _schedule_date(value):
    """校验 YYYY-MM-DD，返回 date；非法返回 None。"""
    try:
        d = datetime.date.fromisoformat(str(value or '').strip())
    except ValueError:
        return None
    if not (2000 <= d.year <= 2100):
        return None
    return d


def _schedule_mask(values, kind):
    mask = 0
    for i, v in enumerate(values or []):
        if v == kind:
            mask |= (1 << i)
    return mask


def _schedule_slots(class_mask, borrow_mask, exam_mask, count):
    out = []
    for i in range(count):
        if class_mask & (1 << i):
            out.append('class')
        elif exam_mask & (1 << i):
            out.append('exam')
        elif borrow_mask & (1 << i):
            out.append('borrow')
        else:
            out.append(None)
    return out


def _load_state_obj():
    """读取当前 state 顶层对象（用于取课时统计范围等配置），失败返回 {}。"""
    conn = get_db()
    try:
        row = conn.execute('SELECT json FROM state WHERE id=1').fetchone()
        return json.loads(row['json']) if row and row['json'] else {}
    except Exception:
        return {}
    finally:
        conn.close()


def _schedule_scope_from_state(obj):
    """从 state.settings.scheduleScope.zones 读取课时统计范围配置。

    返回 [(zone名, 编译后的正则)]，仅含 enabled 的项。配置缺失或非法时回退到
    默认「一教/二教多媒体教室」，保证老版本行为不变。
    """
    zones = []
    try:
        raw = ((obj or {}).get('settings') or {}).get('scheduleScope') or {}
        for z in (raw.get('zones') or []):
            if not isinstance(z, dict) or z.get('enabled') is False:
                continue
            pattern = str(z.get('match') or '').strip()
            if not pattern:
                continue
            try:
                rx = re.compile(pattern)
            except re.error:
                continue
            zones.append((str(z.get('zone') or z.get('name') or '其他').strip(), rx))
    except Exception:
        zones = []
    if not zones:
        zones = [('多媒体教室', re.compile(r'^松[12]\d{3}$'))]
    return zones


def _room_zone(name, scope):
    """按统计范围配置判定教室归属；未命中返回 None（不计入课时）。"""
    for zone, rx in scope:
        if rx.search(name or ''):
            return zone
    return None


def _schedule_metrics(slots, rooms, scope=None):
    """按统计范围配置统计节数与时长。

    scope 为 [(zone名, 正则)]；每个教室按名字匹配归属，命中且非 special 的行
    才计入。机房行（special=1）只要命中配置也会被纳入 —— 这是「纳入机房」的关键：
    占用 mask 早已写入 schedule_rooms，改配置即可生效，无需重导 PDF。
    """
    scope = scope or _schedule_scope_from_state(None)
    counts = {'class': 0, 'borrow': 0, 'exam': 0}
    minutes = {'class': 0, 'borrow': 0, 'exam': 0}
    by_zone = {}
    available, used = set(), set()
    n = len(slots)
    for r in rooms:
        name = r['name'] if 'name' in r.keys() else ''
        zone = _room_zone(name, scope)
        if zone is None:
            continue
        available.add(name)
        class_mask = int(r['class_mask'] or 0)
        borrow_mask = int(r['borrow_mask'] or 0)
        exam_mask = int(r['exam_mask'] or 0) if 'exam_mask' in r.keys() else 0
        zc = by_zone.setdefault(zone, {'class': 0, 'borrow': 0, 'exam': 0, 'rooms': 0, 'used': 0})
        zc['rooms'] += 1
        room_used = False
        for i in range(n):
            kind = None
            if class_mask & (1 << i):
                kind = 'class'
            elif exam_mask & (1 << i):
                kind = 'exam'
            elif borrow_mask & (1 << i):
                kind = 'borrow'
            if not kind:
                continue
            counts[kind] += 1
            minutes[kind] += int((slots[i] or {}).get('minutes') or 45)
            zc[kind] += 1
            room_used = True
        if room_used:
            used.add(name)
            zc['used'] += 1
    total_count = counts['class'] + counts['borrow'] + counts['exam']
    return {
        'available_rooms': len(available), 'used_rooms': len(used),
        'usage_rate': round(len(used) / len(available) * 100, 1) if available else None,
        'class_count': counts['class'], 'borrow_count': counts['borrow'],
        'exam_count': counts['exam'], 'total_count': total_count,
        'class_minutes': minutes['class'],
        'borrow_minutes': minutes['borrow'], 'exam_minutes': minutes['exam'],
        'total_minutes': sum(minutes.values()),
        'byZone': by_zone,
    }


def _schedule_cleanup(paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def _schedule_upload_entries(files):
    """把上传的 PDF / ZIP 展开成 [(显示文件名, 临时路径)]，并做大小与数量限制。"""
    os.makedirs(SCHEDULE_DIR, exist_ok=True)
    entries = []
    total = 0
    for f in files:
        name = os.path.basename(f.filename or '')
        if not name:
            continue
        if len(entries) >= SCHEDULE_MAX_FILES:
            raise ValueError('一次最多上传 %d 个 PDF' % SCHEDULE_MAX_FILES)
        data = f.read(SCHEDULE_MAX_FILE + 1)
        if len(data) > SCHEDULE_MAX_FILE:
            raise ValueError('%s 超过 20MB' % name)
        total += len(data)
        if total > SCHEDULE_MAX_TOTAL:
            raise ValueError('一次上传合计不能超过 80MB')
        lower = name.lower()
        if lower.endswith('.pdf'):
            fd, tmp = tempfile.mkstemp(prefix='sch_', suffix='.pdf', dir=SCHEDULE_DIR)
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
            entries.append((name, tmp))
        elif lower.endswith('.zip'):
            try:
                zf = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise ValueError('%s 不是有效的 ZIP 文件' % name)
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith('.pdf'):
                    continue
                if len(entries) >= SCHEDULE_MAX_FILES:
                    raise ValueError('ZIP 内 PDF 超过 %d 个' % SCHEDULE_MAX_FILES)
                if info.file_size > SCHEDULE_MAX_FILE:
                    raise ValueError('%s 内的 %s 超过 20MB' % (name, info.filename))
                fd, tmp = tempfile.mkstemp(prefix='sch_', suffix='.pdf', dir=SCHEDULE_DIR)
                with os.fdopen(fd, 'wb') as out:
                    out.write(zf.read(info))
                entries.append((os.path.basename(info.filename), tmp))
        else:
            raise ValueError('只支持 PDF 或 ZIP：%s' % name)
    if not entries:
        raise ValueError('压缩包内没有 PDF 文件')
    return entries


@app.route('/api/schedule/preview', methods=['POST'])
@require_auth
def api_schedule_preview(user):
    files = request.files.getlist('files')
    if not files:
        return jsonify({'error': '请选择排课表 PDF 或 ZIP'}), 400
    try:
        entries = _schedule_upload_entries(files)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    import schedule_parser
    out = []
    conn = get_db()
    try:
        for name, path in entries:
            try:
                data = schedule_parser.parse_schedule_pdf(path)
                row = conn.execute(
                    'SELECT imported_at, imported_by FROM schedule_days WHERE date=?',
                    (data['date'],)).fetchone()
                out.append({
                    'name': name, 'ok': True,
                    'date': data['date'], 'weekday': data['weekday'],
                    'summary': data['summary'],
                    'exists': bool(row),
                    'existing': ({'imported_at': row['imported_at'], 'imported_by': row['imported_by']}
                                 if row else None),
                })
            except schedule_parser.ScheduleParseError as e:
                out.append({'name': name, 'ok': False, 'error': str(e)})
            except Exception as e:
                out.append({'name': name, 'ok': False, 'error': '解析失败：%s' % e})
    finally:
        conn.close()
        _schedule_cleanup([p for _, p in entries])
    return jsonify({'files': out})


@app.route('/api/schedule/import', methods=['POST'])
@require_auth
def api_schedule_import(user):
    files = request.files.getlist('files')
    if not files:
        return jsonify({'error': '请选择排课表 PDF 或 ZIP'}), 400
    replace = str(request.form.get('replace') or '').lower() in ('1', 'true', 'yes', 'on')
    try:
        entries = _schedule_upload_entries(files)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    import schedule_parser
    items, errors = [], []
    for name, path in entries:
        try:
            items.append((name, path, schedule_parser.parse_schedule_pdf(path)))
        except schedule_parser.ScheduleParseError as e:
            errors.append({'name': name, 'error': str(e)})
        except Exception as e:
            errors.append({'name': name, 'error': '解析失败：%s' % e})
    if errors:
        _schedule_cleanup([p for _, p in entries])
        return jsonify({'error': '有文件解析失败，未导入任何数据', 'files': errors}), 400

    seen = {}
    for name, path, data in items:
        if data['date'] in seen:
            _schedule_cleanup([p for _, p in entries])
            return jsonify({'error': '同一批文件里出现重复日期 %s（%s / %s）'
                                     % (data['date'], seen[data['date']], name)}), 400
        seen[data['date']] = name

    conn = get_db()
    try:
        conflicts = [d for d in seen
                     if conn.execute('SELECT 1 FROM schedule_days WHERE date=?', (d,)).fetchone()]
        if conflicts and not replace:
            conn.close()
            _schedule_cleanup([p for _, p in entries])
            return jsonify({'error': '以下日期已存在，如需覆盖请确认', 'conflicts': sorted(conflicts)}), 409

        imported = []
        for name, path, data in items:
            date = data['date']
            slots = data['slots']
            conn.execute('DELETE FROM schedule_rooms WHERE date=?', (date,))
            conn.execute('DELETE FROM schedule_days WHERE date=?', (date,))
            conn.execute(
                'INSERT INTO schedule_days (date, weekday, slots_json, source_name, source_sha256, '
                'imported_at, imported_by, room_count, regular_rooms, class_count, borrow_count, exam_count) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (date, data['weekday'], json.dumps(slots, ensure_ascii=False), name,
                 data['source_sha256'], time.strftime('%Y-%m-%dT%H:%M:%S'), user,
                 data['summary']['rooms'], data['summary'].get('regular_rooms', 0),
                 data['summary']['class_count'], data['summary']['borrow_count'],
                 data['summary'].get('exam_count', 0)))
            for r in data['rooms']:
                conn.execute(
                    'INSERT INTO schedule_rooms (date, name, building, digits, capacity, special, '
                    'class_mask, borrow_mask, exam_mask) VALUES (?,?,?,?,?,?,?,?,?)',
                    (date, r['name'], r['building'], r['digits'], r['capacity'],
                     1 if r['special'] else 0,
                     _schedule_mask(r['slots'], 'class'), _schedule_mask(r['slots'], 'borrow'),
                     _schedule_mask(r['slots'], 'exam')))
            try:
                shutil.copyfile(path, os.path.join(SCHEDULE_DIR, date + '.pdf'))
            except Exception as e:
                raise RuntimeError('保存原始 PDF 失败：%s' % e)
            imported.append({'date': date, 'weekday': data['weekday'], 'summary': data['summary']})
        lineage = None
        lineage_error = None
        try:
            import monthly_report
            lineage = monthly_report.ingest_schedule_import(
                conn, [i['date'] for i in imported], actor=user,
                parser_version=getattr(schedule_parser, 'PARSER_VERSION', None))
        except Exception as e:
            # 原始排课数据已落库，规范化失败只告警，可在「月报工作台」页重新执行数据迁移补齐
            lineage_error = str(e)
            log.warning('排课规范化落库失败：%s', e)
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        _schedule_cleanup([p for _, p in entries])
        return jsonify({'error': '导入失败，本次修改已回滚：%s' % e}), 500
    conn.close()
    _schedule_cleanup([p for _, p in entries])
    audit_write(user, '数据', '导入排课表', '、'.join(i['date'] for i in imported),
                '共 %d 天；%s' % (len(imported), '；'.join(
                    '%s：%d 间教室，课 %d，借 %d，考 %d' % (i['date'], i['summary']['rooms'],
                                                          i['summary']['class_count'],
                                                          i['summary']['borrow_count'],
                                                          i['summary'].get('exam_count', 0))
                    for i in imported)))
    return jsonify({'ok': True, 'imported': imported, 'replaced': sorted(conflicts),
                    'lineage': lineage, 'lineageError': lineage_error})


@app.route('/api/schedule/days', methods=['GET'])
@require_auth
def api_schedule_days(user):
    d1 = _schedule_date(request.args.get('from'))
    d2 = _schedule_date(request.args.get('to'))
    if not d1 or not d2:
        return jsonify({'error': '请提供 from / to（YYYY-MM-DD）'}), 400
    if d2 < d1:
        return jsonify({'error': '结束日期不能早于开始日期'}), 400
    if (d2 - d1).days > 400:
        return jsonify({'error': '查询区间不能超过 400 天'}), 400
    conn = get_db()
    rows = conn.execute(
        'SELECT date, weekday, room_count, regular_rooms, class_count, borrow_count, exam_count, '
        'slots_json, imported_at, imported_by '
        'FROM schedule_days WHERE date BETWEEN ? AND ? ORDER BY date', (d1.isoformat(), d2.isoformat())).fetchall()
    rrows = conn.execute(
        'SELECT date, name, special, class_mask, borrow_mask, exam_mask FROM schedule_rooms '
        'WHERE date BETWEEN ? AND ?', (d1.isoformat(), d2.isoformat())).fetchall()
    cov = conn.execute('SELECT MIN(date), MAX(date), COUNT(*) FROM schedule_days').fetchone()
    first_imported_date, last_imported_date = cov[0], cov[1]
    total_imported_days = int(cov[2] or 0)
    conn.close()
    scope = _schedule_scope_from_state(_load_state_obj())
    by_date = {}
    for r in rrows:
        by_date.setdefault(r['date'], []).append(r)
    # 可用教室并集也按配置判定（含机房）
    available, used = set(), set()
    for r in rrows:
        if _room_zone(r['name'], scope) is None:
            continue
        available.add(r['name'])
        if r['class_mask'] or r['borrow_mask'] or r['exam_mask']:
            used.add(r['name'])
    days = []
    totals = {k: 0 for k in ('class_count', 'borrow_count', 'exam_count', 'total_count',
                             'class_minutes', 'borrow_minutes', 'exam_minutes', 'total_minutes')}
    zone_totals = {}
    peak = {'date': None, 'total_count': -1}
    for r in rows:
        slots = json.loads(r['slots_json'] or '[]')
        metrics = _schedule_metrics(slots, by_date.get(r['date'], []), scope)
        item = dict(r)
        item.pop('slots_json', None)
        item['regular_rooms'] = metrics['available_rooms']
        item['available_rooms'] = metrics['available_rooms']
        item['used_rooms'] = metrics['used_rooms']
        item['usage_rate'] = metrics['usage_rate']
        # 日列表与区间汇总共用实时指标，不能继续沿用导入时落库的旧分类计数。
        for k in ('class_count', 'borrow_count', 'exam_count', 'total_count'):
            item[k] = metrics[k]
        item['byZone'] = metrics['byZone']
        if metrics['total_count'] > peak['total_count']:
            peak = {'date': r['date'], 'total_count': metrics['total_count']}
        for k in totals:
            if k in metrics:
                totals[k] += metrics[k]
        for z, zc in metrics['byZone'].items():
            zt = zone_totals.setdefault(z, {'rooms': 0, 'used': 0,
                                            'class_count': 0, 'borrow_count': 0, 'exam_count': 0, 'total_count': 0})
            zt['rooms'] = max(zt['rooms'], zc.get('rooms', 0))
            zt['used'] += zc.get('used', 0)
            for k in ('class', 'borrow', 'exam'):
                zt[k + '_count'] += zc.get(k, 0)
            zt['total_count'] += zc.get('class', 0) + zc.get('borrow', 0) + zc.get('exam', 0)
        days.append(item)
    if peak['total_count'] < 0:
        peak = {'date': None, 'total_count': 0}
    peak['total_count'] = max(0, peak['total_count'])
    imported_days = len(days)
    peak['avg_count'] = round(totals['total_count'] / imported_days, 1) if imported_days else 0
    nearest_imported_date = days[0]['date'] if days else None
    if not nearest_imported_date and total_imported_days:
        conn = get_db()
        try:
            before = conn.execute('SELECT MAX(date) FROM schedule_days WHERE date < ?',
                                  (d1.isoformat(),)).fetchone()[0]
            after = conn.execute('SELECT MIN(date) FROM schedule_days WHERE date > ?',
                                 (d2.isoformat(),)).fetchone()[0]
        finally:
            conn.close()
        nearest_imported_date = before or after
    summary = {
        'selected_days': (d2 - d1).days + 1, 'imported_days': imported_days,
        'available_rooms': len(available), 'used_rooms': len(used),
        'usage_rate': round(len(used) / len(available) * 100, 1) if available else None,
        'first_imported_date': first_imported_date,
        'last_imported_date': last_imported_date,
        'total_imported_days': total_imported_days,
        'nearest_imported_date': nearest_imported_date,
        'byZone': zone_totals,
        'peakDate': peak['date'], 'peakCount': peak['total_count'], 'avgCount': peak['avg_count'],
    }
    summary.update(totals)
    return jsonify({'days': days, 'summary': summary})


@app.route('/api/schedule/day', methods=['GET'])
@require_auth
def api_schedule_day(user):
    d = _schedule_date(request.args.get('date'))
    if not d:
        return jsonify({'error': '日期格式应为 YYYY-MM-DD'}), 400
    conn = get_db()
    row = conn.execute('SELECT * FROM schedule_days WHERE date=?', (d.isoformat(),)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': '该日期还没有导入排课表', 'not_imported': True}), 404
    db_rooms = conn.execute(
        'SELECT name, building, digits, capacity, special, class_mask, borrow_mask, exam_mask '
        'FROM schedule_rooms WHERE date=? '
        'ORDER BY special, CASE building WHEN \'一教\' THEN 0 WHEN \'二教\' THEN 1 ELSE 2 END, '
        'CAST(digits AS INTEGER), name', (d.isoformat(),)).fetchall()
    conn.close()
    slots = json.loads(row['slots_json'] or '[]')
    n = len(slots)
    scope = _schedule_scope_from_state(_load_state_obj())
    metrics = _schedule_metrics(slots, db_rooms, scope)
    summary = {'rooms': row['room_count'], 'regular_rooms': metrics['available_rooms'],
               'special_rooms': max(0, row['room_count'] - metrics['available_rooms'])}
    summary.update(metrics)
    rooms = [{
        'name': r['name'], 'building': r['building'], 'digits': r['digits'],
        'capacity': r['capacity'], 'special': bool(r['special']),
        'slots': _schedule_slots(r['class_mask'], r['borrow_mask'], r['exam_mask'], n),
    } for r in db_rooms]
    return jsonify({
        'date': row['date'], 'weekday': row['weekday'], 'slots': slots,
        'summary': summary,
        'source': {'name': row['source_name'], 'imported_at': row['imported_at'],
                   'imported_by': row['imported_by']},
        'rooms': rooms,
    })


@app.route('/api/schedule/day', methods=['DELETE'])
@require_auth
def api_schedule_day_delete(user):
    d = _schedule_date(request.args.get('date'))
    if not d:
        return jsonify({'error': '日期格式应为 YYYY-MM-DD'}), 400
    conn = get_db()
    row = conn.execute('SELECT date FROM schedule_days WHERE date=?', (d.isoformat(),)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': '该日期还没有导入排课表'}), 404
    conn.execute('DELETE FROM schedule_rooms WHERE date=?', (d.isoformat(),))
    conn.execute('DELETE FROM schedule_days WHERE date=?', (d.isoformat(),))
    conn.commit()
    conn.close()
    try:
        os.remove(os.path.join(SCHEDULE_DIR, d.isoformat() + '.pdf'))
    except OSError:
        pass
    audit_write(user, '数据', '删除排课表', d.isoformat(), '删除该日排课数据')
    return jsonify({'ok': True})


@app.route('/api/schedule/source', methods=['GET'])
@require_auth
def api_schedule_source(user):
    d = _schedule_date(request.args.get('date'))
    if not d:
        return jsonify({'error': '日期格式应为 YYYY-MM-DD'}), 400
    path = os.path.join(SCHEDULE_DIR, d.isoformat() + '.pdf')
    if not os.path.isfile(path):
        return jsonify({'error': '原始 PDF 不存在'}), 404
    return send_file(path, mimetype='application/pdf', as_attachment=True,
                     download_name='排课表_%s.pdf' % d.isoformat())


# ---------- 静态文件 ----------
@app.route('/')
def index():
    return _render_index()


@app.route('/index.html')
def index_html():
    # 页面实际入口是 /index.html，必须同样注入构建戳，否则资源会带上字面量 __BUILD__
    return _render_index()


def _render_index():
    with open(os.path.join(ROOT, 'index.html'), 'r', encoding='utf-8') as f:
        html = f.read().replace('__BUILD__', BUILD_STAMP)
    resp = Response(html, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/<path:path>')
def static_files(path):
    # 只暴露前端需要的静态资源白名单；源码、备份、数据库、密钥等一律 404，
    # 避免「源码方式启动」时被直接下载（打包运行下 ROOT 只含打包资源，同样适用）
    if not (path == 'index.html' or path.startswith('assets/') or path.startswith('vendor/')):
        abort(404)
    resp = send_from_directory(ROOT, path)
    # JS/CSS/HTML 不缓存，避免升级后浏览器沿用旧脚本
    if path.endswith(('.js', '.css', '.html')):
        resp.headers['Cache-Control'] = 'no-store'
    return resp


# ---------- API ----------
@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get('name', '')).strip()
    pwd = str(data.get('pwd', ''))
    guard_key = _login_key(name)
    # 先看限流：已锁定直接拒绝，避免继续尝试爆破
    left = _login_lock_left(guard_key)
    if left:
        audit_write(name or '匿名', '登录', '登录失败', name, '尝试过于频繁，已临时锁定')
        return jsonify({'error': '尝试次数过多，请在 %d 秒后重试' % left}), 429
    conn = get_db()
    row = conn.execute('SELECT pwd_hash, salt, role, is_admin, active, display_name, must_change_pwd '
                       'FROM users WHERE name = ?', (name,)).fetchone()
    ok, legacy = verify_pwd(row['salt'], pwd, row['pwd_hash']) if row else (False, False)
    if not row or not ok:
        conn.close()
        locked = _login_fail(guard_key)
        audit_write(name or '匿名', '登录', '登录失败', name, '用户名或密码错误')
        if locked:
            return jsonify({'error': '尝试次数过多，请在 %d 秒后重试' % locked}), 429
        return jsonify({'error': '用户名或密码错误'}), 401
    if not row['active']:
        conn.close()
        audit_write(name, '登录', '登录失败', name, '账号已停用')
        return jsonify({'error': '该账号已停用，请联系管理员'}), 403
    # 旧版单轮 SHA-256 哈希在登录成功时就地升级为 PBKDF2
    if legacy:
        salt = secrets.token_hex(16)
        conn.execute('UPDATE users SET salt=?, pwd_hash=? WHERE name=?', (salt, hash_pwd(salt, pwd), name))
    token = secrets.token_urlsafe(32)
    # 同一账号只保留最新会话：新登录顶掉之前登录的会话
    conn.execute('DELETE FROM sessions WHERE name = ?', (name,))
    conn.execute('INSERT INTO sessions (token, name, created_at, expires_at) VALUES (?,?,?,?)',
                 (token, name, time.strftime('%Y-%m-%dT%H:%M:%S'), int(time.time()) + SESSION_TTL_SEC))
    conn.commit()
    conn.close()
    _login_guard.pop(guard_key, None)
    audit_write(name, '登录', '登录成功', name, '以「' + (str(row['role'] or '').strip() or '普通用户') + '」角色登录')
    return jsonify({'token': token, 'name': name, 'role': row['role'],
                    'display_name': row['display_name'] or name,
                    'is_admin': bool(row['is_admin']),
                    'must_change_pwd': bool(row['must_change_pwd']),
                    'permissions': effective_permissions(name)})


@app.route('/api/logout', methods=['POST'])
def logout():
    token = bearer_token()
    if token:
        conn = get_db()
        row = conn.execute('SELECT name FROM sessions WHERE token = ?', (token,)).fetchone()
        conn.execute('DELETE FROM sessions WHERE token = ?', (token,))
        conn.commit()
        conn.close()
        if row:
            audit_write(row['name'], '登录', '退出登录', row['name'], '')
    return jsonify({'ok': True})


@app.route('/api/health')
def health():
    # 调试/部署自检：浏览器直接打开应返回 {"ok": true}
    return jsonify({'ok': True, 'port': PORT, 'host': HOST, 'version': VERSION})


@app.route('/api/me')
@require_auth
def me(user):
    conn = get_db()
    row = conn.execute('SELECT role, is_admin, display_name, must_change_pwd '
                       'FROM users WHERE name = ?', (user,)).fetchone()
    conn.close()
    return jsonify({'name': user, 'role': row['role'] if row else '',
                    'display_name': (row['display_name'] or user) if row else user,
                    'is_admin': bool(row and row['is_admin']),
                    'must_change_pwd': bool(row and row['must_change_pwd']),
                    'permissions': effective_permissions(user)})


@app.route('/api/change-password', methods=['POST'])
@require_auth
def change_password(user):
    """首次登录/主动修改密码：校验原密码与新密码策略，成功后清除强制改密标记。"""
    data = request.get_json(force=True, silent=True) or {}
    old_pwd = str(data.get('old_pwd', ''))
    new_pwd = str(data.get('new_pwd', ''))
    confirm = str(data.get('confirm_pwd', ''))
    conn = get_db()
    row = conn.execute('SELECT pwd_hash, salt FROM users WHERE name = ?', (user,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': '账号不存在'}), 404
    ok, _legacy = verify_pwd(row['salt'], old_pwd, row['pwd_hash'])
    if not ok:
        conn.close()
        return jsonify({'error': '原密码不正确'}), 400
    if confirm and new_pwd != confirm:
        conn.close()
        return jsonify({'error': '两次输入的新密码不一致'}), 400
    err = validate_password(new_pwd, user)
    if err:
        conn.close()
        return jsonify({'error': err}), 400
    if verify_pwd(row['salt'], new_pwd, row['pwd_hash'])[0]:
        conn.close()
        return jsonify({'error': '新密码不能与原密码相同'}), 400
    salt = secrets.token_hex(16)
    conn.execute('UPDATE users SET salt=?, pwd_hash=?, must_change_pwd=0 WHERE name=?',
                 (salt, hash_pwd(salt, new_pwd), user))
    # 改密后踢掉该账号的其他会话，只保留当前这一个
    current = bearer_token()
    conn.execute('DELETE FROM sessions WHERE name=? AND token<>?', (user, current or ''))
    conn.commit()
    conn.close()
    _remove_initial_pwd_file()
    audit_write(user, '登录', '修改密码', user, '密码已更新，强制改密标记已清除')
    return jsonify({'ok': True})


@app.route('/api/state', methods=['GET'])
@require_auth
def get_state(user):
    conn = get_db()
    row = conn.execute('SELECT json, rev FROM state WHERE id = 1').fetchone()
    conn.close()
    if not row:
        # 受限用户不能把「空库」理解为需要生成演示数据；仅完整初始化客户端走种子逻辑。
        obj = state_for_user(user, {})
        obj['rev'] = 0
        return jsonify(obj)
    try:
        obj = json.loads(row['json'])
        if not isinstance(obj, dict):
            obj = {}
    except (ValueError, TypeError):
        obj = {}
    obj = state_for_user(user, obj)
    obj['rev'] = row['rev']  # 版本号随状态下发，前端保存时原样带回
    return jsonify(obj)


@app.route('/api/state', methods=['POST'])
@require_auth
def put_state(user):
    raw = request.get_data(as_text=True)
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError('bad shape')
    except (ValueError, TypeError):
        return jsonify({'error': '状态数据格式不正确'}), 400
    # 受限客户端只持有部分状态。隐藏域必须由服务端从最新状态合并，不能相信客户端内容，
    # 否则前端的空数组兜底会在写回时误删日志、巡视或档案。
    scoped = obj.pop('__scoped', False) is True
    # 乐观锁：客户端携带 baseRev 时校验版本，过期写入返回 409 并附裁剪后的最新状态；
    # 不携带 baseRev 的旧客户端保持原有覆盖行为（向后兼容）
    base_rev = obj.pop('baseRev', None)
    rev_out = obj.pop('rev', None)
    if rev_out is not None and not isinstance(rev_out, int):
        return jsonify({'error': '状态数据格式不正确'}), 400
    if base_rev is not None and (not isinstance(base_rev, int) or base_rev < 0):
        return jsonify({'error': '状态数据格式不正确'}), 400
    conn = get_db()
    try:
        # 并发修复：从读取 rev 到写回全程持有写锁，杜绝「读 rev → 校验 → UPSERT」
        # 之间被其他连接插入写入，导致静默覆盖（实测 12 并发写只剩 1 份）。
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT json, rev FROM state WHERE id = 1').fetchone()
        cur_rev = row['rev'] if row else 0
        # 服务端权限校验：按本次实际发生变化的顶层域检查菜单权限点。
        # 首次写入（无历史 state）仅放行未受限的初始化客户端。
        old_obj = {}
        if row and row['json']:
            try:
                old_obj = json.loads(row['json'])
                if not isinstance(old_obj, dict):
                    old_obj = {}
            except (ValueError, TypeError):
                old_obj = {}
        if scoped:
            hidden = state_hidden_fields(user)
            if not row and hidden:
                conn.rollback()
                return jsonify({'error': '没有权限初始化业务数据，请联系管理员'}), 403
            defaults = {'tickets': [], 'patrols': [], 'assets': {'devices': []},
                        'settings': {}, 'kb': {'articles': []}}
            for field in hidden:
                obj[field] = old_obj[field] if field in old_obj else defaults[field]
        if not isinstance(obj.get('tickets'), list):
            conn.rollback()
            return jsonify({'error': '状态数据格式不正确'}), 400
        # 幂等保护：任何写入路径都不允许出现重复日志编号。
        # 防止「编辑误走新增」产生两条同号记录（同号在列表中会表现为一条被覆盖/一条凭空多出）。
        seen_nos, dup = set(), set()
        for t in obj.get('tickets', []):
            if not isinstance(t, dict):
                continue
            no = str(t.get('no') or '')
            if not no:
                continue
            if no in seen_nos:
                dup.add(no)
            else:
                seen_nos.add(no)
        if dup:
            conn.rollback()
            return jsonify({'error': '存在重复的日志编号（%s），已拒绝写入，请刷新后重试' %
                            '、'.join(sorted(dup)[:5]), 'duplicateNos': sorted(dup)}), 409

        def _conflict_state():
            latest = state_for_user(user, old_obj)
            latest['rev'] = cur_rev
            return latest

        # 并发防覆盖：库中已有数据时必须携带版本号 baseRev。
        # 旧客户端或未刷新页面不带版本号时会整份覆盖，等于删掉别人期间新增的日志。
        if row and base_rev is None:
            conn.rollback()
            return jsonify({'error': '页面数据已过期（缺少版本号），本次修改未保存，请刷新页面后重试',
                            'conflict': True, 'rev': cur_rev,
                            'state': _conflict_state()}), 409

        # 编号顶替检测：同一编号在服务端已有记录，而本次提交携带的 uid 不同，
        # 说明是另一条记录占用了该编号（典型场景：两端各自触发巡检自动补录）。
        # 旧数据没有 uid 时按编号派生稳定值，避免升级首日误判。
        def _ticket_uid(t):
            u = str(t.get('uid') or '').strip()
            if u:
                return u
            return 'T' + hashlib.sha1(
                ('ticket|' + str(t.get('no') or '')).encode('utf-8')).hexdigest()[:16]

        old_uid_by_no = {}
        for t in (old_obj.get('tickets') or []):
            if isinstance(t, dict) and t.get('no'):
                old_uid_by_no[str(t['no'])] = _ticket_uid(t)
        replaced = []
        for t in obj.get('tickets', []):
            if not isinstance(t, dict):
                continue
            no = str(t.get('no') or '')
            u = str(t.get('uid') or '').strip()
            if no and no in old_uid_by_no and u and old_uid_by_no[no] != u:
                replaced.append(no)
        if replaced:
            conn.rollback()
            return jsonify({'error': '日志编号被另一条记录占用（%s），已拒绝覆盖，请刷新后重试' %
                                     '、'.join(sorted(replaced)[:5]),
                            'conflict': True, 'replacedNos': sorted(replaced),
                            'rev': cur_rev, 'state': _conflict_state()}), 409
        # 旧数据首次保存时补齐稳定 uid；此后同号覆盖即可被识别并拦截
        for t in obj.get('tickets', []):
            if isinstance(t, dict):
                t['uid'] = _ticket_uid(t)
        # 需求④：配件明细在写库前统一校验 / 规范化（与 state 同一事务）
        parts_err = _validate_state_parts(obj)
        if parts_err:
            conn.rollback()
            return jsonify({'error': parts_err}), 400
        denied = denied_state_fields(user, old_obj, obj, has_old=bool(row))
        if denied:
            conn.rollback()
            return jsonify({'error': '没有权限修改「%s」，请联系管理员开通对应菜单权限'
                                     % '、'.join(denied), 'denied': denied}), 403
        if base_rev is not None and base_rev != cur_rev:
            latest = conn.execute('SELECT json, rev FROM state WHERE id = 1').fetchone()
            try:
                latest_obj = json.loads(latest['json']) if latest else {}
                if not isinstance(latest_obj, dict):
                    latest_obj = {}
            except (ValueError, TypeError):
                latest_obj = {}
            latest_obj = state_for_user(user, latest_obj)
            latest_obj['rev'] = latest['rev'] if latest else 0
            conn.rollback()
            return jsonify({'error': '数据已被其他客户端更新，请刷新后重试',
                            'conflict': True, 'rev': cur_rev, 'state': latest_obj}), 409
        new_rev = cur_rev + 1
        t_start = time.time()
        ts = time.strftime('%Y-%m-%dT%H:%M:%S')
        raw = json.dumps(obj, ensure_ascii=False)
        if row:
            cur = conn.execute('UPDATE state SET json=?, updated_at=?, rev=? '
                               'WHERE id=1 AND rev=?', (raw, ts, new_rev, cur_rev))
            if cur.rowcount != 1:
                conn.rollback()
                return jsonify({'error': '数据已被其他客户端更新，请刷新后重试',
                                'conflict': True, 'rev': cur_rev}), 409
        else:
            conn.execute('INSERT INTO state (id, json, updated_at, rev) VALUES (1, ?, ?, ?)',
                         (raw, ts, new_rev))
        # state JSON 与 mart 表在同一事务中提交：任一步失败就整体回滚。
        # 未变化的业务域不再做全表读取比较；tickets 变化会同时同步配件明细。
        changed_fields = {field for field in ('tickets', 'patrols', 'assets')
                          if not row or old_obj.get(field) != obj.get(field)}
        try:
            stats = mart_sync(conn, obj, changed_fields)
            conn.commit()
        except Exception as e:
            conn.rollback()
            log.exception('保存失败 rev=%d：%s', new_rev, e)
            return jsonify({'error': '保存失败：数据仓库同步未完成，本次修改未生效，请重试'}), 500
        log.info('保存成功 rev=%d 用时=%dms mart=%s', new_rev,
                 int((time.time() - t_start) * 1000),
                 ' '.join('%s(%d改/%d删)' % (k, v[0], v[1]) for k, v in sorted(stats.items())))
    finally:
        conn.close()
    return jsonify({'ok': True, 'rev': new_rev})


# ---------- 每日挂账确认（独立表，只追加、不改业务状态） ----------
# 设计要点：确认 ≠ 处置。点「已知悉」只写 daily_acks，不改 ticket 状态、
# 不产生处置流水、不重置挂账天数、不计入当日工作量、不复制主档。
ACK_SCOPE = 'day'   # day = 一天一次；预留 period 支持三班倒
ACK_MODE = 'any'    # any = 任一当班人员确认即可


def _ack_date(s):
    """确认日期：默认今天，禁止未来日期，非法输入回落今天。"""
    today = time.strftime('%Y-%m-%d')
    s = str(s or '').strip()
    if not s:
        return today
    try:
        datetime.date.fromisoformat(s)
    except ValueError:
        return today
    return s if s <= today else today


def _state_obj(conn):
    row = conn.execute('SELECT json, rev FROM state WHERE id=1').fetchone()
    if not row:
        return {}, 0
    try:
        obj = json.loads(row['json'])
        if not isinstance(obj, dict):
            obj = {}
    except (ValueError, TypeError):
        obj = {}
    return obj, row['rev']


def _duty_of(obj, date):
    """当班名单：settings.schedule[date] 优先，无排班时全部启用工程师兜底。"""
    st = obj.get('settings') or {}
    names = (st.get('schedule') or {}).get(date) or []
    if names:
        return [str(n) for n in names], 'schedule'
    eng = st.get('engineers') or []
    out = [str(e.get('name')) for e in eng
           if isinstance(e, dict) and e.get('name') and e.get('active') is not False]
    return out, 'fallback'


def _carry_items(obj, date, conn):
    """历史未解决事项（兼容旧 waiting + result=unfixed）+ 当日确认状态。"""
    out = []
    for t in obj.get('tickets') or []:
        if not isinstance(t, dict):
            continue
        status = t.get('status')
        if not (status == 'unfixed' or (status == 'waiting' and t.get('result') == 'unfixed')):
            continue
        created = str(t.get('createdAt') or '')[:10]
        if not created or created >= date:
            continue
        since = str(t.get('unfixedSince') or created)[:10]
        try:
            days = max(0, (datetime.date.fromisoformat(date) - datetime.date.fromisoformat(since)).days)
        except ValueError:
            days = 0
        hist = t.get('handlingRecords') or []
        last = hist[-1] if hist and isinstance(hist[-1], dict) else {}
        out.append({
            'no': t.get('no') or '', 'room': t.get('room') or '',
            'fault': t.get('fault') or '', 'unfixedSince': since, 'days': days,
            'lastHandling': str(last.get('action') or t.get('action') or '')[:120],
            'lastBy': str(last.get('byName') or t.get('assignee') or ''),
            'count': len(hist),
        })
    ack_rows = conn.execute(
        'SELECT ticket_no, ack_name, ack_at, source, late, late_reason FROM daily_acks '
        'WHERE date=? AND period=?', (date, 'all')).fetchall()
    acks = dict((r['ticket_no'], r) for r in ack_rows)
    for it in out:
        a = acks.get(it['no'])
        it['ackState'] = 'confirmed' if a else 'pending'
        if a:
            it['ackBy'] = a['ack_name']
            it['ackAt'] = a['ack_at']
            it['ackSource'] = a['source']
            it['late'] = bool(a['late'])
            it['lateReason'] = (a['late_reason'] if 'late_reason' in a.keys() else '') or ''
    out.sort(key=lambda x: (-x['days'], x['no']))
    duty, duty_source = _duty_of(obj, date)
    return out, duty, duty_source


def _ack_identity(conn, user, duty, duty_source):
    """成功返回 (工程师姓名, None)；拒绝返回 (None, 403 文案)。"""
    row = conn.execute('SELECT display_name, engineer_name, is_admin FROM users WHERE name=?',
                       (user,)).fetchone()
    is_admin = bool(row and row['is_admin'])
    bound = str((row['engineer_name'] if row else '') or '').strip()
    if is_admin:
        return (bound or str((row['display_name'] if row else '') or user)), None
    if not bound:
        return None, '账号未绑定工程师姓名，请联系管理员在「基础配置 → 用户管理」中绑定'
    if duty_source == 'schedule' and duty and bound not in duty:
        return None, '今日当班人员为：%s' % '、'.join(duty)
    return bound, None


def _ack_insert(conn, date, no, user, name, duty_source, source, late=0, reason=''):
    cur = conn.execute(
        'INSERT OR IGNORE INTO daily_acks '
        '(date, period, ticket_no, ack_user, ack_name, duty_source, ack_at, source, late, late_reason, ip) '
        'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
        (date, 'all', no, user, name, duty_source, _now_iso(), source,
         1 if late else 0, str(reason or '')[:200], _audit_ip()))
    return cur.rowcount


def _ack_engineer_names(obj):
    # 注意：模块后段已有同名无参 _engineer_names()，此处必须换名避免被覆盖
    return [str(e.get('name')) for e in ((obj.get('settings') or {}).get('engineers') or [])
            if isinstance(e, dict) and e.get('name') and e.get('active') is not False]


@app.route('/api/users/<name>/engineer', methods=['PUT'])
@require_auth
def bind_engineer(user, name):
    """管理员把登录账号绑定到「工程师名单」里的真实姓名。"""
    if not is_admin_user(user):
        return jsonify({'error': '仅管理员可绑定工程师姓名'}), 403
    data = request.get_json(force=True, silent=True) or {}
    engineer = str(data.get('engineerName') or '').strip()
    conn = get_db()
    try:
        obj, _ = _state_obj(conn)
        if engineer and engineer not in _ack_engineer_names(obj):
            conn.close()
            return jsonify({'error': '「%s」不在启用的工程师名单中' % engineer}), 400
        cur = conn.execute('UPDATE users SET engineer_name=? WHERE name=?',
                           (engineer or None, name))
        if cur.rowcount != 1:
            conn.close()
            return jsonify({'error': '账号不存在：%s' % name}), 404
        conn.commit()
        audit_write(user, '用户', '绑定工程师', name, engineer or '解除绑定')
        return jsonify({'ok': True, 'name': name, 'engineerName': engineer})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.route('/api/daily-acks/bindings', methods=['GET'])
@require_auth
def daily_acks_bindings(user):
    if not is_admin_user(user):
        return jsonify({'error': '仅管理员可查看绑定情况'}), 403
    conn = get_db()
    try:
        obj, _ = _state_obj(conn)
        rows = conn.execute('SELECT name, display_name, engineer_name, is_admin FROM users '
                            'ORDER BY name').fetchall()
        return jsonify({'engineers': _ack_engineer_names(obj),
                        'users': [{'name': r['name'], 'displayName': r['display_name'] or '',
                                   'engineerName': r['engineer_name'] or '',
                                   'isAdmin': bool(r['is_admin'])} for r in rows]})
    finally:
        conn.close()


@app.route('/api/daily-acks', methods=['GET'])
@require_auth
def daily_acks_list(user):
    date = _ack_date(request.args.get('date'))
    conn = get_db()
    try:
        obj, _ = _state_obj(conn)
        items, duty, src = _carry_items(obj, date, conn)
        pending = sum(1 for i in items if i['ackState'] == 'pending')
        return jsonify({'date': date, 'duty': duty, 'dutySource': src,
                        'scope': ACK_SCOPE, 'mode': ACK_MODE,
                        'pending': pending, 'confirmed': len(items) - pending,
                        'items': items})
    finally:
        conn.close()


@app.route('/api/daily-acks/ack', methods=['POST'])
@require_auth
@require_perm('daily-log')
def daily_acks_ack(user):
    data = request.get_json(force=True, silent=True) or {}
    today = time.strftime('%Y-%m-%d')
    date = _ack_date(data.get('date'))
    # P2：页面日期与服务端日期不一致时，明确返回服务端日期让前端对齐后重试。
    # 白名单与当班校验逻辑不变，仅文案与响应字段业务化。
    if date != today:
        return jsonify({'error': '页面日期与服务端不一致，已对齐到 %s，请重试' % today,
                        'serverDate': today, 'code': 'DATE_MISMATCH'}), 400
    items = data.get('items')
    if not isinstance(items, list) or not items:
        return jsonify({'error': '请至少选择一条待确认记录'}), 400
    items = [str(x).strip() for x in items if str(x).strip()][:200]
    if not items:
        return jsonify({'error': '请至少选择一条待确认记录'}), 400
    # 前端 B8 起批量改为逐条提交；允许显式带 source=batch 保留「批量」来源语义。
    req_source = str(data.get('source') or '').strip()
    source = 'batch' if (len(items) > 1 or req_source == 'batch') else 'manual'
    conn = get_db()
    try:
        obj, _ = _state_obj(conn)
        carry, duty, src = _carry_items(obj, date, conn)
        allowed = set(i['no'] for i in carry)
        unknown = [n for n in items if n not in allowed]
        if unknown:
            # Q2-2：改成用户能看懂的业务语言，并带服务端日期便于前端刷新清单。
            return jsonify({'error': '该记录今日无需确认（待跟进 / 当天新建 / 已结案），'
                                    '请从「遗留未结」区确认：%s' % '、'.join(unknown[:5]),
                            'serverDate': date, 'code': 'NOT_IN_CARRY',
                            'unknown': unknown[:5]}), 400
        name, err = _ack_identity(conn, user, duty, src)
        if err:
            return jsonify({'error': err}), 403
        conn.execute('BEGIN IMMEDIATE')
        inserted = sum(_ack_insert(conn, date, n, user, name, src, source) for n in items)
        conn.commit()
        audit_write(user, '日志', '批量已知悉' if len(items) > 1 else '已知悉',
                    '、'.join(items[:10]),
                    '日期 %s；共 %d 条（新增 %d，重复 %d）；当班来源 %s'
                    % (date, len(items), inserted, len(items) - inserted, src))
        return jsonify({'ok': True, 'inserted': inserted, 'skipped': len(items) - inserted})
    except sqlite3.OperationalError as e:
        conn.rollback()
        return jsonify({'error': '确认失败，本次修改已回滚：%s' % e}), 500
    finally:
        conn.close()


@app.route('/api/daily-acks/late', methods=['POST'])
@require_auth
def daily_acks_late(user):
    if not is_admin_user(user):
        return jsonify({'error': '仅管理员可补录确认'}), 403
    data = request.get_json(force=True, silent=True) or {}
    date = _ack_date(data.get('date'))
    no = str(data.get('no') or '').strip()
    reason = str(data.get('reason') or '').strip()
    if not no or not reason:
        return jsonify({'error': '补录必须填写记录编号与原因'}), 400
    conn = get_db()
    try:
        obj, _ = _state_obj(conn)
        carry, duty, src = _carry_items(obj, date, conn)
        if no not in set(i['no'] for i in carry):
            return jsonify({'error': '该记录不在当日遗留清单中'}), 400
        row = conn.execute('SELECT display_name, engineer_name FROM users WHERE name=?', (user,)).fetchone()
        name = str((row['engineer_name'] if row and row['engineer_name'] else
                    (row['display_name'] if row else '') or user))
        conn.execute('BEGIN IMMEDIATE')
        inserted = _ack_insert(conn, date, no, user, name, src, 'manual', 1, reason)
        conn.commit()
        audit_write(user, '日志', '补录确认', no, '日期 %s；原因：%s' % (date, reason[:200]))
        return jsonify({'ok': True, 'inserted': inserted, 'late': True})
    except sqlite3.OperationalError as e:
        conn.rollback()
        return jsonify({'error': '补录失败，已回滚：%s' % e}), 500
    finally:
        conn.close()


@app.route('/api/daily-acks/stats', methods=['GET'])
@require_auth
def daily_acks_stats(user):
    if not is_admin_user(user):
        return jsonify({'error': '仅管理员可查看值守统计'}), 403
    date_from = _ack_date(request.args.get('from') or time.strftime('%Y-%m-01'))
    date_to = _ack_date(request.args.get('to'))
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    conn = get_db()
    try:
        rows = conn.execute(
            'SELECT date, COUNT(*) AS n, SUM(CASE WHEN late=1 THEN 1 ELSE 0 END) AS late '
            'FROM daily_acks WHERE date BETWEEN ? AND ? GROUP BY date ORDER BY date',
            (date_from, date_to)).fetchall()
        by_date = dict((r['date'], {'confirmed': r['n'], 'late': r['late']}) for r in rows)
        obj, _ = _state_obj(conn)
        carry, duty, src = _carry_items(obj, date_to, conn)
        days, d, end = [], datetime.date.fromisoformat(date_from), datetime.date.fromisoformat(date_to)
        while d <= end and len(days) <= 62:
            key = d.isoformat()
            expected = sum(1 for i in carry if i['unfixedSince'] <= key)
            got = by_date.get(key, {}).get('confirmed', 0)
            days.append({'date': key, 'expected': expected, 'confirmed': got,
                         'missed': max(0, expected - got)})
            d += datetime.timedelta(days=1)
        top = sorted(carry, key=lambda x: -x['days'])[:10]
        return jsonify({'from': date_from, 'to': date_to, 'byDate': days,
                        'top': [{'no': i['no'], 'room': i['room'], 'days': i['days']} for i in top],
                        'duty': duty, 'dutySource': src,
                        'note': 'expected 按当前遗留清单的挂账起始日回溯估算'})
    finally:
        conn.close()


@app.route('/api/tickets/<no>/handling', methods=['POST'])
@require_auth
@require_perm('daily-log', 'log-entry', 'tickets')
def ticket_handling(user, no):
    """原子追加处置流水：状态变更、流水、rev、mart 同步在同一事务内完成。"""
    data = request.get_json(force=True, silent=True) or {}
    result = str(data.get('result') or '')
    if result not in ('fixed', 'unfixed', 'follow'):
        return jsonify({'error': '处理结果必须为 fixed / unfixed / follow'}), 400
    if result == 'follow' and not str(data.get('followUpDate') or '').strip():
        return jsonify({'error': '待跟进必须填写预计跟进日'}), 400
    base_rev = data.get('baseRev')
    today = time.strftime('%Y-%m-%d')
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        obj, cur_rev = _state_obj(conn)
        if base_rev is not None and base_rev != cur_rev:
            conn.rollback()
            return jsonify({'error': '数据已被其他客户端更新，请刷新后重试',
                            'conflict': True, 'rev': cur_rev}), 409
        t = next((x for x in (obj.get('tickets') or [])
                  if isinstance(x, dict) and x.get('no') == no), None)
        if not t:
            conn.rollback()
            return jsonify({'error': '记录不存在：%s' % no}), 404
        if t.get('locked') or t.get('status') in ('closed', 'cancelled'):
            conn.rollback()
            return jsonify({'error': '该记录已结案并锁定，如需更改请联系管理员走「更正」'}), 403
        # 登录态身份：byUser 永远是真实登录账号，前端传值无效（反伪造底线）。
        row = conn.execute('SELECT display_name, engineer_name FROM users WHERE name=?',
                           (user,)).fetchone()
        bound_name = str((row['engineer_name'] if row and row['engineer_name'] else '') or '').strip()
        display_name = str((row['display_name'] if row and row['display_name'] else '') or '').strip()
        by_display = display_name or user
        login_name = bound_name or by_display

        # B15/Q-C-A：业务处理人由前端下拉选定，只覆盖「本次这条流水」的处理人字段。
        # 老客户端（beta.2）不传 handlerName → 退回登录态身份，保证混版兼容。
        # 主档 assignee = 原责任人永久锁定；历史流水一条不动。
        handler_name = str(data.get('handlerName') or '').strip()[:50]
        duty_names, duty_source = _duty_of(obj, today)
        prev_handler = str(t.get('lastHandledBy') or t.get('assignee') or '').strip()
        handler_from_duty = False
        if handler_name:
            if handler_name not in duty_names and handler_name != prev_handler:
                conn.rollback()
                return jsonify({'error': '本次处理人必须从当天排班人员中选择；'
                                         '当天未排班时可选全部启用工程师',
                                'duty': duty_names, 'code': 'HANDLER_NOT_IN_DUTY'}), 400
            handler_from_duty = handler_name in duty_names
            by_name = handler_name
        else:
            by_name = login_name
        next_assignee = str(data.get('nextAssignee') or data.get('assignee') or '').strip()[:50]
        # 需求④：本次处置携带的配件明细（未传则保留历史 parts 文本不动）
        items, parts_err = _normalize_parts_items(data.get('partsItems'), obj)
        if parts_err:
            conn.rollback()
            return jsonify({'error': parts_err}), 400
        parts_text = (_parts_text(items) if items else
                      ('' if 'partsItems' in data else str(data.get('parts') or t.get('parts') or '')))
        seq = int(t.get('handlingSeq') or 0) + 1
        action = str(data.get('action') or '')[:500]
        rec = {
            'seq': seq, 'at': _now_iso(), 'date': today,
            'byUser': user, 'byName': by_name,
            'byDisplayName': by_display, 'bound': bool(bound_name),
            'handlerName': by_name, 'handlerFromDuty': handler_from_duty,
            'loginName': login_name,
            'nextAssignee': next_assignee,
            'assignee': next_assignee,   # 兼容键：语义为「后续责任人 / 改派」
            'helpers': str(data.get('helpers') or ''),
            'result': result, 'action': action,
            'detail': str(data.get('detail') or '')[:1000],
            'parts': parts_text, 'partsItems': items,
            'followUpDate': str(data.get('followUpDate') or ''),
            'followUpPlan': str(data.get('followUpPlan') or '')[:500],
            'fromStatus': t.get('status') or '',
            'toStatus': 'closed' if result == 'fixed' else result,
            'type': 'handling', 'migrated': False,
        }
        t.setdefault('handlingRecords', []).append(rec)
        t['handlingSeq'] = seq
        t['currentResult'] = result
        t['lastHandledAt'] = rec['at']
        t['lastHandledBy'] = by_name
        if result == 'fixed':
            t['status'] = 'closed'
            t['locked'] = True
            t['closedAt'] = rec['at']
            t['solved'] = True
        elif result == 'unfixed':
            t['status'] = 'unfixed'
            t['locked'] = False
            t['closedAt'] = ''
            t['solved'] = False
            if not t.get('unfixedSince'):
                t['unfixedSince'] = today
        else:
            t['status'] = 'follow'
            t['locked'] = False
            t['closedAt'] = ''
            t['solved'] = False
            t['followUpDate'] = rec['followUpDate']
            t['followUpPlan'] = rec['followUpPlan']
        # 兼容旧字段：mart / 报表 / 导出仍读 action / result。
        # 注意：assignee 是「原责任人」，此处刻意不写，任何再次处置都不得覆盖。
        t['result'] = result
        t['action'] = action
        t['helpers'] = rec['helpers']
        t['detail'] = rec['detail']
        t['parts'] = parts_text
        if 'partsItems' in data:
            t['partsItems'] = items
        if not isinstance(t.get('timeline'), list):
            t['timeline'] = []
        t['timeline'].append({'at': rec['at'],
                              'text': '再次处置 · 第 %d 次 · 处理人：%s：%s' %
                                      (seq, by_name, action or '现场处理'),
                              'by': by_name, 'type': 'handling'})
        new_rev = cur_rev + 1
        cur = conn.execute('UPDATE state SET json=?, updated_at=?, rev=? WHERE id=1 AND rev=?',
                           (json.dumps(obj, ensure_ascii=False), rec['at'], new_rev, cur_rev))
        if cur.rowcount != 1:
            conn.rollback()
            return jsonify({'error': '数据已被其他客户端更新，请刷新后重试',
                            'conflict': True, 'rev': cur_rev}), 409
        mart_sync(conn, obj, {'tickets'})
        # D5：当日填了处置结果，自动带出一条确认，避免重复点两次
        if result != 'fixed':
            _ack_insert(conn, today, no, user, by_name,
                        _duty_of(obj, today)[1], 'from_handling')
        conn.commit()
        label = {'fixed': '已修复', 'unfixed': '未解决', 'follow': '待跟进'}[result]
        audit_write(user, '日志', '再次填报处理结果', no,
                    '第 %d 次处置；处理人：%s（登录人：%s）；结论：%s；%s' %
                    (seq, by_name, user, label, action[:100]))
        return jsonify({'ok': True, 'rev': new_rev, 'handlingSeq': seq,
                        'status': t['status'], 'result': result, 'handling': rec})
    except sqlite3.OperationalError as e:
        conn.rollback()
        return jsonify({'error': '保存失败，本次修改已回滚：%s' % e}), 500
    finally:
        conn.close()


# ---------- CSV 导出（服务端按 GB18030 生成，Excel 双击打开不乱码） ----------
@app.route('/api/export/csv', methods=['POST'])
@require_auth
@require_perm('data', 'tickets', 'reports')
def export_csv(user):
    data = request.get_json(force=True, silent=True) or {}
    rows = data.get('rows')
    if not isinstance(rows, list):
        return jsonify({'error': '导出数据格式不正确'}), 400
    if len(rows) > 20000:
        return jsonify({'error': '导出数据过大，请缩小时间范围后重试'}), 400
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\r\n')
    for row in rows:
        if not isinstance(row, (list, tuple)):
            return jsonify({'error': '导出数据格式不正确'}), 400
        writer.writerow(['' if c is None else str(c)[:10000] for c in row])
    body = buf.getvalue().encode('gb18030', errors='replace')
    filename = str(data.get('filename') or 'export.csv')
    resp = Response(body, mimetype='text/csv')
    resp.headers['Content-Type'] = 'text/csv; charset=gb18030'
    resp.headers['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote(filename)
    return resp


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        row = auth_user()
        if not row:
            abort(401)
        blocked = _must_change_block(row)
        if blocked is not None:
            return blocked
        user = row['name']
        if not is_admin_user(user):
            return jsonify({'error': '仅管理员可执行此操作'}), 403
        return fn(user, *args, **kwargs)
    return wrapper


@app.route('/api/assets/bulk-delete', methods=['POST'])
@require_admin
def bulk_delete_assets(admin):
    """管理员在服务端最新状态上原子删除教室或设备，避免整包写回覆盖并发修改。"""
    data = request.get_json(force=True, silent=True) or {}
    target = data.get('target')
    ids = data.get('ids')
    if target not in ('rooms', 'devices'):
        return jsonify({'error': '删除目标不正确'}), 400
    if ids is not None and (not isinstance(ids, list) or
                            any(not isinstance(x, str) or not x for x in ids)):
        return jsonify({'error': '删除编号列表不正确'}), 400
    if isinstance(ids, list) and len(ids) > 10000:
        return jsonify({'error': '单次删除数量过多'}), 400
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT json, rev FROM state WHERE id=1').fetchone()
        if not row:
            conn.rollback()
            return jsonify({'error': '业务数据尚未初始化'}), 400
        try:
            obj = json.loads(row['json'])
            if not isinstance(obj, dict):
                obj = {}
        except (ValueError, TypeError):
            obj = {}
        if target == 'rooms':
            settings = obj.get('settings')
            if not isinstance(settings, dict):
                settings = {}
                obj['settings'] = settings
            rows = settings.get('rooms')
            if not isinstance(rows, list):
                rows = []
            id_key = 'no'
        else:
            assets = obj.get('assets')
            if not isinstance(assets, dict):
                assets = {}
                obj['assets'] = assets
            rows = assets.get('devices')
            if not isinstance(rows, list):
                rows = []
            id_key = 'id'
        if ids is None:
            kept = []
        else:
            selected = set(ids)
            kept = [x for x in rows if not isinstance(x, dict) or str(x.get(id_key) or '') not in selected]
        deleted = len(rows) - len(kept)
        if not deleted:
            conn.rollback()
            return jsonify({'ok': True, 'deleted': 0, 'rev': row['rev']})
        if target == 'rooms':
            obj['settings']['rooms'] = kept
        else:
            obj['assets']['devices'] = kept
        new_rev = row['rev'] + 1
        conn.execute('UPDATE state SET json=?, updated_at=?, rev=? WHERE id=1 AND rev=?',
                     (json.dumps(obj, ensure_ascii=False), time.strftime('%Y-%m-%dT%H:%M:%S'),
                      new_rev, row['rev']))
        stats = mart_sync(conn, obj, {'assets'} if target == 'devices' else set())
        conn.commit()
        log.info('批量删除 %s：%d 条 rev=%d mart=%s', target, deleted, new_rev, stats)
    except Exception as e:
        conn.rollback()
        log.exception('批量删除失败：%s', e)
        return jsonify({'error': '删除失败，数据未变更，请重试'}), 500
    finally:
        conn.close()
    label = '教室' if target == 'rooms' else '设备'
    detail = '删除 %d 条%s' % (deleted, label)
    if ids:
        detail += '（' + '、'.join(ids[:20]) + (' 等' if len(ids) > 20 else '') + '）'
    audit_write(admin, '配置', '批量删除' + label, '', detail)
    return jsonify({'ok': True, 'deleted': deleted, 'rev': new_rev})


# ---------- 数据备份 / 恢复（仅管理员） ----------
BACKUP_DIR = os.path.join(os.path.dirname(DB), 'backups')
MAX_BACKUPS = 20          # 服务器端保留的最近自动备份份数（滚动清理）
SQLITE_MAGIC = b'SQLite format 3\x00'


# ---------- 审计日志 ----------
MAX_AUDIT_ROWS = 200000   # 超过后自动清理最旧的记录，避免数据库无限增长
# 客户端只能写入其业务权限范围内的审计类别；用户/系统/登录类仅管理员可写（登录日志由服务端产生）
AUDIT_CATEGORY_PERMS = {
    '页面': (),
    '登录': None,
    '日志': ('intake', 'daily-log', 'log-entry', 'tickets', 'patrol'),
    '工单': ('intake', 'daily-log', 'tickets', 'patrol'),
    '巡视': ('patrol', 'daily-log'),
    '配置': ('settings', 'assets'),
    '数据': ('data',),
    '知识库': ('kb',),
    '用户': None,
    '系统': None,
}
AUDIT_CATEGORIES = ['登录', '页面', '日志', '工单', '巡视', '配置', '数据', '知识库', '用户', '系统']


def _audit_ip():
    raw = request.headers.get('X-Forwarded-For') or request.remote_addr or ''
    return str(raw).split(',')[0].strip()[:64]


def audit_write(user, category, action, target='', detail=''):
    """写入一条审计记录（任何异常都不影响主流程）。"""
    try:
        conn = get_db()
        conn.execute('INSERT INTO audit_logs (ts, user, category, action, target, detail, ip, ua) '
                     'VALUES (?,?,?,?,?,?,?,?)',
                     (time.strftime('%Y-%m-%dT%H:%M:%S'), str(user or '匿名')[:64],
                      str(category or '系统')[:16], str(action or '')[:64],
                      str(target or '')[:200], str(detail or '')[:2000],
                      _audit_ip(), str(request.headers.get('User-Agent', ''))[:300]))
        cnt = conn.execute('SELECT COUNT(*) FROM audit_logs').fetchone()[0]
        if cnt > MAX_AUDIT_ROWS:
            conn.execute('DELETE FROM audit_logs WHERE id IN '
                         '(SELECT id FROM audit_logs ORDER BY id ASC LIMIT ?)', (cnt - MAX_AUDIT_ROWS,))
        conn.commit()
        conn.close()
    except Exception:
        pass


def _write_backup(dest_path):
    """用 SQLite 在线备份 API 生成一致性快照（备份期间不阻塞读写）。"""
    src = sqlite3.connect(DB, timeout=10)
    try:
        src.execute('PRAGMA busy_timeout=10000')
        dst = sqlite3.connect(dest_path, timeout=10)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _backup_files():
    """返回备份目录内的备份文件（新的在前）。"""
    try:
        names = [n for n in os.listdir(BACKUP_DIR)
                 if n.endswith('.db') and (n.startswith('dhu_ops_backup_') or n.startswith('pre_restore_'))]
    except OSError:
        return []
    items = []
    for n in names:
        p = os.path.join(BACKUP_DIR, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        items.append({'name': n, 'size': st.st_size,
                      'time': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime)),
                      'auto': n.startswith('pre_restore_')})
    items.sort(key=lambda x: x['name'], reverse=True)
    return items


@app.route('/api/backups')
@require_admin
def list_backups(_admin):
    return jsonify({'dir': BACKUP_DIR, 'files': _backup_files()})


@app.route('/api/backup', methods=['POST'])
@require_admin
def create_backup(_admin):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    fname = 'dhu_ops_backup_%s.db' % time.strftime('%Y%m%d_%H%M%S')
    fpath = os.path.join(BACKUP_DIR, fname)
    try:
        _write_backup(fpath)
    except Exception as e:
        log.exception('创建备份失败：%s', e)
        return jsonify({'error': '备份失败：%s' % e}), 500
    # 滚动清理：手动备份只保留最近 MAX_BACKUPS 份（恢复前自动备份 pre_restore_* 不清理）
    manuals = [f for f in _backup_files() if not f['auto']]
    for old in manuals[MAX_BACKUPS:]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old['name']))
        except OSError:
            pass
    with open(fpath, 'rb') as f:
        body = f.read()
    resp = Response(body, mimetype='application/octet-stream')
    resp.headers['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote(fname)
    resp.headers['X-Backup-Name'] = quote(fname)
    resp.headers['X-Backup-Path'] = quote(fpath)
    resp.headers['Access-Control-Expose-Headers'] = 'X-Backup-Name, X-Backup-Path'
    audit_write(_admin, '数据', '创建数据库备份', fname, '生成数据库完整快照，可用于故障恢复')
    log.info('创建备份成功 file=%s size=%d', fname, len(body))
    return resp


@app.route('/api/backup/restore', methods=['POST'])
@require_admin
def restore_backup(_admin):
    f = request.files.get('file')
    if not f:
        return jsonify({'error': '请选择要恢复的备份文件（.db）'}), 400
    data = f.read()
    if len(data) < 512 or not data.startswith(SQLITE_MAGIC):
        return jsonify({'error': '文件不是有效的 SQLite 数据库备份'}), 400
    tmp = DB + '.restore_tmp'
    with open(tmp, 'wb') as out:
        out.write(data)
    # 校验关键表结构，避免恢复到不相关的数据库文件
    try:
        conn = sqlite3.connect(tmp)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        if 'state' not in tables or 'users' not in tables:
            raise ValueError('缺少 state / users 表')
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify({'error': '备份文件校验失败：%s' % e}), 400
    # 恢复前自动为当前数据留一份兜底备份
    os.makedirs(BACKUP_DIR, exist_ok=True)
    safety = os.path.join(BACKUP_DIR, 'pre_restore_%s.db' % time.strftime('%Y%m%d_%H%M%S'))
    try:
        _write_backup(safety)
    except Exception:
        pass
    # 用 SQLite 在线备份 API 覆盖当前库（而不是直接替换文件）：
    # WAL 模式下直接 os.replace 会遗留旧库的 -wal/-shm，导致恢复后数据错乱。
    try:
        src = sqlite3.connect(tmp)
        try:
            dst = sqlite3.connect(DB, timeout=10)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except Exception as e:
        log.exception('恢复数据库失败：%s', e)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify({'error': '恢复数据库失败：%s' % e}), 500
    try:
        os.remove(tmp)
    except OSError:
        pass
    init_db()  # 兼容旧版本备份：补齐缺失的表 / 列
    audit_write(_admin, '数据', '恢复数据库备份', str(f.filename or ''), '从备份文件恢复数据库；恢复前已自动备份当前数据为「' + os.path.basename(safety) + '」')
    log.warning('恢复数据库完成 file=%s safety=%s', f.filename, os.path.basename(safety))
    return jsonify({'ok': True, 'safety': safety,
                    'message': '恢复完成。当前所有登录会话已失效，请使用备份中的账号重新登录。'})


def _user_permissions_map(conn):
    m = {}
    for r in conn.execute('SELECT user_name, permission FROM user_permissions'):
        m.setdefault(r['user_name'], []).append(r['permission'])
    return m


def _user_groups_map(conn):
    m = {}
    for r in conn.execute('SELECT gm.user_name, g.id, g.name '
                          'FROM group_members gm JOIN user_groups g ON g.id = gm.group_id'):
        m.setdefault(r['user_name'], []).append({'id': r['id'], 'name': r['name']})
    return m


def _group_permissions_map(conn):
    m = {}
    for r in conn.execute('SELECT group_id, permission FROM group_permissions'):
        m.setdefault(r['group_id'], []).append(r['permission'])
    return m


@app.route('/api/permissions')
@require_auth
def list_permissions(_user):
    return jsonify({'permissions': PERMISSIONS})


def _engineer_names():
    """基础配置 · 工程师名单中的姓名集合（账号用户名的合法取值来源）。"""
    conn = get_db()
    row = conn.execute('SELECT json FROM state WHERE id = 1').fetchone()
    conn.close()
    if not row:
        return set()
    try:
        engs = (json.loads(row['json']).get('settings') or {}).get('engineers') or []
    except Exception:
        return set()
    return set(str(e.get('name', '')).strip() for e in engs
               if isinstance(e, dict) and str(e.get('name', '')).strip())


@app.route('/api/users')
@require_admin
def list_users(_admin):
    conn = get_db()
    rows = conn.execute('SELECT name, display_name, role, is_admin, active FROM users ORDER BY name').fetchall()
    perm_map = _user_permissions_map(conn)
    group_map = _user_groups_map(conn)
    out = []
    for r in rows:
        u = safe_user_row(r)
        u['permissions'] = sorted(perm_map.get(r['name'], []))
        u['groups'] = group_map.get(r['name'], [])
        out.append(u)
    conn.close()
    return jsonify({'users': out})


@app.route('/api/users', methods=['POST'])
@require_admin
def create_user(_admin):
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get('name', '')).strip()
    pwd = str(data.get('pwd', ''))
    role = str(data.get('role', '')).strip() or '工程师'
    display_name = str(data.get('display_name', '')).strip() or name
    if not name or not pwd:
        return jsonify({'error': '登录名和密码不能为空'}), 400
    if not valid_login_name(name):
        return jsonify({'error': '登录名只能使用英文、数字、点、下划线或短横（不超过32字符）'}), 400
    if len(display_name) > 32:
        return jsonify({'error': '用户名过长'}), 400
    err = validate_password(pwd, name)
    if err:
        return jsonify({'error': err}), 400
    # 用户名必须取自「基础配置 · 工程师名单」，账号数量与工程师一一对应
    if display_name not in _engineer_names():
        return jsonify({'error': '用户名必须是「基础配置 · 工程师名单」中的姓名，请先添加该工程师'}), 400
    conn = get_db()
    lic_max = int(license_status().get('max_users') or 0)
    if lic_max > 0:
        used = conn.execute('SELECT COUNT(*) FROM users WHERE active=1').fetchone()[0]
        if int(used or 0) >= lic_max:
            conn.close()
            return jsonify({'error': '当前授权最多支持 %d 个启用账号，已达到上限；请停用不用的账号或升级授权' % lic_max}), 403
    if conn.execute('SELECT 1 FROM users WHERE name=?', (name,)).fetchone():
        conn.close()
        return jsonify({'error': '登录名已存在'}), 400
    if conn.execute('SELECT 1 FROM users WHERE display_name=?', (display_name,)).fetchone():
        conn.close()
        return jsonify({'error': '「%s」已有登录账号，请直接编辑该账号' % display_name}), 400
    salt = secrets.token_hex(16)
    conn.execute('INSERT INTO users (name, pwd_hash, salt, role, is_admin, active, display_name) '
                 'VALUES (?,?,?,?,0,1,?)', (name, hash_pwd(salt, pwd), salt, role, display_name))
    conn.commit()
    conn.close()
    audit_write(_admin, '用户', '新增用户', name, '用户名 ' + display_name + '；角色 ' + role + '；初始密码已设置')
    return jsonify({'ok': True, 'name': name})


@app.route('/api/users/<name>', methods=['PUT'])
@require_admin
def update_user(_admin, name):
    data = request.get_json(force=True, silent=True) or {}
    conn = get_db()
    row = conn.execute('SELECT role, display_name, active, is_admin FROM users WHERE name=?', (name,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': '用户不存在'}), 404
    if data.get('active') and not row['active']:
        lic_max = int(license_status().get('max_users') or 0)
        if lic_max > 0:
            used = conn.execute('SELECT COUNT(*) FROM users WHERE active=1').fetchone()[0]
            if int(used or 0) >= lic_max:
                conn.close()
                return jsonify({'error': '当前授权最多支持 %d 个启用账号，已达到上限；请先停用其他账号或升级授权' % lic_max}), 403
    fields = []
    values = []
    if 'role' in data:
        fields.append('role=?'); values.append(str(data['role']).strip() or '工程师')
    if 'display_name' in data:
        dn = str(data['display_name']).strip()
        if not dn or len(dn) > 32:
            conn.close()
            return jsonify({'error': '用户名不能为空且不超过32字符'}), 400
        # 不改动用户名时放行（兼容工程师已从名单移除的存量账号）；改动则必须取自工程师名单
        if name != 'admin' and dn != (row['display_name'] or ''):
            if dn not in _engineer_names():
                conn.close()
                return jsonify({'error': '用户名必须是「基础配置 · 工程师名单」中的姓名，请先添加该工程师'}), 400
            if conn.execute('SELECT 1 FROM users WHERE display_name=? AND name<>?',
                            (dn, name)).fetchone():
                conn.close()
                return jsonify({'error': '「%s」已有登录账号，请直接编辑该账号' % dn}), 400
        fields.append('display_name=?'); values.append(dn)
    if 'active' in data:
        fields.append('active=?'); values.append(1 if data['active'] else 0)
    if 'is_admin' in data and name != 'admin':
        conn.close()
        return jsonify({'error': '系统只允许一个超级管理员（内置 admin），其他账号不能设置管理员标记'}), 400
    if data.get('pwd'):
        new_pwd = str(data['pwd'])
        err = validate_password(new_pwd, name)
        if err:
            conn.close()
            return jsonify({'error': err}), 400
        salt = secrets.token_hex(16)
        fields.append('salt=?'); values.append(salt)
        fields.append('pwd_hash=?'); values.append(hash_pwd(salt, new_pwd))
        # 管理员重置他人密码：下次登录强制改密；重置自己则保持当前会话不被踢
        fields.append('must_change_pwd=?'); values.append(0 if name == _admin else 1)
    # 禁止把自己降级为非管理员，避免把自己锁在门外
    if name == _admin and 'is_admin' in data and not data['is_admin']:
        conn.close()
        return jsonify({'error': '不能取消自己的管理员权限'}), 400
    if fields:
        values.append(name)
        conn.execute('UPDATE users SET ' + ','.join(fields) + ' WHERE name=?', values)
        if data.get('pwd'):
            # 密码被重置后旧会话立即失效（重置自己时保留当前会话）
            if name == _admin:
                conn.execute('DELETE FROM sessions WHERE name=? AND token<>?', (name, bearer_token() or ''))
            else:
                conn.execute('DELETE FROM sessions WHERE name=?', (name,))
        conn.commit()
    conn.close()
    changes = []
    if 'role' in data:
        new_role = str(data['role']).strip() or '工程师'
        if (row['role'] or '') != new_role:
            changes.append('角色 ' + (row['role'] or '未设置') + ' → ' + new_role)
    if 'display_name' in data:
        new_dn = str(data['display_name']).strip()
        if (row['display_name'] or '') != new_dn:
            changes.append('用户名 ' + (row['display_name'] or row['name']) + ' → ' + new_dn)
    if 'active' in data and bool(row['active']) != bool(data['active']):
        changes.append('账号状态 ' + ('启用' if row['active'] else '停用') + ' → ' + ('启用' if data['active'] else '停用'))
    if 'is_admin' in data and name != 'admin' and bool(row['is_admin']) != bool(data['is_admin']):
        changes.append('账号类型 ' + ('管理员' if row['is_admin'] else '普通用户') + ' → ' + ('管理员' if data['is_admin'] else '普通用户'))
    if data.get('pwd'):
        changes.append('已重置登录密码')
    audit_write(_admin, '用户', '修改用户', name, '；'.join(changes) if changes else '账号资料未发生变化')
    return jsonify({'ok': True})


@app.route('/api/users/<name>', methods=['DELETE'])
@require_admin
def delete_user(_admin, name):
    if name == _admin:
        return jsonify({'error': '不能删除自己'}), 400
    if name == 'admin':
        return jsonify({'error': '不能删除内置管理员账号'}), 400
    conn = get_db()
    conn.execute('DELETE FROM users WHERE name=?', (name,))
    conn.execute('DELETE FROM user_permissions WHERE user_name=?', (name,))
    conn.execute('DELETE FROM group_members WHERE user_name=?', (name,))
    conn.execute('DELETE FROM sessions WHERE name=?', (name,))
    conn.commit()
    conn.close()
    audit_write(_admin, '用户', '删除用户', name, '已清除该账号的菜单权限、用户组归属与登录状态')
    return jsonify({'ok': True})


@app.route('/api/users/<name>/permissions', methods=['PUT'])
@require_admin
def set_user_permissions(_admin, name):
    data = request.get_json(force=True, silent=True) or {}
    perms = data.get('permissions', [])
    if not isinstance(perms, list):
        return jsonify({'error': '权限格式不正确'}), 400
    perms = [p for p in perms if p in PERMISSION_KEYS]
    conn = get_db()
    if not conn.execute('SELECT 1 FROM users WHERE name=?', (name,)).fetchone():
        conn.close()
        return jsonify({'error': '用户不存在'}), 404
    old_perms = [r[0] for r in conn.execute('SELECT permission FROM user_permissions WHERE user_name=?', (name,)).fetchall()]
    conn.execute('DELETE FROM user_permissions WHERE user_name=?', (name,))
    conn.executemany('INSERT INTO user_permissions (user_name, permission) VALUES (?,?)',
                     [(name, p) for p in perms])
    conn.commit()
    conn.close()
    audit_write(_admin, '用户', '修改用户权限', name, perm_change_text(old_perms, perms))
    return jsonify({'ok': True, 'permissions': perms})


@app.route('/api/users/<name>/groups', methods=['PUT'])
@require_admin
def set_user_groups(_admin, name):
    data = request.get_json(force=True, silent=True) or {}
    gids = data.get('group_ids', [])
    if not isinstance(gids, list):
        return jsonify({'error': '用户组格式不正确'}), 400
    conn = get_db()
    if not conn.execute('SELECT 1 FROM users WHERE name=?', (name,)).fetchone():
        conn.close()
        return jsonify({'error': '用户不存在'}), 404
    old_gids = [r[0] for r in conn.execute('SELECT group_id FROM group_members WHERE user_name=?', (name,)).fetchall()]
    gmap = dict((r[0], r[1]) for r in conn.execute('SELECT id, name FROM user_groups').fetchall())
    old_names = [gmap[g] for g in old_gids if g in gmap]
    conn.execute('DELETE FROM group_members WHERE user_name=?', (name,))
    gids = [g for g in gids if g in gmap]
    conn.executemany('INSERT INTO group_members (group_id, user_name) VALUES (?,?)',
                     [(g, name) for g in gids])
    conn.commit()
    conn.close()
    new_names = [gmap[g] for g in gids if g in gmap]
    added = [n for n in new_names if n not in old_names]
    removed = [n for n in old_names if n not in new_names]
    detail = '所属用户组：' + ('、'.join(new_names) if new_names else '无')
    if added:
        detail += '；新增「' + '」「'.join(added) + '」'
    if removed:
        detail += '；移出「' + '」「'.join(removed) + '」'
    audit_write(_admin, '用户', '修改用户组', name, detail)
    return jsonify({'ok': True})


# ---------- 用户组 ----------
@app.route('/api/groups')
@require_admin
def list_groups(_admin):
    conn = get_db()
    groups = conn.execute('SELECT id, name, created_at FROM user_groups ORDER BY id').fetchall()
    perm_map = _group_permissions_map(conn)
    members_map = {}
    for r in conn.execute('SELECT group_id, user_name FROM group_members'):
        members_map.setdefault(r['group_id'], []).append(r['user_name'])
    out = []
    for g in groups:
        out.append({
            'id': g['id'], 'name': g['name'], 'created_at': g['created_at'],
            'permissions': sorted(perm_map.get(g['id'], [])),
            'members': members_map.get(g['id'], [])
        })
    conn.close()
    return jsonify({'groups': out})


@app.route('/api/groups', methods=['POST'])
@require_admin
def create_group(_admin):
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get('name', '')).strip()
    if not name:
        return jsonify({'error': '用户组名称不能为空'}), 400
    conn = get_db()
    if conn.execute('SELECT 1 FROM user_groups WHERE name=?', (name,)).fetchone():
        conn.close()
        return jsonify({'error': '用户组名称已存在'}), 400
    cur = conn.execute('INSERT INTO user_groups (name, created_at) VALUES (?,?)',
                       (name, time.strftime('%Y-%m-%dT%H:%M:%S')))
    conn.commit()
    gid = cur.lastrowid
    conn.close()
    return jsonify({'ok': True, 'id': gid})


@app.route('/api/groups/<int:gid>', methods=['PUT'])
@require_admin
def update_group(_admin, gid):
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get('name', '')).strip()
    if not name:
        return jsonify({'error': '用户组名称不能为空'}), 400
    conn = get_db()
    if conn.execute('SELECT 1 FROM user_groups WHERE name=? AND id<>?', (name, gid)).fetchone():
        conn.close()
        return jsonify({'error': '用户组名称已存在'}), 400
    conn.execute('UPDATE user_groups SET name=? WHERE id=?', (name, gid))
    conn.commit()
    conn.close()
    return jsonify({'ok': True})


@app.route('/api/groups/<int:gid>', methods=['DELETE'])
@require_admin
def delete_group(_admin, gid):
    conn = get_db()
    conn.execute('DELETE FROM user_groups WHERE id=?', (gid,))
    conn.execute('DELETE FROM group_members WHERE group_id=?', (gid,))
    conn.execute('DELETE FROM group_permissions WHERE group_id=?', (gid,))
    conn.commit()
    conn.close()
    return jsonify({'ok': True})


@app.route('/api/groups/<int:gid>/permissions', methods=['PUT'])
@require_admin
def set_group_permissions(_admin, gid):
    data = request.get_json(force=True, silent=True) or {}
    perms = data.get('permissions', [])
    if not isinstance(perms, list):
        return jsonify({'error': '权限格式不正确'}), 400
    perms = [p for p in perms if p in PERMISSION_KEYS]
    conn = get_db()
    group = conn.execute('SELECT name FROM user_groups WHERE id=?', (gid,)).fetchone()
    if not group:
        conn.close()
        return jsonify({'error': '用户组不存在'}), 404
    old_perms = [r[0] for r in conn.execute('SELECT permission FROM group_permissions WHERE group_id=?', (gid,)).fetchall()]
    conn.execute('DELETE FROM group_permissions WHERE group_id=?', (gid,))
    conn.executemany('INSERT INTO group_permissions (group_id, permission) VALUES (?,?)',
                     [(gid, p) for p in perms])
    conn.commit()
    conn.close()
    audit_write(_admin, '用户', '修改用户组权限', group['name'], perm_change_text(old_perms, perms))
    return jsonify({'ok': True, 'permissions': perms})


@app.route('/api/groups/<int:gid>/members', methods=['PUT'])
@require_admin
def set_group_members(_admin, gid):
    data = request.get_json(force=True, silent=True) or {}
    members = data.get('members', [])
    if not isinstance(members, list):
        return jsonify({'error': '成员格式不正确'}), 400
    conn = get_db()
    valid = set(r[0] for r in conn.execute('SELECT name FROM users').fetchall())
    members = [m for m in members if m in valid]
    conn.execute('DELETE FROM group_members WHERE group_id=?', (gid,))
    conn.executemany('INSERT INTO group_members (group_id, user_name) VALUES (?,?)',
                     [(gid, m) for m in members])
    conn.commit()
    conn.close()
    return jsonify({'ok': True})


# ---------- 审计日志接口 ----------
@app.route('/api/audit', methods=['POST'])
@require_auth
def post_audit(user):
    data = request.get_json(force=True, silent=True) or {}
    category = str(data.get('category') or '系统')
    if category not in AUDIT_CATEGORIES:
        category = '系统'
    # 审计写入也必须受权限约束，否则任意登录用户都能伪造“删除用户”等记录
    if not is_admin_user(user):
        allowed = AUDIT_CATEGORY_PERMS.get(category)
        # None=仅管理员；空元组=所有登录用户可写（页面访问）
        if allowed is None or (allowed and not set(effective_permissions(user)).intersection(allowed)):
            return jsonify({'error': '没有权限写入该类审计日志'}), 403
    action = str(data.get('action') or '').strip()[:100]
    if not action:
        return jsonify({'error': '缺少操作名称'}), 400
    target = str(data.get('target') or '')[:500]
    detail = str(data.get('detail') or '')[:2000]
    audit_write(user, category, action, target, detail)
    return jsonify({'ok': True})


@app.route('/api/audit')
@require_admin
def list_audit(_admin):
    from_date = str(request.args.get('from') or '').strip()
    to_date = str(request.args.get('to') or '').strip()
    who = str(request.args.get('user') or '').strip()
    category = str(request.args.get('category') or '').strip()
    keyword = str(request.args.get('q') or '').strip()
    try:
        page = max(1, int(request.args.get('page') or 1))
    except ValueError:
        page = 1
    try:
        size = min(5000, max(1, int(request.args.get('size') or 20)))
    except ValueError:
        size = 20

    where, params = [], []
    if from_date:
        where.append('substr(ts,1,10) >= ?'); params.append(from_date)
    if to_date:
        where.append('substr(ts,1,10) <= ?'); params.append(to_date)
    if who:
        # 筛选条件按「用户名」（display_name）：审计表 user 列存的是登录名，需先反查
        where.append('(user = ? OR user IN (SELECT name FROM users WHERE display_name = ?))')
        params += [who, who]
    if category:
        where.append('category = ?'); params.append(category)
    if keyword:
        where.append('(action LIKE ? OR target LIKE ? OR detail LIKE ?)')
        like = '%' + keyword + '%'
        params += [like, like, like]
    clause = (' WHERE ' + ' AND '.join(where)) if where else ''

    conn = get_db()
    total = conn.execute('SELECT COUNT(*) FROM audit_logs' + clause, params).fetchone()[0]
    rows = conn.execute('SELECT id, ts, user, category, action, target, detail, ip FROM audit_logs'
                        + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                        params + [size, (page - 1) * size]).fetchall()
    # 下拉列出「用户名」而非登录名；历史遗留登录名（users 表中已无对应账号）不再出现
    users = [r[0] for r in conn.execute(
        "SELECT DISTINCT COALESCE(NULLIF(display_name, ''), name) FROM users "
        "ORDER BY 1").fetchall()]
    conn.close()
    return jsonify({'total': total, 'page': page, 'size': size, 'users': users,
                    'categories': AUDIT_CATEGORIES,
                    'items': [dict(r) for r in rows]})


# ---------- 桌面快捷方式：本机直接生成 .lnk，局域网其他电脑降级为下载 .url ----------

SHORTCUT_NAME = '东华大学多媒体教室运维系统'


def _ps_str(text):
    """PowerShell 单引号字符串转义。"""
    return "'" + str(text).replace("'", "''") + "'"


def _local_ips():
    """本机所有 IPv4 地址，用于判断请求是否来自服务器这台机器。"""
    ips = set()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except Exception:
        pass
    return ips


def _is_local_call():
    """判断请求是否来自服务器本机（含 127.0.0.1 与本机局域网 IP）。"""
    addr = (request.remote_addr or '').strip()
    if addr in ('127.0.0.1', '::1', '::ffff:127.0.0.1'):
        return True
    return addr in _local_ips()


def _shortcut_icon():
    """快捷方式图标：安装目录优先，其次静态资源目录。"""
    for p in (os.path.join(CONFIG_DIR, 'dhu-ops.ico'),
              os.path.join(ROOT, 'assets', 'dhu-ops.ico')):
        if os.path.exists(p):
            return p
    return ''


def _browser_exe():
    """返回可用的 Edge / Chrome 可执行文件路径，都没有返回空串。"""
    pf = os.environ.get('ProgramFiles', r'C:\Program Files')
    pf86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
    local = os.environ.get('LOCALAPPDATA', '')
    cands = [os.path.join(pf86, r'Microsoft\Edge\Application\msedge.exe'),
             os.path.join(pf, r'Microsoft\Edge\Application\msedge.exe'),
             os.path.join(local, r'Microsoft\Edge\Application\msedge.exe') if local else '',
             os.path.join(pf, r'Google\Chrome\Application\chrome.exe'),
             os.path.join(pf86, r'Google\Chrome\Application\chrome.exe')]
    for p in cands:
        if p and os.path.exists(p):
            return p
    return ''


def _writable_dir(path):
    """目录是否可写（用临时文件探针，避免依赖 ACL 解析）。"""
    if not os.path.isdir(path):
        return False
    probe = os.path.join(path, '.dhu_write_test')
    try:
        with open(probe, 'w') as f:
            f.write('x')
        os.remove(probe)
        return True
    except Exception:
        return False


def _desktop_dirs():
    """快捷方式候选目录：公共桌面优先（该机所有账户可见），其次当前进程用户桌面。"""
    out = [os.path.join(os.environ.get('PUBLIC') or r'C:\Users\Public', 'Desktop')]
    home = os.path.expanduser('~')
    # 服务以 SYSTEM 运行时 home 是 systemprofile，那不是真实桌面，跳过
    if home and 'systemprofile' not in home.lower():
        out.append(os.path.join(home, 'Desktop'))
    return out


def _make_desktop_shortcut():
    """创建指向本机服务的桌面快捷方式，成功返回 .lnk 路径，失败返回空串。"""
    if os.name != 'nt':
        return ''
    url = 'http://127.0.0.1:%d/' % PORT
    icon = _shortcut_icon()
    launcher = os.path.join(CONFIG_DIR, 'DHU-Ops-Launcher.exe')
    exe = '' if os.path.exists(launcher) else _browser_exe()
    if not os.path.exists(launcher) and not exe:
        return ''
    for desktop in _desktop_dirs():
        if not _writable_dir(desktop):
            continue
        lnk = os.path.join(desktop, SHORTCUT_NAME + '.lnk')
        lines = ['$ErrorActionPreference = "Stop"',
                 '$w = New-Object -ComObject WScript.Shell',
                 '$s = $w.CreateShortcut(%s)' % _ps_str(lnk)]
        if os.path.exists(launcher):
            # 指向启动器：双击时先确保服务在运行，再用应用窗口打开页面
            lines.append('$s.TargetPath = %s' % _ps_str(launcher))
            lines.append('$s.WorkingDirectory = %s' % _ps_str(CONFIG_DIR))
        else:
            lines.append('$s.TargetPath = %s' % _ps_str(exe))
            lines.append('$s.Arguments = %s' % _ps_str('--app=' + url))
        if icon:
            lines.append('$s.IconLocation = %s' % _ps_str(icon + ',0'))
        lines.append('$s.Description = %s' % _ps_str('双击直接打开 ' + SHORTCUT_NAME))
        lines.append('$s.Save()')
        # 用 EncodedCommand 传入，避免中文路径与引号转义问题
        enc = base64.b64encode('\r\n'.join(lines).encode('utf-16-le')).decode('ascii')
        try:
            subprocess.call(['powershell', '-NoProfile', '-NonInteractive',
                             '-ExecutionPolicy', 'Bypass', '-EncodedCommand', enc],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=0x08000000)
        except Exception as e:
            print('shortcut fail:', e, file=sys.stderr)
            continue
        if os.path.exists(lnk):
            return lnk
    return ''


@app.route('/api/desktop/shortcut', methods=['POST'])
@require_auth
def desktop_shortcut(user):
    """本机：直接在公共桌面生成 .lnk；局域网其他电脑：返回降级标记，由前端下载 .url。"""
    if not _is_local_call():
        return jsonify({'ok': False, 'mode': 'download', 'reason': 'remote'})
    path = _make_desktop_shortcut()
    if not path:
        return jsonify({'ok': False, 'mode': 'download', 'reason': 'failed'})
    try:
        audit_write(user, '系统', '创建桌面快捷方式', path, '在公共桌面生成快捷方式')
    except Exception:
        pass
    return jsonify({'ok': True, 'mode': 'lnk', 'path': path})


# ---------- 统计报表（基于 mart 表，SQL 聚合） ----------

def _dt_minutes(start, end):
    """两个 ISO 时间串之间的分钟数，任一缺失返回 None。"""
    if not start or not end:
        return None
    try:
        import datetime
        a = datetime.datetime.fromisoformat(start)
        b = datetime.datetime.fromisoformat(end)
        if b < a:
            return None
        return int((b - a).total_seconds() / 60)
    except Exception:
        return None


def _ticket_base_where(from_date, to_date, stage):
    """构造 tickets_mart 基础过滤 WHERE 子句。"""
    where, params = [], []
    if from_date:
        where.append('substr(created_at,1,10) >= ?'); params.append(from_date)
    if to_date:
        where.append('substr(created_at,1,10) <= ?'); params.append(to_date)
    if stage == '__none__':
        where.append('(stage IS NULL OR stage = "")')
    elif stage:
        # beta.5 统一分类：stage 为分类名称，stageKey 为其绑定的内置 logType（可为空）。
        # 双字段匹配保证自定义阶段与内置业务类型都能被同一份分类下拉筛出。
        stage_key = str(request.args.get('stageKey') or '').strip()
        if stage_key:
            where.append('(stage = ? OR log_type = ?)'); params.extend([stage, stage_key])
        else:
            where.append('stage = ?'); params.append(stage)
    # 无条件时返回 WHERE 1=1，保证调用方统一用 clause + ' AND ...' 拼接不出语法错误
    clause = (' WHERE ' + ' AND '.join(where)) if where else ' WHERE 1=1'
    return clause, params


@app.route('/api/report/summary')
@require_auth
@require_perm('reports')
def report_summary(_user):
    """核心汇总：总量、状态分布、故障 TOP、楼栋、工程师工作量、时效指标。"""
    from_date = str(request.args.get('from') or '').strip()
    to_date = str(request.args.get('to') or '').strip()
    stage = str(request.args.get('stage') or '').strip()
    clause, params = _ticket_base_where(from_date, to_date, stage)

    conn = get_db()
    # 基础计数
    total = conn.execute('SELECT COUNT(*) FROM tickets_mart' + clause, params).fetchone()[0]
    # 附件口径参考：维修总数 = 非巡检记录；系统软件更新数 = 该分类记录。
    # 用「日期范围」但不受 stage 筛选影响，作为固定口径对照。
    base_clause, base_params = _ticket_base_where(from_date, to_date, '')
    patrol_kw = " AND COALESCE(stage,'') NOT IN ('日常巡检','巡检') AND COALESCE(log_type,'') != 'patrol'"
    repair_total = conn.execute('SELECT COUNT(*) FROM tickets_mart' + base_clause + patrol_kw,
                                base_params).fetchone()[0]
    sys_update = conn.execute(
        "SELECT COUNT(*) FROM tickets_mart" + base_clause + " AND stage='系统软件更新'",
        base_params).fetchone()[0]
    # F-01：补齐 v2.2.0 新增的 unfixed / follow，否则状态分布合计小于总量
    by_status = dict((k, 0) for k in ['new', 'assigned', 'processing', 'waiting',
                                      'unfixed', 'follow', 'resolved', 'closed', 'cancelled'])
    for r in conn.execute('SELECT status, COUNT(*) FROM tickets_mart' + clause + ' GROUP BY status', params):
        if r[0] in by_status:
            by_status[r[0]] = r[1]

    # 故障 TOP
    type_list = [dict(r) for r in conn.execute(
        'SELECT fault AS name, COUNT(*) AS count FROM tickets_mart' + clause +
        ' AND fault IS NOT NULL AND fault != "" GROUP BY fault ORDER BY count DESC LIMIT 20', params)]

    # 楼栋分布
    building_list = [dict(r) for r in conn.execute(
        'SELECT building AS name, COUNT(*) AS count FROM tickets_mart' + clause +
        ' AND building IS NOT NULL AND building != "" GROUP BY building ORDER BY count DESC', params)]

    # TOP 教室
    room_list = [dict(r) for r in conn.execute(
        'SELECT room AS name, COUNT(*) AS count FROM tickets_mart' + clause +
        ' AND room IS NOT NULL AND room != "" GROUP BY room ORDER BY count DESC LIMIT 10', params)]

    # 紧急度
    by_urg = dict((r[0], r[1]) for r in conn.execute(
        'SELECT urgency, COUNT(*) FROM tickets_mart' + clause +
        ' AND urgency IS NOT NULL AND urgency != "" GROUP BY urgency', params))

    # 阶段统计：固定按日期区间汇总全部阶段，不随顶部阶段筛选变化。
    # 空阶段归入「未标注」，由前端展示。
    stage_list = [dict(r) for r in conn.execute(
        "SELECT COALESCE(stage, '') AS name, COUNT(*) AS count, "
        "SUM(CASE WHEN urgency = '紧急' THEN 1 ELSE 0 END) AS urgent, "
        "SUM(CASE WHEN status = 'closed' THEN 1 ELSE 0 END) AS closed "
        "FROM tickets_mart" + base_clause +
        " GROUP BY COALESCE(stage, '') ORDER BY count DESC", base_params)]

    # 时效指标（需全量拉取在 Python 里算：SQLite 对时间差处理比较麻烦）
    rows = conn.execute(
        'SELECT created_at, assigned_at, accepted_at, arrived_at, resolved_at, closed_at, '
        'assignee, urgency, status, satisfaction FROM tickets_mart' + clause, params).fetchall()

    import datetime as _dt
    def _avg(vals):
        return round(sum(vals) / len(vals), 1) if vals else None

    dispatch, arrive, handle, close, sats, sla_ok, sla_base = [], [], [], [], [], 0, 0
    by_eng = {}
    for r in rows:
        dm = _dt_minutes(r['created_at'], r['assigned_at'])
        if dm is not None: dispatch.append(dm)
        am = _dt_minutes(r['created_at'], r['arrived_at'])
        if am is not None: arrive.append(am)
        hm = _dt_minutes(r['arrived_at'], r['resolved_at'])
        if hm is not None: handle.append(hm)
        cm = _dt_minutes(r['created_at'], r['closed_at'])
        if cm is not None and r['status'] == 'closed': close.append(cm)
        if r['satisfaction'] and r['satisfaction'] > 0: sats.append(r['satisfaction'])
        # SLA
        if r['arrived_at']:
            sla_base += 1
            limit = {'紧急': 120, '常规': 480, '低': 1440}.get(r['urgency'] or '常规', 480)
            if am is not None and am <= limit: sla_ok += 1
        # 工程师
        eng = r['assignee']
        if eng:
            e = by_eng.get(eng)
            if e is None:
                e = {'name': eng, 'total': 0, 'resolved': 0, 'closed': 0, 'handle': [], 'sat': []}
                by_eng[eng] = e
            e['total'] += 1
            if r['status'] in ('resolved', 'closed'): e['resolved'] += 1
            if r['status'] == 'closed': e['closed'] += 1
            if hm is not None: e['handle'].append(hm)
            if r['satisfaction'] and r['satisfaction'] > 0: e['sat'].append(r['satisfaction'])

    engineers = []
    for eng, e in sorted(by_eng.items(), key=lambda kv: -kv[1]['total']):
        sat_avg = round(sum(e['sat']) / len(e['sat']), 1) if e['sat'] else None
        engineers.append({
            'name': e['name'], 'total': e['total'], 'resolved': e['resolved'], 'closed': e['closed'],
            'handleAvg': _avg(e['handle']), 'sat': sat_avg
        })

    conn.close()
    urgent = by_urg.get('紧急', 0)
    return jsonify({
        'total': total,
        'repairTotal': repair_total,
        'sysUpdateCount': sys_update,
        'byStatus': by_status,
        'closed': by_status.get('closed', 0),
        'open': total - by_status.get('closed', 0) - by_status.get('cancelled', 0),
        'cancelled': by_status.get('cancelled', 0),
        'urgent': urgent,
        'byUrg': by_urg,
        'typeList': type_list,
        'buildingList': building_list,
        'roomList': room_list,
        'byStage': stage_list,
        'avgDispatch': _avg(dispatch),
        'avgArrive': _avg(arrive),
        'avgHandle': _avg(handle),
        'avgClose': _avg(close),
        'satisfaction': round(sum(sats) / len(sats), 2) if sats else None,
        'slaRate': round(sla_ok / sla_base * 100, 1) if sla_base else None,
        'engineers': engineers,
        'days': None  # 前端自己算
    })


# ---------- 需求④：配件消耗统计 ----------

def _parts_report_rows(from_date, to_date, stage):
    """按与工单报表一致的日期 / 阶段口径，取 part_usage_mart 明细。"""
    clause, params = _ticket_base_where(from_date, to_date, stage)
    # part_usage_mart 用 date 列（工单创建日），语义等同 tickets_mart.created_at 前 10 位
    clause = clause.replace('substr(created_at,1,10)', 'date')
    conn = get_db()
    try:
        rows = conn.execute(
            'SELECT id, ticket_no, date, part_name, qty, unit, custom, room, building, '
            'assignee, fault, stage FROM part_usage_mart' + clause +
            ' ORDER BY date DESC, ticket_no, id', params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _parts_aggregate(rows):
    total_qty, tickets = 0, set()
    by_part, by_date, by_room, unreg = {}, {}, {}, {}
    for r in rows:
        name, no = str(r['part_name'] or ''), r['ticket_no'] or ''
        q = int(r['qty'] or 0)
        total_qty += q
        tickets.add(no)
        e = by_part.setdefault(name, {'name': name, 'qty': 0, 'tickets': set(), 'custom': 0})
        e['qty'] += q; e['tickets'].add(no)
        if r['custom']:
            e['custom'] = 1
            unreg.setdefault(name, {'name': name, 'qty': 0})['qty'] += q
        d = r['date'] or ''
        de = by_date.setdefault(d, {'date': d, 'qty': 0, 'tickets': set()})
        de['qty'] += q; de['tickets'].add(no)
        room, bld = r['room'] or '', r['building'] or ''
        re_ = by_room.setdefault((room, bld),
                                {'room': room, 'building': bld, 'qty': 0, 'tickets': set()})
        re_['qty'] += q; re_['tickets'].add(no)

    def pack(e):
        return dict((k, len(v) if isinstance(v, set) else v) for k, v in e.items())

    return {
        'totalQty': total_qty, 'totalTickets': len(tickets),
        'byPart': sorted((pack(e) for e in by_part.values()), key=lambda x: -x['qty']),
        'byDate': sorted((pack(e) for e in by_date.values()), key=lambda x: x['date']),
        'byRoom': sorted((pack(e) for e in by_room.values()), key=lambda x: -x['qty']),
        'unregistered': sorted(unreg.values(), key=lambda x: -x['qty']),
        'detail': [{'ticketNo': r['ticket_no'], 'date': r['date'], 'name': r['part_name'],
                    'qty': r['qty'], 'unit': r['unit'], 'room': r['room'],
                    'building': r['building'], 'assignee': r['assignee'],
                    'custom': bool(r['custom'])} for r in rows],
    }


def _parts_report_args():
    return (str(request.args.get('from') or '').strip(),
            str(request.args.get('to') or '').strip(),
            str(request.args.get('stage') or '').strip())


@app.route('/api/report/parts')
@require_auth
@require_perm('reports')
def report_parts(_user):
    f, t, stage = _parts_report_args()
    return jsonify(_parts_aggregate(_parts_report_rows(f, t, stage)))


@app.route('/api/report/parts.csv')
@require_auth
@require_perm('reports')
def report_parts_csv(_user):
    f, t, stage = _parts_report_args()
    rows = _parts_report_rows(f, t, stage)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\r\n')
    w.writerow(['记录编号', '日期', '配件名称', '数量', '单位', '未登记',
                '教室', '楼栋', '原责任人', '故障类型', '阶段'])
    for r in rows:
        w.writerow([r['ticket_no'], r['date'], r['part_name'], r['qty'], r['unit'],
                    '是' if r['custom'] else '', r['room'], r['building'],
                    r['assignee'], r['fault'], r['stage']])
    resp = Response(buf.getvalue().encode('gb18030', errors='replace'), mimetype='text/csv')
    resp.headers['Content-Type'] = 'text/csv; charset=gb18030'
    resp.headers['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote('配件消耗明细.csv')
    return resp


@app.route('/api/report/trend')
@require_auth
@require_perm('reports')
def report_trend(_user):
    """逐日 / 逐周 / 逐月工单量。"""
    from_date = str(request.args.get('from') or '').strip()
    to_date = str(request.args.get('to') or '').strip()
    stage = str(request.args.get('stage') or '').strip()
    group = str(request.args.get('group') or 'day').strip() or 'day'

    clause, params = _ticket_base_where(from_date, to_date, stage)
    conn = get_db()

    if group == 'day':
        rows = conn.execute(
            'SELECT substr(created_at,1,10) AS label, COUNT(*) AS value FROM tickets_mart' +
            clause + ' GROUP BY substr(created_at,1,10) ORDER BY label', params).fetchall()
    elif group == 'week':
        # SQLite ISO 周计算：strftime('%Y-W%W', created_at)
        rows = conn.execute(
            "SELECT strftime('%Y-W%W', created_at) AS label, COUNT(*) AS value FROM tickets_mart" +
            clause + " GROUP BY strftime('%Y-W%W', created_at) ORDER BY label", params).fetchall()
    else:  # month
        rows = conn.execute(
            "SELECT strftime('%Y-%m', created_at) AS label, COUNT(*) AS value FROM tickets_mart" +
            clause + " GROUP BY strftime('%Y-%m', created_at) ORDER BY label", params).fetchall()

    conn.close()
    return jsonify({'group': group, 'series': [dict(r) for r in rows]})


@app.route('/api/report/patrol')
@require_auth
@require_perm('reports')
def report_patrol(_user):
    """巡视统计：完成率、异常 TOP、参与人、异常 vs 工单关联。"""
    from_date = str(request.args.get('from') or '').strip()
    to_date = str(request.args.get('to') or '').strip()
    building = str(request.args.get('building') or '').strip()

    where, params = [], []
    if from_date:
        where.append('date >= ?'); params.append(from_date)
    if to_date:
        where.append('date <= ?'); params.append(to_date)
    if building:
        where.append('building = ?'); params.append(building)
    clause = (' WHERE ' + ' AND '.join(where)) if where else ' WHERE 1=1'

    conn = get_db()
    total = conn.execute('SELECT COUNT(*) FROM patrols_mart' + clause, params).fetchone()[0]
    by_status = dict((r[0], r[1]) for r in conn.execute(
        'SELECT status, COUNT(*) FROM patrols_mart' + clause + ' GROUP BY status', params))

    # 按日期统计（含完成/异常数）
    daily = [dict(r) for r in conn.execute(
        'SELECT date AS label, COUNT(*) AS total, '
        'SUM(CASE WHEN status="done" THEN 1 ELSE 0 END) AS done, '
        'SUM(CASE WHEN fail_count > 0 THEN 1 ELSE 0 END) AS has_abnormal, '
        'SUM(fail_count) AS fail_total '
        'FROM patrols_mart' + clause + ' GROUP BY date ORDER BY date', params)]

    # 参与人工作量
    by_person = [dict(r) for r in conn.execute(
        'SELECT by AS name, COUNT(*) AS done_count, '
        'SUM(fail_count) AS fail_found '
        'FROM patrols_mart' + clause + ' AND status="done" AND by IS NOT NULL AND by != "" '
        'GROUP BY by ORDER BY done_count DESC', params)]

    # 异常总览
    abnormal_rows = conn.execute(
        'SELECT date, period, name, assignee, by, fail_count, abnormal FROM patrols_mart' +
        clause + ' AND (fail_count > 0 OR (abnormal IS NOT NULL AND abnormal != "")) '
        'ORDER BY date DESC LIMIT 50', params).fetchall()

    # 关联工单数：巡视记录有异常字段、或有 repair_no 的
    # 注意：OR 条件必须整体加括号，否则会绕过前面的日期/楼栋过滤
    linked = conn.execute(
        'SELECT COUNT(*) FROM patrols_mart' + clause +
        ' AND ((abnormal IS NOT NULL AND abnormal != "") OR (log_no IS NOT NULL AND log_no != "") '
        '   OR (repair_no IS NOT NULL AND repair_no != ""))', params).fetchone()[0]

    # 附件口径「巡检班次」：完成且非自动补录的巡视任务数，按多媒体 / 机房分区。
    # 分区规则：building 含「机房」计入机房；其余（含历史空楼栋）计入多媒体教室。
    shift_rows = conn.execute(
        'SELECT building, COUNT(*) AS c FROM patrols_mart' + clause +
        ' AND status="done" AND COALESCE(auto,0)=0 GROUP BY building', params).fetchall()
    shifts = {'total': 0, 'media': 0, 'lab': 0}
    for sr in shift_rows:
        b = str(sr['building'] or '')
        c = int(sr['c'] or 0)
        if '机房' in b:
            shifts['lab'] += c
        else:
            shifts['media'] += c
        shifts['total'] += c

    conn.close()
    done = by_status.get('done', 0)
    miss = by_status.get('missed', 0)
    pending = by_status.get('pending', 0)
    completion_rate = round(done / total * 100, 1) if total else None
    return jsonify({
        'total': total, 'done': done, 'missed': miss, 'pending': pending,
        'completionRate': completion_rate,
        'shifts': shifts,
        'daily': daily,
        'byPerson': by_person,
        'abnormal': [dict(r) for r in abnormal_rows],
        'linkedTickets': linked
    })


@app.route('/api/report/device/summary')
@require_auth
@require_perm('reports')
def report_device_summary(_user):
    """设备台账概览：状态分布、保修预警、按类别。"""
    conn = get_db()
    total = conn.execute('SELECT COUNT(*) FROM devices_mart').fetchone()[0]
    by_status = dict((r[0], r[1]) for r in conn.execute(
        'SELECT status, COUNT(*) FROM devices_mart WHERE status IS NOT NULL AND status != "" GROUP BY status'))
    by_category = [dict(r) for r in conn.execute(
        'SELECT category AS name, COUNT(*) AS count FROM devices_mart'
        ' WHERE category IS NOT NULL AND category != "" GROUP BY category ORDER BY count DESC')]
    by_room = [dict(r) for r in conn.execute(
        'SELECT room AS name, COUNT(*) AS count FROM devices_mart'
        ' WHERE room IS NOT NULL AND room != "" GROUP BY room ORDER BY count DESC LIMIT 15')]
    by_building = [dict(r) for r in conn.execute(
        'SELECT building AS name, COUNT(*) AS count FROM devices_mart'
        ' WHERE building IS NOT NULL AND building != "" GROUP BY building ORDER BY count DESC')]

    # 保修状态统计（now vs warranty_to）
    today = time.strftime('%Y-%m-%d')
    soon_limit = time.strftime('%Y-%m-%d', time.localtime(time.time() + 90 * 86400))
    warranty = dict((r[0], r[1]) for r in conn.execute(
        "SELECT CASE "
        " WHEN warranty_to IS NULL OR warranty_to = '' THEN '未登记' "
        " WHEN warranty_to < ? THEN '已过保' "
        " WHEN warranty_to <= ? THEN '90天内到期' "
        " ELSE '在保' END AS level, COUNT(*) "
        "FROM devices_mart GROUP BY level", (today, soon_limit)))

    repairing_rooms = [dict(r) for r in conn.execute(
        "SELECT room AS name, COUNT(*) AS count FROM devices_mart WHERE status = '维修中' "
        "GROUP BY room ORDER BY count DESC")]

    conn.close()
    return jsonify({
        'total': total,
        'byStatus': by_status,
        'byCategory': by_category,
        'byRoom': by_room,
        'byBuilding': by_building,
        'warranty': warranty,
        'repairingRooms': repairing_rooms,
        'soonLimit': soon_limit,
        'today': today
    })


@app.route('/api/report/device/warranty')
@require_auth
@require_perm('reports')
def report_device_warranty(_user):
    """保修预警列表（按到期时间升序）。"""
    try:
        limit = min(200, max(1, int(request.args.get('limit') or 50)))
        days = min(3650, max(1, int(request.args.get('days') or 90)))
    except (TypeError, ValueError):
        return jsonify({'error': '参数 limit / days 必须是 1-3650 之间的整数'}), 400
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, category, brand, sn, room, building, warranty_to, status "
        "FROM devices_mart "
        "WHERE warranty_to IS NOT NULL AND warranty_to != '' AND status != '报废' "
        "AND warranty_to <= ? "
        "ORDER BY warranty_to ASC LIMIT ?",
        (time.strftime('%Y-%m-%d', time.localtime(time.time() + days * 86400)), limit)).fetchall()
    conn.close()
    return jsonify({'limitDays': days, 'items': [dict(r) for r in rows]})


@app.route('/api/report/compare')
@require_auth
@require_perm('reports')
def report_compare(_user):
    """两个时间段的关键指标对比。from/to 为主区间，from2/to2 为对比区间（可选）。"""
    from1 = str(request.args.get('from') or '').strip()
    to1 = str(request.args.get('to') or '').strip()
    from2 = str(request.args.get('from2') or '').strip()
    to2 = str(request.args.get('to2') or '').strip()
    stage = str(request.args.get('stage') or '').strip()
    if not (from2 and to2):
        # 自动推断上一个等长区间
        try:
            import datetime as _dt
            d1 = _dt.date.fromisoformat(from1)
            d2 = _dt.date.fromisoformat(to1)
            span = (d2 - d1).days
            to2d = d1 - _dt.timedelta(days=1)
            from2d = to2d - _dt.timedelta(days=span)
            from2, to2 = from2d.isoformat(), to2d.isoformat()
        except Exception:
            return jsonify({'error': '缺少对比区间'}), 400

    def _fetch_summary(f, t):
        conn = get_db()
        clause, params = _ticket_base_where(f, t, stage)
        total = conn.execute('SELECT COUNT(*) FROM tickets_mart' + clause, params).fetchone()[0]
        closed = conn.execute("SELECT COUNT(*) FROM tickets_mart" + clause + " AND status='closed'", params).fetchone()[0]
        conn.close()
        return {'total': total, 'closed': closed, 'days': None}

    # 复用 summary API 的核心指标（简化版）
    def _full(f, t):
        conn = get_db()
        clause, params = _ticket_base_where(f, t, stage)
        rows = conn.execute(
            'SELECT created_at, assigned_at, accepted_at, arrived_at, resolved_at, closed_at, '
            'urgency, status, satisfaction FROM tickets_mart' + clause, params).fetchall()
        import datetime as _dt
        def _avg(v): return round(sum(v) / len(v), 1) if v else None
        dispatch, arrive, handle, sats, sla_ok, sla_base = [], [], [], [], 0, 0
        for r in rows:
            dm = _dt_minutes(r['created_at'], r['assigned_at'])
            if dm is not None: dispatch.append(dm)
            am = _dt_minutes(r['created_at'], r['arrived_at'])
            if am is not None: arrive.append(am)
            hm = _dt_minutes(r['arrived_at'], r['resolved_at'])
            if hm is not None: handle.append(hm)
            if r['satisfaction'] and r['satisfaction'] > 0: sats.append(r['satisfaction'])
            if r['arrived_at']:
                sla_base += 1
                limit = {'紧急': 120, '常规': 480, '低': 1440}.get(r['urgency'] or '常规', 480)
                if am is not None and am <= limit: sla_ok += 1
        # 巡视完成率
        p_where, p_params = [], []
        if f: p_where.append('date >= ?'); p_params.append(f)
        if t: p_where.append('date <= ?'); p_params.append(t)
        p_clause = (' WHERE ' + ' AND '.join(p_where)) if p_where else ' WHERE 1=1'
        p_total = conn.execute('SELECT COUNT(*) FROM patrols_mart' + p_clause, p_params).fetchone()[0]
        p_done = conn.execute("SELECT COUNT(*) FROM patrols_mart" + p_clause + " AND status='done'", p_params).fetchone()[0]
        conn.close()
        return {
            'total': len(rows),
            'closed': sum(1 for r in rows if r['status'] == 'closed'),
            'open': sum(1 for r in rows if r['status'] in ('new', 'assigned', 'processing', 'waiting')),
            'avgArrive': _avg(arrive),
            'avgHandle': _avg(handle),
            'slaRate': round(sla_ok / sla_base * 100, 1) if sla_base else None,
            'satisfaction': round(sum(sats) / len(sats), 2) if sats else None,
            'patrolTotal': p_total, 'patrolDone': p_done,
            'patrolRate': round(p_done / p_total * 100, 1) if p_total else None
        }

    s1 = _full(from1, to1)
    s2 = _full(from2, to2)
    def _delta(a, b):
        """返回对比文本：上升 x% / 下降 x% / 持平"""
        if a is None and b is None: return ''
        if b is None or b == 0: return ''
        if a is None: return ''
        diff = a - b
        pct = round(diff / b * 100, 1)
        if diff == 0: return '持平'
        return ('上升' if diff > 0 else '下降') + str(abs(pct)) + '%'

    return jsonify({
        'primary': {'from': from1, 'to': to1, **s1},
        'compare': {'from': from2, 'to': to2, **s2},
        'deltas': {
            'total': _delta(s1['total'], s2['total']),
            'closed': _delta(s1['closed'], s2['closed']),
            'open': _delta(s1['open'], s2['open']),
            'avgArrive': _delta(s1['avgArrive'], s2['avgArrive']),
            'avgHandle': _delta(s1['avgHandle'], s2['avgHandle']),
            'slaRate': _delta(s1['slaRate'], s2['slaRate']),
            'satisfaction': _delta(s1['satisfaction'], s2['satisfaction']),
            'patrolRate': _delta(s1['patrolRate'], s2['patrolRate']),
        }
    })


@app.errorhandler(401)
def unauthorized(_):
    return jsonify({'error': '未登录或会话已过期'}), 401


# ---------- 月报改造模块：规范化表、迁移与只读接口 ----------
try:
    import monthly_report
    app.register_blueprint(monthly_report.create_blueprint(
        get_db=get_db, require_auth=require_auth, require_perm=require_perm,
        audit_write=audit_write, require_admin=require_admin))
except Exception as e:  # 模块缺失或注册失败不应影响既有业务
    log.warning('月报模块注册失败：%s', e)

# ---------- 正式月报：生成运行版本、审核发布与导出 ----------
try:
    import monthly_generate
    app.register_blueprint(monthly_generate.create_blueprint(
        get_db=get_db, require_auth=require_auth, require_perm=require_perm,
        audit_write=audit_write))
except Exception as e:
    log.warning('正式月报模块注册失败：%s', e)


if __name__ == '__main__':
    # PyInstaller --noconsole 模式下 stdout/stderr 为 None，需兜底避免 print/werkzeug 日志崩溃
    # 打包模式下 stderr 重定向到日志文件，便于排查启动崩溃；stdout 丢弃（werkzeug 访问日志量大）
    if getattr(sys, 'frozen', False):
        if sys.stdout is None:
            sys.stdout = open(os.devnull, 'w')
        # 日志路径回退：数据目录 → 程序目录 → TEMP，确保总有地方可写
        _log_candidates = [
            os.path.join(os.path.dirname(DB), 'server.err.log'),
            os.path.join(CONFIG_DIR, 'server.err.log'),
            os.path.join(os.environ.get('TEMP', os.path.dirname(DB)), 'server.err.log'),
        ]
        _log_ok = False
        for _log_path in _log_candidates:
            try:
                os.makedirs(os.path.dirname(_log_path), exist_ok=True)
                sys.stderr = open(_log_path, 'a', encoding='utf-8')
                sys.stderr.write('\n===== server start %s (log: %s) =====\n' % (
                    time.strftime('%Y-%m-%d %H:%M:%S'), _log_path))
                sys.stderr.flush()
                _log_ok = True
                break
            except Exception:
                continue
        if not _log_ok and sys.stderr is None:
            sys.stderr = open(os.devnull, 'w')
    else:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, 'w')
        if sys.stderr is None:
            sys.stderr = open(os.devnull, 'w')
    init_db()
    # 离线迁移入口：server.exe --migrate-monthly（幂等，可在数据库副本上反复验证）
    if '--migrate-monthly' in sys.argv:
        import monthly_report
        conn = get_db()
        try:
            row = conn.execute('SELECT json FROM state WHERE id = 1').fetchone()
            state_obj = json.loads(row['json']) if row and row['json'] else {}
            stats = monthly_report.migrate(conn, state_obj, actor='cli')
            conn.commit()
        finally:
            conn.close()
        print('[monthly] 迁移完成：%s' % json.dumps(stats, ensure_ascii=False))
        # 打包为 --noconsole 后 stdout 会被丢弃，运维需从日志确认迁移结果
        log.warning('[monthly] 迁移完成：%s', json.dumps(stats, ensure_ascii=False))
        sys.exit(0)
    # 离线兜底：忘记管理员密码时在服务器上执行 `server.exe --reset-admin`，
    # 生成新的随机初始密码并写回数据目录的一次性文件，不依赖任何在线服务。
    if '--reset-admin' in sys.argv:
        new_pwd = os.environ.get('DHU_OPS_INITIAL_ADMIN_PWD') or generate_initial_password()
        salt = secrets.token_hex(16)
        conn = get_db()
        conn.execute("UPDATE users SET pwd_hash=?, salt=?, must_change_pwd=1, active=1 WHERE name='admin'",
                     (hash_pwd(salt, new_pwd), salt))
        conn.execute("DELETE FROM sessions WHERE name='admin'")
        conn.commit()
        conn.close()
        path = _write_initial_password(new_pwd)
        log.warning('已通过 --reset-admin 重置管理员密码')
        print('[reset-admin] 管理员密码已重置，新初始密码：%s' % path)
        sys.exit(0)
    # 启动时把 state JSON blob 里的存量数据回填到 mart 表（幂等）
    backfilled = mart_backfill()
    if backfilled:
        print('[mart] 已从 state JSON 回填数据仓库表')
    _lic = license_status()
    log.info('服务启动 v%s host=%s port=%d db=%s', VERSION, HOST, PORT, DB)
    log.info('运行日志：%s', LOG_PATH)
    log.info('授权状态：%s 版本=%s 到期=%s 剩余=%s 天',
             _lic.get('state'), _lic.get('edition'), _lic.get('expires'), _lic.get('days_left'))
    print('东华大学多媒体教室运维系统 · 监听 %s:%d' % (HOST, PORT))
    print('本机访问：http://127.0.0.1:%d' % PORT)
    if HOST == '0.0.0.0':
        print('局域网访问：已开启（安装时勾选或 access.txt=lan）')
    else:
        print('局域网访问：未开启；如需同事访问，请在安装时勾选「允许局域网访问」')
    print('数据库：%s' % DB)
    app.run(host=HOST, port=PORT, threaded=True)
