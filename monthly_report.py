# -*- coding: utf-8 -*-
"""月报改造模块：规范化数据模型、字典、迁移回填与只读接口。

设计依据：
- docs/月报指标与数据来源规格表.md
- docs/月报数据缺口与改造清单.md

边界（与改造清单 0.2 一致）：
- 只新增表和新增字段，不删除、不改写任何既有业务语义；
- 旧表、旧字段、旧接口保持原样，月报口径只读本模块的规范化表；
- 迁移幂等、可重复执行；未分类和待审核记录一律保留，不静默丢弃；
- 影响字段（教学中断、停机时长等）迁移时保持 NULL，不从工单状态推断为 0；
- 未导入、缺失、未映射一律输出缺失状态，不写成 0。
"""
import hashlib
import json
import re
import threading
import time
import uuid

CALIBER_VERSION = 'monthly-v2'
TEMPLATE_VERSION = 'monthly-template-v1'
SCHEMA_VERSION = 1
MIGRATION_KEY = 'monthly_backfill_v2'
# 迁移会长时间占用写事务，界面触发时用进程内锁挡住并发重复执行
_MIGRATE_LOCK = threading.Lock()
# 排课解析器当前没有版本常量；历史数据按导入时的解析器标记为 legacy，
# 后续解析器升级时由导入流程写入真实版本号。
LEGACY_PARSER_VERSION = 'schedule-parser-legacy'

SITE_TYPES = ('media', 'lab', 'unallocated')
ROOM_CLASSES = ('room', 'layout', 'unknown')
RECORD_STATUSES = ('valid', 'pending_review', 'excluded', 'cancelled', 'duplicate')

# 指标规格表 1.3：工作类型字典
WORK_TYPES = (
    ('inspection_shift', '日常巡检班次', 1, 0, 0, 10, '一条记录代表一个实际完成的巡检班次'),
    ('repair_service', '维修及服务', 0, 1, 0, 20, '故障处理、服务、调整、借用、整理等'),
    ('system_update', '系统/软件/网络更新', 0, 1, 1, 30, '维修及服务的子集；一条记录代表一项更新'),
    ('exam_support', '考试保障', 0, 0, 0, 40, '专项事件会话，不计入维修'),
    ('installation_support', '安装配合与审验', 0, 0, 0, 50, '专项数量单独统计'),
    ('special_project', '专项维护', 0, 0, 0, 60, '采购、灯泡、电池保障等专项工作'),
    ('environment_work', '环境与网络专项', 0, 0, 0, 70, '弱电间整理、网络改造等'),
    ('tool_project', '工具建设', 0, 0, 0, 80, '运维工具开发和推广'),
)

# 指标规格表 OPS-007：标准故障分组
FAULT_GROUPS = (
    ('FG_ZK', '中控/开机故障', '中控、开机、无法开机等', 10),
    ('FG_YP', '音频/麦克风', '音频、麦克风、话筒等', 20),
    ('FG_SVC', '服务类及其他', '服务、咨询、借用、整理等非设备故障', 30),
    ('FG_TY', '投影仪问题', '投影、灯泡、幕布等', 40),
    ('FG_WL', '网络/软件', '网络、软件、系统、认证等', 50),
    ('FG_XC', '线材/其他', '线材、转接线及其他', 60),
    ('FG_XS', '显示器问题', '显示器、屏幕等', 70),
)

# 现有故障类型名称 → 标准故障组（含历史遗留的「服务类」与标准名「服务类及其他」）
FAULT_GROUP_MAPPINGS = (
    ('中控/开机故障', 'FG_ZK'),
    ('音频/麦克风', 'FG_YP'),
    ('服务类', 'FG_SVC'),
    ('服务类及其他', 'FG_SVC'),
    ('投影仪问题', 'FG_TY'),
    ('网络/软件', 'FG_WL'),
    ('线材/其他', 'FG_XC'),
    ('显示器问题', 'FG_XS'),
)

# 关键设备与安装项目关键字已改为可维护字典（keyword_defs），这里只保留默认种子。
# 已确认的关键设备（2026-12-09 业务确认）
KEY_ASSET_SEED = (
    ('功放', '功放'),
    ('小蜜蜂', '无线话筒'),
    ('交换机', '网络设备'),
    ('配线架', '网络设备'),
)
# 关键设备扩充清单：2026-12-10 业务确认全部启用
KEY_ASSET_PROPOSED = (
    ('投影仪', '显示设备'),
    ('中控', '中控设备'),
    ('幕布', '显示设备'),
    ('服务器', '计算设备'),
    ('存储', '计算设备'),
    ('无线AP', '网络设备'),
    ('话筒', '音频设备'),
    ('音响', '音频设备'),
    ('摄像头', '监控设备'),
    ('广播', '广播设备'),
    ('屏蔽仪', '屏蔽设备'),
)
# 安装项目设备：既不是耗材也不是关键设备更换，需人工录入专项事件
INSTALL_ITEM_SEED = ('屏蔽仪', '监控摄像机', 'IP广播', '广播')
# 与安装项目关键字重叠的关键设备：按关键设备优先判定，并在证据中标记重叠，交人工复核
KEYWORD_ACTIVATION_KEY = 'monthly_keyword_activation_2026_12_10'

PATROL_STAGE_NAMES = ('日常巡检', '巡检', '课前巡检')
SYS_UPDATE_STAGE_NAMES = ('系统软件更新', '系统/软件更新')

# 排课版式行（不是教室）。含 2026-12-09 业务确认的「机房」分组标题。
LAYOUT_PATTERNS = (
    (r'^待定$', '待定占位行'),
    (r'^松江体育馆电化$', '体育馆分组标题'),
    (r'^松1254\(不使用\)$', '标注不使用'),
    (r'^机房$', '人工确认：分组标题，不是教室'),
)
# 人工确认归属的教室（2026-12-09）：同传室归入其他区域
CONFIRMED_ROOM_MAPPINGS = (
    ('1号学院楼同传室', '1号学院楼', 'unallocated', 'room', '人工确认归属其他区域'),
)

TABLE_DDL = (
    """CREATE TABLE IF NOT EXISTS work_records (
        id TEXT PRIMARY KEY,
        legacy_ticket_no TEXT,
        work_date TEXT NOT NULL,
        occurred_at TEXT,
        site_type TEXT NOT NULL,
        building TEXT,
        room TEXT,
        work_type TEXT,
        fault_group TEXT,
        fault_detail TEXT,
        record_status TEXT NOT NULL,
        actual_work INTEGER NOT NULL DEFAULT 1,
        source_type TEXT NOT NULL,
        source_id TEXT,
        source_batch_id TEXT,
        source_row_no INTEGER,
        patrol_task_id TEXT,
        special_event_id TEXT,
        summary TEXT,
        detail TEXT,
        action TEXT,
        assignee TEXT,
        created_by TEXT,
        impact_level TEXT,
        teaching_interrupted INTEGER,
        downtime_minutes INTEGER,
        affected_classes INTEGER,
        affected_rooms INTEGER,
        major_incident INTEGER,
        impact_note TEXT,
        impact_evidence_json TEXT,
        exclusion_reason TEXT,
        evidence_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS work_type_defs (
        code TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        counts_inspection INTEGER NOT NULL DEFAULT 0,
        counts_repair INTEGER NOT NULL DEFAULT 0,
        counts_update INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0,
        description TEXT)""",
    """CREATE TABLE IF NOT EXISTS fault_groups (
        code TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT,
        active INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS fault_group_mappings (
        source_fault_name TEXT NOT NULL,
        fault_group_code TEXT NOT NULL,
        site_type TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        confirmed_by TEXT,
        confirmed_at TEXT,
        PRIMARY KEY (source_fault_name, fault_group_code, site_type))""",
    """CREATE TABLE IF NOT EXISTS site_mappings (
        id TEXT PRIMARY KEY,
        match_target TEXT NOT NULL DEFAULT 'room',
        match_type TEXT NOT NULL,
        match_pattern TEXT NOT NULL,
        site_type TEXT NOT NULL,
        room_class TEXT NOT NULL DEFAULT 'room',
        building TEXT,
        priority INTEGER NOT NULL DEFAULT 100,
        enabled INTEGER NOT NULL DEFAULT 1,
        source TEXT NOT NULL DEFAULT 'manual',
        confirmed_by TEXT,
        confirmed_at TEXT,
        note TEXT)""",
    """CREATE TABLE IF NOT EXISTS schedule_coverage (
        date TEXT PRIMARY KEY,
        expected INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL,
        source_type TEXT,
        source_ref TEXT,
        source_sha256 TEXT,
        confirmed_by TEXT,
        confirmed_at TEXT,
        note TEXT)""",
    """CREATE TABLE IF NOT EXISTS schedule_slot_occupancy (
        date TEXT NOT NULL,
        room_name TEXT NOT NULL,
        slot_index INTEGER NOT NULL,
        kind TEXT NOT NULL,
        slot_minutes INTEGER,
        raw_marks_json TEXT,
        source_page INTEGER,
        source_sha256 TEXT,
        conflict_flag INTEGER NOT NULL DEFAULT 0,
        resolution_status TEXT NOT NULL DEFAULT 'resolved',
        resolution_note TEXT,
        PRIMARY KEY (date, room_name, slot_index))""",
    """CREATE TABLE IF NOT EXISTS schedule_parse_issues (
        id TEXT PRIMARY KEY,
        date TEXT,
        source_sha256 TEXT,
        page_no INTEGER,
        issue_type TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'warning',
        detail TEXT,
        status TEXT NOT NULL DEFAULT 'open',
        resolved_by TEXT,
        resolved_at TEXT,
        resolution_note TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS work_calendar (
        date TEXT NOT NULL,
        site_type TEXT NOT NULL,
        expected INTEGER NOT NULL DEFAULT 1,
        reason TEXT,
        source TEXT NOT NULL DEFAULT 'manual',
        confirmed_by TEXT,
        confirmed_at TEXT,
        note TEXT,
        PRIMARY KEY (date, site_type))""",
    """CREATE TABLE IF NOT EXISTS material_usages (
        id TEXT PRIMARY KEY,
        work_record_id TEXT,
        usage_date TEXT,
        material_name TEXT NOT NULL,
        material_category TEXT,
        site_type TEXT,
        building TEXT,
        room TEXT,
        quantity_type TEXT NOT NULL DEFAULT 'exact',
        quantity_exact INTEGER,
        quantity_min INTEGER,
        quantity_max INTEGER,
        unit TEXT,
        report_quantity_min REAL,
        report_quantity_max REAL,
        report_unit TEXT,
        conversion_factor REAL,
        formula TEXT,
        basis TEXT,
        evidence_json TEXT,
        source_batch_id TEXT,
        source_row_no INTEGER,
        status TEXT NOT NULL DEFAULT 'pending',
        created_by TEXT,
        approved_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS material_catalog (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        category TEXT,
        default_unit TEXT,
        report_unit TEXT,
        conversion_factor REAL,
        active INTEGER NOT NULL DEFAULT 1,
        source TEXT NOT NULL DEFAULT 'settings',
        confirmed_by TEXT,
        confirmed_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS keyword_defs (
        keyword TEXT NOT NULL,
        kind TEXT NOT NULL,
        category TEXT,
        active INTEGER NOT NULL DEFAULT 1,
        source TEXT NOT NULL DEFAULT 'manual',
        confirmed_by TEXT,
        confirmed_at TEXT,
        note TEXT,
        PRIMARY KEY (keyword, kind))""",
    """CREATE TABLE IF NOT EXISTS asset_replacements (
        id TEXT PRIMARY KEY,
        replacement_date TEXT,
        asset_name TEXT NOT NULL,
        asset_category TEXT,
        quantity INTEGER,
        unit TEXT,
        site_type TEXT,
        building TEXT,
        room TEXT,
        replacement_type TEXT,
        work_record_id TEXT,
        special_event_id TEXT,
        old_asset_sn TEXT,
        new_asset_sn TEXT,
        reason TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        source_type TEXT NOT NULL DEFAULT 'legacy',
        source_batch_id TEXT,
        evidence_json TEXT,
        created_by TEXT,
        approved_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS special_events (
        id TEXT PRIMARY KEY,
        event_type TEXT NOT NULL,
        title TEXT,
        start_date TEXT,
        end_date TEXT,
        site_type TEXT,
        building TEXT,
        room TEXT,
        status TEXT NOT NULL DEFAULT 'planned',
        description TEXT,
        source_type TEXT NOT NULL DEFAULT 'manual',
        source_batch_id TEXT,
        evidence_json TEXT,
        created_by TEXT,
        approved_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS special_event_sessions (
        id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        session_date TEXT,
        session_label TEXT,
        site_type TEXT,
        building TEXT,
        room TEXT,
        status TEXT NOT NULL DEFAULT 'planned',
        evidence_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS special_event_items (
        id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        item_type TEXT,
        item_name TEXT,
        location TEXT,
        quantity REAL,
        unit TEXT,
        report_quantity REAL,
        report_unit TEXT,
        status TEXT NOT NULL DEFAULT 'planned',
        evidence_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS import_batches (
        id TEXT PRIMARY KEY,
        source_type TEXT,
        file_name TEXT,
        sha256 TEXT,
        imported_at TEXT NOT NULL,
        imported_by TEXT,
        parser_version TEXT,
        status TEXT NOT NULL DEFAULT 'success',
        row_count INTEGER NOT NULL DEFAULT 0,
        accepted_count INTEGER NOT NULL DEFAULT 0,
        skipped_count INTEGER NOT NULL DEFAULT 0,
        failed_count INTEGER NOT NULL DEFAULT 0,
        min_date TEXT,
        max_date TEXT,
        error_json TEXT,
        note TEXT)""",
    """CREATE TABLE IF NOT EXISTS import_rows (
        batch_id TEXT NOT NULL,
        row_no INTEGER NOT NULL,
        raw_json TEXT,
        status TEXT NOT NULL,
        error TEXT,
        target_table TEXT,
        target_id TEXT,
        PRIMARY KEY (batch_id, row_no))""",
    """CREATE TABLE IF NOT EXISTS report_runs (
        id TEXT PRIMARY KEY,
        month TEXT NOT NULL,
        run_no INTEGER NOT NULL,
        caliber_version TEXT NOT NULL,
        template_version TEXT,
        parser_version TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        cutoff_at TEXT,
        generated_at TEXT,
        generated_by TEXT,
        approved_at TEXT,
        approved_by TEXT,
        source_snapshot_hash TEXT,
        metric_snapshot_hash TEXT,
        narrative_snapshot_hash TEXT,
        parent_run_id TEXT,
        note TEXT)""",
    """CREATE TABLE IF NOT EXISTS report_sources (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        source_type TEXT,
        source_ref TEXT,
        source_name TEXT,
        sha256 TEXT,
        imported_at TEXT,
        imported_by TEXT,
        row_count INTEGER,
        min_date TEXT,
        max_date TEXT,
        skipped_count INTEGER,
        failed_count INTEGER,
        query_json TEXT,
        snapshot_hash TEXT)""",
    """CREATE TABLE IF NOT EXISTS report_metrics (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        metric_id TEXT NOT NULL,
        dimension_json TEXT NOT NULL DEFAULT '{}',
        raw_value_json TEXT,
        effective_value_json TEXT,
        unit TEXT,
        formula_version TEXT,
        data_status TEXT,
        quality_status TEXT,
        coverage_json TEXT,
        source_refs_json TEXT,
        adjustment_refs_json TEXT,
        quality_flags_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (run_id, metric_id, dimension_json))""",
    """CREATE TABLE IF NOT EXISTS report_evidence (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        metric_id TEXT,
        dimension_json TEXT,
        source_table TEXT,
        source_pk TEXT,
        raw_json TEXT,
        sha256 TEXT,
        source_ref_json TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS report_adjustments (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        metric_id TEXT NOT NULL,
        dimension_json TEXT NOT NULL DEFAULT '{}',
        adjustment_mode TEXT NOT NULL,
        before_json TEXT,
        after_json TEXT,
        reason TEXT,
        formula TEXT,
        basis TEXT,
        evidence_json TEXT,
        created_by TEXT,
        created_at TEXT NOT NULL,
        review_status TEXT NOT NULL DEFAULT 'pending',
        reviewed_by TEXT,
        reviewed_at TEXT,
        review_note TEXT)""",
    """CREATE TABLE IF NOT EXISTS report_issues (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        issue_type TEXT,
        severity TEXT NOT NULL DEFAULT 'warning',
        metric_id TEXT,
        dimension_json TEXT,
        detail TEXT,
        source_refs_json TEXT,
        status TEXT NOT NULL DEFAULT 'open',
        resolved_by TEXT,
        resolved_at TEXT,
        resolution_note TEXT)""",
    """CREATE TABLE IF NOT EXISTS report_narratives (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        section_key TEXT NOT NULL,
        agent_key TEXT,
        model_name TEXT,
        prompt_version TEXT,
        content TEXT,
        citations_json TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL,
        reviewed_by TEXT,
        reviewed_at TEXT,
        review_note TEXT)""",
    """CREATE TABLE IF NOT EXISTS report_approvals (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        action TEXT NOT NULL,
        actor TEXT,
        acted_at TEXT NOT NULL,
        note TEXT)""",
)

INDEX_DDL = (
    'CREATE INDEX IF NOT EXISTS idx_wr_date ON work_records(work_date)',
    'CREATE INDEX IF NOT EXISTS idx_wr_site ON work_records(site_type)',
    'CREATE INDEX IF NOT EXISTS idx_wr_type ON work_records(work_type)',
    'CREATE INDEX IF NOT EXISTS idx_wr_status ON work_records(record_status)',
    'CREATE INDEX IF NOT EXISTS idx_wr_ticket ON work_records(legacy_ticket_no)',
    'CREATE INDEX IF NOT EXISTS idx_wr_patrol ON work_records(patrol_task_id)',
    'CREATE INDEX IF NOT EXISTS idx_wr_event ON work_records(special_event_id)',
    'CREATE INDEX IF NOT EXISTS idx_wr_source ON work_records(source_type, source_id)',
    'CREATE INDEX IF NOT EXISTS idx_sm_target ON site_mappings(match_target, enabled, priority)',
    'CREATE INDEX IF NOT EXISTS idx_sso_date ON schedule_slot_occupancy(date)',
    'CREATE INDEX IF NOT EXISTS idx_spi_status ON schedule_parse_issues(status, severity)',
    'CREATE INDEX IF NOT EXISTS idx_mu_date ON material_usages(usage_date)',
    'CREATE INDEX IF NOT EXISTS idx_mu_status ON material_usages(status)',
    'CREATE INDEX IF NOT EXISTS idx_ar_date ON asset_replacements(replacement_date)',
    'CREATE INDEX IF NOT EXISTS idx_se_type ON special_events(event_type, status)',
    'CREATE INDEX IF NOT EXISTS idx_ses_event ON special_event_sessions(event_id)',
    'CREATE INDEX IF NOT EXISTS idx_sei_event ON special_event_items(event_id)',
    'CREATE INDEX IF NOT EXISTS idx_ir_batch ON import_rows(batch_id, status)',
    'CREATE INDEX IF NOT EXISTS idx_rr_month ON report_runs(month, run_no)',
    'CREATE INDEX IF NOT EXISTS idx_rm_run ON report_metrics(run_id, metric_id)',
    'CREATE INDEX IF NOT EXISTS idx_radj_run ON report_adjustments(run_id, review_status)',
    'CREATE INDEX IF NOT EXISTS idx_rissue_run ON report_issues(run_id, status, severity)',
)

# 改造清单 4.x：现有表只新增字段，不改不删既有字段
COLUMN_UPGRADES = (
    ('tickets_mart', (
        ('work_record_id', 'work_record_id TEXT'),
        ('work_type', 'work_type TEXT'),
        ('work_date', 'work_date TEXT'),
        ('site_type', 'site_type TEXT'),
        ('fault_group', 'fault_group TEXT'),
        ('record_status', 'record_status TEXT'),
        ('actual_work', 'actual_work INTEGER'),
        ('source_batch_id', 'source_batch_id TEXT'),
        ('source_row_no', 'source_row_no INTEGER'),
        ('impact_level', 'impact_level TEXT'),
        ('teaching_interrupted', 'teaching_interrupted INTEGER'),
        ('downtime_minutes', 'downtime_minutes INTEGER'),
        ('affected_classes', 'affected_classes INTEGER'),
        ('affected_rooms', 'affected_rooms INTEGER'),
        ('major_incident', 'major_incident INTEGER'),
        ('impact_evidence_json', 'impact_evidence_json TEXT'),
    )),
    ('patrols_mart', (
        ('work_record_id', 'work_record_id TEXT'),
        ('actual_work', 'actual_work INTEGER'),
        ('site_type', 'site_type TEXT'),
        ('source_batch_id', 'source_batch_id TEXT'),
        ('exclusion_reason', 'exclusion_reason TEXT'),
        # 旧库快照可能没有这两列，补齐后 migrate / OPS-004 才能稳定读取
        ('building', 'building TEXT NOT NULL DEFAULT ""'),
        ('auto', 'auto INTEGER NOT NULL DEFAULT 0'),
    )),
    ('part_usage_mart', (
        ('material_usage_id', 'material_usage_id TEXT'),
        ('material_category', 'material_category TEXT'),
        ('quantity_type', 'quantity_type TEXT'),
        ('quantity_min', 'quantity_min INTEGER'),
        ('quantity_max', 'quantity_max INTEGER'),
        ('report_unit', 'report_unit TEXT'),
        ('conversion_factor', 'conversion_factor REAL'),
        ('evidence_json', 'evidence_json TEXT'),
        ('status', 'status TEXT'),
    )),
    ('schedule_days', (
        ('parser_version', 'parser_version TEXT'),
        ('coverage_status', 'coverage_status TEXT'),
        ('quality_status', 'quality_status TEXT'),
    )),
    ('schedule_rooms', (
        ('site_type', 'site_type TEXT'),
        ('room_class', 'room_class TEXT'),
        ('mapping_id', 'mapping_id TEXT'),
        ('raw_special', 'raw_special INTEGER'),
        ('quality_flags_json', 'quality_flags_json TEXT'),
    )),
    ('work_records', (
        ('reviewed_by', 'reviewed_by TEXT'),
        ('reviewed_at', 'reviewed_at TEXT'),
        ('review_note', 'review_note TEXT'),
    )),
)


def now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _hash_id(prefix, *parts):
    raw = '|'.join(str(p or '') for p in parts)
    return prefix + hashlib.sha1(raw.encode('utf-8')).hexdigest()[:20].upper()


def _sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _table_cols(c, table):
    try:
        return [r[1] for r in c.execute('PRAGMA table_info(%s)' % table).fetchall()]
    except Exception:
        return []


def _table_exists(c, table):
    row = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table,)).fetchone()
    return bool(row)


def ensure_schema(conn):
    """幂等建表和补字段；返回本次实际新增的字段 {表: [字段]}。"""
    c = conn.cursor()
    for ddl in TABLE_DDL:
        c.execute(ddl)
    for idx in INDEX_DDL:
        c.execute(idx)
    added = {}
    for table, cols in COLUMN_UPGRADES:
        if not _table_exists(c, table):
            continue
        existing = set(_table_cols(c, table))
        for name, ddl in cols:
            if name in existing:
                continue
            c.execute('ALTER TABLE %s ADD COLUMN %s' % (table, ddl))
            added.setdefault(table, []).append(name)
    c.execute('INSERT OR REPLACE INTO state_meta (key, value, updated_at) VALUES (?,?,?)',
              ('monthly_schema_version', str(SCHEMA_VERSION), now_iso()))
    return added


# ---------- 字典和站点映射 ----------

def _site_type_of_room(room):
    no = str(room.get('no') or '').strip()
    rtype = str(room.get('roomType') or '').strip()
    if '机房' in rtype or '机房' in no:
        return 'lab'
    if '多媒体' in rtype:
        return 'media'
    return 'unallocated'


def _keyword_overlap(keyword):
    """该关键设备关键字同时命中的安装项目关键字（按迁移时的子串匹配口径）。"""
    return [k for k in INSTALL_ITEM_SEED if k in keyword or keyword in k]


def _key_asset_note(keyword):
    note = '关键设备扩充清单，2026-12-10 业务确认启用'
    overlap = _keyword_overlap(keyword)
    if overlap:
        note += '；与安装项目关键字重叠（%s），按关键设备优先判定并标记待人工复核' % '、'.join(overlap)
    return note


def _activate_confirmed_keywords(c, now):
    """把历史库中仍停在「待确认」的扩充关键字一次性启用；只执行一次，不覆盖其后的人工调整。"""
    if c.execute('SELECT 1 FROM state_meta WHERE key=?', (KEYWORD_ACTIVATION_KEY,)).fetchone():
        return
    for keyword, category in KEY_ASSET_PROPOSED:
        c.execute("UPDATE keyword_defs SET active=1, category=?, confirmed_by='业务确认', "
                  'confirmed_at=?, note=? WHERE keyword=? AND kind=? AND active=0 '
                  'AND confirmed_by IS NULL',
                  (category, now, _key_asset_note(keyword), keyword, 'key_asset'))
    c.execute('INSERT OR REPLACE INTO state_meta (key, value, updated_at) VALUES (?,?,?)',
              (KEYWORD_ACTIVATION_KEY, now, now))


def seed_dictionaries(conn, state_obj=None):
    """写入工作类型、故障组、故障映射、站点映射和耗材字典（只增不改）。"""
    c = conn.cursor()
    now = now_iso()
    settings = ((state_obj or {}).get('settings') or {}) if isinstance(state_obj, dict) else {}

    for code, label, ci, cr, cu, order, desc in WORK_TYPES:
        c.execute('INSERT OR IGNORE INTO work_type_defs '
                  '(code, label, counts_inspection, counts_repair, counts_update, active, sort_order, description) '
                  'VALUES (?,?,?,?,?,1,?,?)', (code, label, ci, cr, cu, order, desc))
    for code, name, desc, order in FAULT_GROUPS:
        c.execute('INSERT OR IGNORE INTO fault_groups (code, name, description, active, sort_order) '
                  'VALUES (?,?,?,1,?)', (code, name, desc, order))
    for src_name, group_code in FAULT_GROUP_MAPPINGS:
        c.execute('INSERT OR IGNORE INTO fault_group_mappings '
                  '(source_fault_name, fault_group_code, site_type, active, confirmed_by, confirmed_at) '
                  'VALUES (?,?,?,1,?,?)', (src_name, group_code, '', 'system-seed', now))

    # 站点映射：教室台账（精确）+ 课时统计范围（正则）+ 显式机房/版式规则
    rooms = [r for r in (settings.get('rooms') or []) if isinstance(r, dict)]
    by_no = {}
    for r in rooms:
        no = str(r.get('no') or '').strip()
        if no:
            by_no.setdefault(no, set()).add(str(r.get('building') or '').strip())
    for r in rooms:
        no = str(r.get('no') or '').strip()
        building = str(r.get('building') or '').strip()
        if not no:
            continue
        site_type = _site_type_of_room(r)
        if building:
            _insert_site_mapping(c, 'room', 'exact', building + '|' + no, site_type, 'room',
                                 building, 10, 'settings', '教室台账（楼栋+教室号）')
        if len(by_no.get(no) or ()) <= 1:
            _insert_site_mapping(c, 'room', 'exact', no, site_type, 'room',
                                 building, 20, 'settings', '教室台账（教室号）')
    # 楼栋级映射：仅当该楼栋下所有教室属于同一区域时才生成，避免隐式推断
    building_types = {}
    for r in rooms:
        building = str(r.get('building') or '').strip()
        if not building:
            continue
        building_types.setdefault(building, set()).add(_site_type_of_room(r))
    for building, types in building_types.items():
        if len(types) == 1:
            _insert_site_mapping(c, 'building', 'exact', building, types.pop(), 'room',
                                 building, 60, 'settings', '楼栋下教室区域一致时生成')

    for z in ((settings.get('scheduleScope') or {}).get('zones') or []):
        if not isinstance(z, dict) or z.get('enabled') is False:
            continue
        pattern = str(z.get('match') or '').strip()
        if not pattern:
            continue
        zone_name = str(z.get('zone') or z.get('name') or '').strip()
        site_type = 'lab' if '机房' in zone_name else ('media' if '多媒体' in zone_name else 'unallocated')
        _insert_site_mapping(c, 'room', 'regex', pattern, site_type, 'room',
                             '', 50, 'settings', '课时统计范围配置')
    _insert_site_mapping(c, 'room', 'regex', r'^图文\d+号机房$', 'lab', 'room', '', 40,
                         'system-seed', '机房名称显式映射')
    # 机房名称清单不固定（2026-12-09 确认）：按关键字判定，需要排除时新增更高优先级规则
    _insert_site_mapping(c, 'room', 'regex', '机房', 'lab', 'room', '', 45, 'system-seed',
                         '机房名称清单不固定，按关键字判定')
    for pattern, note in LAYOUT_PATTERNS:
        _insert_site_mapping(c, 'room', 'regex', pattern, 'unallocated', 'layout', '', 5,
                             'system-seed', note)
    for name, building, site_type, room_class, note in CONFIRMED_ROOM_MAPPINGS:
        _insert_site_mapping(c, 'room', 'exact', name, site_type, room_class, building, 15,
                             'manual', note, confirmed_by='业务确认')

    # 关键字字典：关键设备（已确认 + 2026-12-10 确认全部启用的扩充清单）与安装项目设备
    for keyword, category in KEY_ASSET_SEED:
        c.execute('INSERT OR IGNORE INTO keyword_defs '
                  '(keyword, kind, category, active, source, confirmed_by, confirmed_at, note) '
                  'VALUES (?,?,?,1,?,?,?,?)',
                  (keyword, 'key_asset', category, 'manual', '业务确认', now, '已确认的关键设备类别'))
    for keyword, category in KEY_ASSET_PROPOSED:
        c.execute('INSERT OR IGNORE INTO keyword_defs '
                  '(keyword, kind, category, active, source, confirmed_by, confirmed_at, note) '
                  'VALUES (?,?,?,1,?,?,?,?)',
                  (keyword, 'key_asset', category, 'manual', '业务确认', now,
                   _key_asset_note(keyword)))
    for keyword in INSTALL_ITEM_SEED:
        c.execute('INSERT OR IGNORE INTO keyword_defs '
                  '(keyword, kind, category, active, source, confirmed_by, confirmed_at, note) '
                  'VALUES (?,?,?,1,?,?,?,?)',
                  (keyword, 'install_item', '安装项目设备', 'manual', '业务确认', now,
                   '需人工录入专项事件，不计入耗材和关键设备更换'))
    _activate_confirmed_keywords(c, now)

    for p in (settings.get('partCatalog') or []):
        if not isinstance(p, dict):
            continue
        name = str(p.get('name') or '').strip()
        if not name:
            continue
        c.execute('INSERT OR IGNORE INTO material_catalog '
                  '(id, name, category, default_unit, report_unit, conversion_factor, active, source, '
                  'confirmed_by, confirmed_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (str(p.get('id') or _hash_id('MC-', name)), name, str(p.get('category') or ''),
                   str(p.get('unit') or ''), str(p.get('reportUnit') or ''),
                   p.get('conversionFactor'), 1 if p.get('active', True) else 0,
                   'settings', 'system-seed', now))
    return True


def _insert_site_mapping(c, target, mtype, pattern, site_type, room_class, building,
                         priority, source, note, confirmed_by=None):
    mid = _hash_id('SM-', target, mtype, pattern)
    c.execute('INSERT OR IGNORE INTO site_mappings '
              '(id, match_target, match_type, match_pattern, site_type, room_class, building, '
              'priority, enabled, source, confirmed_by, confirmed_at, note) '
              'VALUES (?,?,?,?,?,?,?,?,1,?,?,?,?)',
              (mid, target, mtype, pattern, site_type, room_class, building, priority,
               source, confirmed_by or ('system-seed' if source != 'manual' else None),
               now_iso() if (confirmed_by or source != 'manual') else None, note))


def load_site_mappings(conn):
    """返回按优先级排序的启用映射列表。"""
    rows = conn.execute(
        'SELECT id, match_target, match_type, match_pattern, site_type, room_class, priority '
        'FROM site_mappings WHERE enabled=1 ORDER BY priority ASC, id ASC').fetchall()
    out = []
    for r in rows:
        item = dict(r)
        if item['match_type'] == 'regex':
            try:
                item['rx'] = re.compile(item['match_pattern'])
            except re.error:
                continue
        out.append(item)
    return out


def resolve_site(mappings, room, building):
    """按显式映射判定站点；返回 (site_type, room_class, mapping_id, 是否命中)。

    mappings 已按优先级排序：精确与正则统一按优先级比较，避免楼栋级精确规则
    压过教室级正则规则。
    """
    room = str(room or '').strip()
    building = str(building or '').strip()
    keys = []
    if room:
        if building:
            keys.append(('room', building + '|' + room))
        keys.append(('room', room))
    if building:
        keys.append(('building', building))
    for m in mappings:
        for target, value in keys:
            if m['match_target'] != target:
                continue
            if m['match_type'] == 'exact':
                hit = m['match_pattern'] == value
            else:
                hit = bool(m['rx'].search(value))
            if hit:
                return m['site_type'], m['room_class'], m['id'], True
    return 'unallocated', 'unknown', None, False


def load_fault_group_map(conn):
    rows = conn.execute('SELECT source_fault_name, fault_group_code FROM fault_group_mappings '
                        'WHERE active=1').fetchall()
    return {str(r['source_fault_name']).strip(): r['fault_group_code'] for r in rows}


def load_keywords(conn):
    """返回启用关键字：{'key_asset': [(关键字, 类别)], 'install_item': [(关键字, 类别)]}。

    只取 active=1 的行；扩充建议（active=0）在业务确认前不参与判定。
    """
    out = {'key_asset': [], 'install_item': []}
    for r in conn.execute('SELECT keyword, kind, category FROM keyword_defs WHERE active=1 '
                          'ORDER BY kind, keyword').fetchall():
        kind = str(r['kind'] or '')
        if kind not in out:
            continue
        out[kind].append((str(r['keyword']), str(r['category'] or '')))
    return out


# ---------- 迁移 ----------

def _batch_start(c, batch_id, source_type, file_name, ids, actor, note, parser_version=None):
    sha = _sha256_text('\n'.join(sorted(str(i) for i in ids)))
    c.execute('INSERT OR REPLACE INTO import_batches '
              '(id, source_type, file_name, sha256, imported_at, imported_by, parser_version, '
              'status, row_count, accepted_count, skipped_count, failed_count, note) '
              'VALUES (?,?,?,?,?,?,?,?,0,0,0,0,?)',
              (batch_id, source_type, file_name, sha, now_iso(), actor,
               parser_version or LEGACY_PARSER_VERSION, 'partial', note))


def _batch_finish(c, batch_id, counts, min_date, max_date):
    c.execute('UPDATE import_batches SET status=?, row_count=?, accepted_count=?, skipped_count=?, '
              'failed_count=?, min_date=?, max_date=? WHERE id=?',
              ('success' if not counts.get('failed') else 'partial',
               counts.get('total', 0), counts.get('accepted', 0), counts.get('skipped', 0),
               counts.get('failed', 0), min_date, max_date, batch_id))


def _import_row(c, batch_id, row_no, raw, status, error, target_table, target_id):
    c.execute('INSERT OR REPLACE INTO import_rows '
              '(batch_id, row_no, raw_json, status, error, target_table, target_id) '
              'VALUES (?,?,?,?,?,?,?)',
              (batch_id, row_no, json.dumps(raw, ensure_ascii=False), status, error,
               target_table, target_id))


def _ticket_uid_map(state_obj):
    """工单编号 → 稳定 uid；编号被顶替后工作记录 ID 仍保持不变。"""
    out = {}
    if not isinstance(state_obj, dict):
        return out
    for t in (state_obj.get('tickets') or []):
        if not isinstance(t, dict):
            continue
        no = str(t.get('no') or '').strip()
        uid = str(t.get('uid') or '').strip()
        if no and uid:
            out[no] = uid
    return out


def _migrate_patrol_tasks(c, mappings, batch_id, actor, stats):
    """巡视任务 → 工作记录：只有人工完成的班次算实际工作。"""
    rows = c.execute('SELECT * FROM patrols_mart ORDER BY date, id').fetchall()
    stats['patrolTasks'] = {'total': len(rows), 'actual': 0, 'autoExcluded': 0, 'skipped': 0}
    task_records = {}
    for idx, p in enumerate(rows, 1):
        pid = str(p['id'] or '')
        status = str(p['status'] or '')
        auto = int(p['auto'] or 0)
        date = str(p['date'] or '')[:10]
        raw = {'id': pid, 'date': date, 'period': p['period'], 'status': status,
               'auto': auto, 'building': p['building'], 'log_no': p['log_no']}
        if not date:
            _import_row(c, batch_id, idx, raw, 'failed', '缺少日期', 'work_records', None)
            stats['patrolTasks']['skipped'] += 1
            continue
        if status != 'done':
            _import_row(c, batch_id, idx, raw, 'skipped', '任务未完成（%s）' % status,
                        'work_records', None)
            stats['patrolTasks']['skipped'] += 1
            continue
        site_type, _room_class, mapping_id, matched = resolve_site(
            mappings, '', str(p['building'] or ''))
        wr_id = _hash_id('WR-', 'patrol', pid)
        if auto:
            record_status, actual, reason = 'excluded', 0, '超时自动补录，非实际班次'
            stats['patrolTasks']['autoExcluded'] += 1
        else:
            record_status, actual, reason = 'valid', 1, ''
            stats['patrolTasks']['actual'] += 1
        c.execute('INSERT OR IGNORE INTO work_records '
                  '(id, legacy_ticket_no, work_date, occurred_at, site_type, building, room, '
                  'work_type, fault_group, fault_detail, record_status, actual_work, source_type, '
                  'source_id, source_batch_id, source_row_no, patrol_task_id, summary, detail, '
                  'action, assignee, created_by, exclusion_reason, evidence_json, created_at, updated_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (wr_id, None, date, str(p['at'] or ''), site_type, str(p['building'] or ''), '',
                   'inspection_shift', None, str(p['abnormal'] or ''), record_status, actual,
                   'patrol', pid, batch_id, idx, pid, str(p['name'] or ''),
                   str(p['remark'] or ''), '', str(p['by'] or p['assignee'] or ''), actor,
                   reason, json.dumps({'source': 'patrols_mart', 'id': pid,
                                       'siteMappingId': mapping_id, 'siteMatched': matched},
                                      ensure_ascii=False), now_iso(), now_iso()))
        task_records[pid] = {'work_record_id': wr_id, 'record_status': record_status,
                             'actual_work': actual, 'log_no': str(p['log_no'] or '')}
        _import_row(c, batch_id, idx, raw, 'accepted' if actual else 'skipped',
                    reason or None, 'work_records', wr_id)
    return task_records


def _migrate_tickets(c, mappings, fault_map, task_records, batch_id, actor, stats, uid_map=None,
                     task_index=None):
    rows = c.execute('SELECT * FROM tickets_mart ORDER BY created_at, id').fetchall()
    stats['tickets'] = {'total': len(rows), 'accepted': 0, 'pending': 0, 'duplicate': 0,
                        'excluded': 0, 'cancelled': 0, 'failed': 0, 'unmappedSite': 0,
                        'unclassifiedFault': 0, 'patrolLogsCounted': 0}
    log_to_task = {}
    for pid, info in sorted((task_index or {}).items(),
                            key=lambda kv: 0 if kv[1].get('status') == 'done' else 1):
        if info.get('log_no'):
            log_to_task[info['log_no']] = pid
    for idx, t in enumerate(rows, 1):
        tid = str(t['id'] or '')
        log_type = str(t['log_type'] or '').strip()
        stage = str(t['stage'] or '').strip()
        fault = str(t['fault'] or '').strip()
        status = str(t['status'] or '').strip()
        created = str(t['created_at'] or '')
        work_date = created[:10]
        raw = {'id': tid, 'created_at': created, 'log_type': log_type, 'stage': stage,
               'fault': fault, 'status': status, 'room': t['room'], 'building': t['building']}
        if not work_date:
            _import_row(c, batch_id, idx, raw, 'failed', '缺少业务日期', 'work_records', None)
            stats['tickets']['failed'] += 1
            continue

        is_patrol = log_type == 'patrol' or stage in PATROL_STAGE_NAMES
        if is_patrol:
            work_type = 'inspection_shift'
        elif stage in SYS_UPDATE_STAGE_NAMES:
            work_type = 'system_update'
        elif log_type == 'repair':
            work_type = 'repair_service'
        else:
            work_type = None

        site_type, _room_class, mapping_id, matched = resolve_site(
            mappings, t['room'], t['building'])
        if not matched:
            stats['tickets']['unmappedSite'] += 1

        fault_group = fault_map.get(fault) if work_type in ('repair_service', 'system_update') else None
        if work_type in ('repair_service', 'system_update') and not fault_group:
            stats['tickets']['unclassifiedFault'] += 1

        task_id = log_to_task.get(tid)
        task = task_records.get(task_id) if task_id else None
        task_info = (task_index or {}).get(task_id) if task_id else None
        counted_by_confirmation = False
        reason = ''
        if status == 'cancelled':
            record_status, actual, reason = 'cancelled', 0, '工单已取消'
            stats['tickets']['cancelled'] += 1
        elif work_type is None:
            record_status, actual, reason = 'pending_review', 1, '日志类型无法归入月报工作类型'
            stats['tickets']['pending'] += 1
        elif work_type == 'inspection_shift':
            if task and task['actual_work'] == 1:
                record_status, actual = 'duplicate', 0
                reason = '已由巡视任务生成实际班次'
                stats['tickets']['duplicate'] += 1
            elif task and task['actual_work'] == 0:
                record_status, actual = 'excluded', 0
                reason = '对应巡视任务为超时自动补录'
                stats['tickets']['excluded'] += 1
            elif task_info and task_info.get('status') != 'done':
                record_status, actual = 'pending_review', 1
                reason = '对应巡视任务未完成（%s），与日志冲突，需人工确认' % task_info.get('status')
                stats['tickets']['pending'] += 1
            else:
                # 2026-12-09 业务确认：无任务关联的历史巡检日志计入正式班次
                record_status, actual = 'valid', 1
                counted_by_confirmation = True
                stats['tickets']['accepted'] += 1
                stats['tickets']['patrolLogsCounted'] += 1
        elif work_type == 'system_update':
            record_status, actual, reason = 'pending_review', 1, '系统更新分类需人工确认'
            stats['tickets']['pending'] += 1
        elif fault_group:
            record_status, actual = 'valid', 1
            stats['tickets']['accepted'] += 1
        else:
            record_status, actual, reason = 'pending_review', 1, '故障未映射到标准故障组'
            stats['tickets']['pending'] += 1

        wr_id = _hash_id('WR-', 'legacy', (uid_map or {}).get(tid) or tid)
        c.execute('INSERT OR IGNORE INTO work_records '
                  '(id, legacy_ticket_no, work_date, occurred_at, site_type, building, room, '
                  'work_type, fault_group, fault_detail, record_status, actual_work, source_type, '
                  'source_id, source_batch_id, source_row_no, patrol_task_id, summary, detail, '
                  'action, assignee, created_by, exclusion_reason, evidence_json, created_at, updated_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (wr_id, tid, work_date, created, site_type, str(t['building'] or ''),
                   str(t['room'] or ''), work_type, fault_group, fault, record_status, actual,
                   'legacy', tid, batch_id, idx, task_id, str(t['remark'] or ''), '',
                   '', str(t['assignee'] or ''), actor, reason,
                   json.dumps({'source': 'tickets_mart', 'id': tid,
                               'uid': (uid_map or {}).get(tid) or '',
                               'siteMappingId': mapping_id, 'siteMatched': matched,
                               'patrolTaskStatus': (task_info or {}).get('status') or '',
                               'countedByConfirmation': counted_by_confirmation,
                               'dateAssumed': False}, ensure_ascii=False),
                   now_iso(), now_iso()))
        row_status = 'accepted' if record_status == 'valid' else (
            'failed' if record_status == 'cancelled' else 'skipped')
        _import_row(c, batch_id, idx, raw, row_status, reason or None, 'work_records', wr_id)
    return stats


def _schedule_stats():
    return {'days': 0, 'imported': 0, 'missing': 0, 'rooms': 0, 'occupancy': 0,
            'conflicts': 0, 'issues': 0, 'layout': 0, 'unmapped': 0}


def _ingest_schedule_day(c, mappings, day, room_rows, batch_id, row_no, stats, parser_version):
    """单日排课的规范化落库：覆盖状态、站点判定、时段占用与解析问题。"""
    date = str(day['date'])
    try:
        slots = json.loads(day['slots_json'] or '[]')
    except Exception:
        slots = []
    sha = str(day['source_sha256'] or '')
    source_name = str(day['source_name'] or '')
    stats['schedule']['days'] += 1

    # 派生数据按日重建，避免重复导入后残留上一次的占用和未处理问题
    c.execute('DELETE FROM schedule_slot_occupancy WHERE date=?', (date,))
    c.execute("DELETE FROM schedule_parse_issues WHERE date=? AND status='open'", (date,))

    # 覆盖状态：缺失→已导入；人工确认过「无课/不适用」的日期被数据覆盖时留痕
    prev = c.execute('SELECT status FROM schedule_coverage WHERE date=?', (date,)).fetchone()
    if prev and prev['status'] in ('confirmed_empty', 'not_applicable'):
        _add_parse_issue(c, date, sha, '人工确认被覆盖', 'warning',
                         '原状态「%s」已被本次导入的课表覆盖' % prev['status'])
        stats['schedule']['issues'] += 1
    if not prev or prev['status'] != 'imported':
        c.execute('INSERT OR REPLACE INTO schedule_coverage '
                  '(date, expected, status, source_type, source_ref, source_sha256, confirmed_by, '
                  'confirmed_at, note) VALUES (?,?,?,?,?,?,?,?,?)',
                  (date, 1, 'imported', 'pdf', source_name, sha, str(day['imported_by'] or ''),
                   str(day['imported_at'] or ''), ''))
    else:
        c.execute('UPDATE schedule_coverage SET source_type=?, source_ref=?, source_sha256=?, '
                  'confirmed_by=?, confirmed_at=? WHERE date=?',
                  ('pdf', source_name, sha, str(day['imported_by'] or ''),
                   str(day['imported_at'] or ''), date))
    c.execute('UPDATE schedule_days SET parser_version=COALESCE(parser_version, ?), '
              'coverage_status=COALESCE(coverage_status, ?), quality_status=? WHERE date=?',
              (parser_version, 'imported', 'ready', date))
    stats['schedule']['imported'] += 1

    day_issues = 0
    for r in room_rows:
        name = str(r['name'] or '')
        site_type, room_class, mapping_id, matched = resolve_site(mappings, name, r['building'])
        flags = []
        if not matched:
            flags.append('未映射')
            stats['schedule']['unmapped'] += 1
            _add_parse_issue(c, date, sha, '未映射', 'warning',
                             '教室「%s」未命中站点映射' % name)
            day_issues += 1
        if room_class == 'layout':
            flags.append('版式行')
            stats['schedule']['layout'] += 1
            _add_parse_issue(c, date, sha, '版式行', 'info',
                             '「%s」判定为版式行，不参与课时' % name)
            day_issues += 1
        elif room_class == 'unknown':
            flags.append('类型待确认')
            _add_parse_issue(c, date, sha, '未确认教室类型', 'warning',
                             '「%s」需人工确认是教室还是分组标题' % name)
            day_issues += 1
        c.execute('UPDATE schedule_rooms SET site_type=?, room_class=?, mapping_id=?, '
                  'raw_special=?, quality_flags_json=? WHERE date=? AND name=?',
                  (site_type, room_class, mapping_id, int(r['special'] or 0),
                   json.dumps(flags, ensure_ascii=False), date, name))
        stats['schedule']['rooms'] += 1
        if room_class == 'layout':
            continue
        class_mask = int(r['class_mask'] or 0)
        borrow_mask = int(r['borrow_mask'] or 0)
        exam_mask = int(r['exam_mask'] or 0) if 'exam_mask' in r.keys() else 0
        for i, slot in enumerate(slots):
            kinds = [k for k, mask in (('class', class_mask), ('exam', exam_mask),
                                       ('borrow', borrow_mask)) if mask & (1 << i)]
            if not kinds:
                continue
            slot_index = int(slot.get('index') or (i + 1))
            conflict = 1 if len(kinds) > 1 else 0
            if conflict:
                stats['schedule']['conflicts'] += 1
                _add_parse_issue(c, date, sha, '冲突', 'warning',
                                 '「%s」第 %d 节同时存在 %s' % (name, slot_index, '/'.join(kinds)))
                day_issues += 1
            c.execute('INSERT OR IGNORE INTO schedule_slot_occupancy '
                      '(date, room_name, slot_index, kind, slot_minutes, raw_marks_json, '
                      'source_page, source_sha256, conflict_flag, resolution_status, resolution_note) '
                      'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                      (date, name, slot_index, kinds[0], int(slot.get('minutes') or 45),
                       json.dumps(kinds, ensure_ascii=False), None, sha, conflict,
                       'pending' if conflict else 'resolved', ''))
            stats['schedule']['occupancy'] += 1
    if day_issues:
        c.execute('UPDATE schedule_days SET quality_status=? WHERE date=?', ('warning', date))
    stats['schedule']['issues'] += day_issues
    _import_row(c, batch_id, row_no, {'date': date, 'source_name': source_name,
                                      'rooms': len(room_rows)},
                'accepted', None, 'schedule_coverage', date)


def _load_state_obj(conn):
    row = conn.execute('SELECT json FROM state WHERE id=1').fetchone()
    if not row or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


def ingest_schedule_import(conn, dates, actor='system', parser_version=None, state_obj=None):
    """排课表导入后的规范化落库：导入批次、覆盖、站点判定、时段占用与解析问题。

    在 server.py 写完 schedule_days / schedule_rooms 之后、commit 之前调用，
    使原始数据与规范化数据处于同一事务。
    """
    c = conn.cursor()
    ensure_schema(conn)
    seed_dictionaries(conn, state_obj if state_obj is not None else _load_state_obj(conn))
    mappings = load_site_mappings(conn)
    version = parser_version or LEGACY_PARSER_VERSION
    dates = sorted({str(d) for d in (dates or [])})
    stats = {'schedule': _schedule_stats()}
    batch_id = _hash_id('SCH-', ','.join(dates), version)
    _batch_start(c, batch_id, 'pdf', '排课表导入', dates, actor, '排课表导入',
                 parser_version=version)
    for idx, date in enumerate(dates, 1):
        day = c.execute('SELECT * FROM schedule_days WHERE date=?', (date,)).fetchone()
        if not day:
            _import_row(c, batch_id, idx, {'date': date}, 'failed', '缺少排课数据', None, None)
            continue
        room_rows = c.execute('SELECT * FROM schedule_rooms WHERE date=?', (date,)).fetchall()
        _ingest_schedule_day(c, mappings, day, room_rows, batch_id, idx, stats, version)
    counts = _batch_counts(c).get(batch_id, {'total': 0, 'accepted': 0, 'skipped': 0, 'failed': 0})
    _batch_finish(c, batch_id, counts, dates[0] if dates else None, dates[-1] if dates else None)
    issues = [dict(r) for r in c.execute(
        'SELECT date, issue_type, severity, detail FROM schedule_parse_issues '
        'WHERE status=? AND date IN (%s) ORDER BY date'
        % ','.join(['?'] * len(dates)), ['open'] + dates)] if dates else []
    return {'batchId': batch_id, 'parserVersion': version, 'stats': stats['schedule'],
            'openIssues': issues}


def _migrate_schedule(c, mappings, batch_id, actor, stats):
    days = c.execute('SELECT * FROM schedule_days ORDER BY date').fetchall()
    stats['schedule'] = _schedule_stats()
    dates = [str(d['date']) for d in days]
    rooms_by_date = {}
    for r in c.execute('SELECT * FROM schedule_rooms').fetchall():
        rooms_by_date.setdefault(str(r['date']), []).append(r)

    for idx, d in enumerate(days, 1):
        _ingest_schedule_day(c, mappings, d, rooms_by_date.get(str(d['date']), []),
                             batch_id, idx, stats, LEGACY_PARSER_VERSION)

    # 未导入日期：按自然月全部日期写 missing，不写 0（改造清单 7.4.6）
    # 2026-12-09 业务确认：预期日期 = 自然月全部日期，不再按已导入数据的最小/最大日期区间推断
    existing = set(dates)
    for month in sorted({d[:7] for d in dates}):
        for ds in _month_dates(month):
            if ds in existing:
                continue
            cur = c.execute('INSERT OR IGNORE INTO schedule_coverage '
                            '(date, expected, status, source_type, note) VALUES (?,?,?,?,?)',
                            (ds, 1, 'missing', 'calendar', '自然月全部日期预期，未导入课表'))
            if cur.rowcount:
                stats['schedule']['missing'] += 1
    return stats


def _month_dates(month):
    """自然月全部日期，month 形如 2026-12。"""
    import calendar
    year, mon = int(month[:4]), int(month[5:7])
    return ['%04d-%02d-%02d' % (year, mon, d)
            for d in range(1, calendar.monthrange(year, mon)[1] + 1)]


def _add_parse_issue(c, date, sha, issue_type, severity, detail):
    iid = _hash_id('SPI-', date, issue_type, detail)
    c.execute('INSERT OR IGNORE INTO schedule_parse_issues '
              '(id, date, source_sha256, page_no, issue_type, severity, detail, status, created_at) '
              'VALUES (?,?,?,?,?,?,?,?,?)',
              (iid, date, str(sha or ''), None, issue_type, severity, detail, 'open', now_iso()))


def _migrate_materials(c, mappings, batch_id, actor, stats, keywords=None):
    rows = c.execute('SELECT * FROM part_usage_mart ORDER BY date, id').fetchall()
    stats['materials'] = {'total': len(rows), 'usage': 0, 'assetCandidates': 0,
                          'skipped': 0, 'pending': 0}
    kw = keywords or {}
    key_assets = kw.get('key_asset') or []
    install_items = kw.get('install_item') or []
    for idx, p in enumerate(rows, 1):
        pid = str(p['id'] or '')
        name = str(p['part_name'] or '').strip()
        unit = str(p['unit'] or '').strip()
        qty = p['qty']
        date = str(p['date'] or '')[:10]
        raw = {'id': pid, 'ticket_no': p['ticket_no'], 'part_name': name, 'qty': qty,
               'unit': unit, 'date': date}
        if not name or not date:
            _import_row(c, batch_id, idx, raw, 'failed', '缺少名称或日期', 'material_usages', None)
            stats['materials']['skipped'] += 1
            continue
        site_type, _rc, _mid, _matched = resolve_site(mappings, p['room'], p['building'])
        work_record_id = None
        row = c.execute('SELECT id FROM work_records WHERE legacy_ticket_no=?',
                        (str(p['ticket_no'] or ''),)).fetchone()
        if row:
            work_record_id = row['id']

        hit = next(((k, cat) for k, cat in key_assets if k in name), None)
        if hit:
            aid = _hash_id('AR-', 'legacy', pid)
            overlap = [k for k, _cat in install_items if k in name]
            evidence = {'source': 'part_usage_mart', 'id': pid, 'keyword': hit[0]}
            reason = '由配件明细迁移的候选，需人工确认是否为关键设备更换'
            if overlap:
                evidence['overlapInstallItem'] = overlap
                reason = ('由配件明细迁移的候选，同时命中安装项目关键字（%s），'
                          '需人工确认属关键设备更换还是安装项目' % '、'.join(overlap))
            c.execute('INSERT OR IGNORE INTO asset_replacements '
                      '(id, replacement_date, asset_name, asset_category, quantity, unit, site_type, '
                      'building, room, replacement_type, work_record_id, reason, status, source_type, '
                      'source_batch_id, evidence_json, created_by, created_at, updated_at) '
                      'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (aid, date, name, hit[1] or None, qty, unit, site_type,
                       str(p['building'] or ''), str(p['room'] or ''), None, work_record_id,
                       reason, 'pending', 'legacy',
                       batch_id, json.dumps(evidence, ensure_ascii=False),
                       actor, now_iso(), now_iso()))
            # 关键字字典更新后补齐类别，不覆盖人工已确认的记录
            c.execute('UPDATE asset_replacements SET asset_category=? WHERE id=? '
                      'AND asset_category IS NULL AND status=?', (hit[1] or None, aid, 'pending'))
            _import_row(c, batch_id, idx, raw, 'skipped',
                        '疑似关键设备，转入关键设备更换候选' + ('（与安装项目关键字重叠）' if overlap else ''),
                        'asset_replacements', aid)
            stats['materials']['assetCandidates'] += 1
            continue
        if any(k in name for k, _cat in install_items):
            _import_row(c, batch_id, idx, raw, 'skipped',
                        '疑似安装项目设备，需人工录入专项事件', None, None)
            stats['materials']['skipped'] += 1
            continue

        mid = _hash_id('MU-', 'legacy', pid)
        qty_int = int(qty) if isinstance(qty, int) or str(qty).isdigit() else None
        c.execute('INSERT OR IGNORE INTO material_usages '
                  '(id, work_record_id, usage_date, material_name, material_category, site_type, '
                  'building, room, quantity_type, quantity_exact, quantity_min, quantity_max, unit, '
                  'report_quantity_min, report_quantity_max, report_unit, conversion_factor, formula, '
                  'basis, evidence_json, source_batch_id, source_row_no, status, created_by, '
                  'created_at, updated_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (mid, work_record_id, date, name, None, site_type, str(p['building'] or ''),
                   str(p['room'] or ''), 'exact', qty_int, qty_int, qty_int, unit,
                   None, None, unit or None, None, None,
                   '历史配件明细迁移，无原始证据，需人工确认',
                   json.dumps({'source': 'part_usage_mart', 'id': pid,
                               'custom': int(p['custom'] or 0)}, ensure_ascii=False),
                   batch_id, idx, 'pending', actor, now_iso(), now_iso()))
        _import_row(c, batch_id, idx, raw, 'accepted', '待人工确认', 'material_usages', mid)
        stats['materials']['usage'] += 1
        stats['materials']['pending'] += 1
    return stats


def relink_mart(conn):
    """把规范化表的判定结果投影回 mart 表的新增字段（只写新增字段，不动旧字段）。

    旧库快照可能整体缺少某个 mart 表（尚未同步过），缺表时跳过该投影，不中断迁移。
    """
    c = conn.cursor()
    if _table_exists(c, 'tickets_mart'):
        c.execute("""UPDATE tickets_mart SET
        work_record_id = (SELECT w.id FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        work_type = (SELECT w.work_type FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        work_date = (SELECT w.work_date FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        site_type = (SELECT w.site_type FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        fault_group = (SELECT w.fault_group FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        record_status = (SELECT w.record_status FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        actual_work = (SELECT w.actual_work FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        source_batch_id = (SELECT w.source_batch_id FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        impact_level = (SELECT w.impact_level FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        teaching_interrupted = (SELECT w.teaching_interrupted FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        downtime_minutes = (SELECT w.downtime_minutes FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        affected_classes = (SELECT w.affected_classes FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        affected_rooms = (SELECT w.affected_rooms FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        major_incident = (SELECT w.major_incident FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id),
        impact_evidence_json = (SELECT w.impact_evidence_json FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id)
        WHERE EXISTS (SELECT 1 FROM work_records w WHERE w.legacy_ticket_no = tickets_mart.id)""")
    if _table_exists(c, 'patrols_mart'):
        c.execute("""UPDATE patrols_mart SET
        work_record_id = (SELECT w.id FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        actual_work = (SELECT w.actual_work FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        site_type = (SELECT w.site_type FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        source_batch_id = (SELECT w.source_batch_id FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        exclusion_reason = (SELECT w.exclusion_reason FROM work_records w WHERE w.patrol_task_id = patrols_mart.id)
        WHERE EXISTS (SELECT 1 FROM work_records w WHERE w.patrol_task_id = patrols_mart.id)""")
    # 耗材投影：id 由配件明细主键派生，SQL 无法复算哈希，这里逐行回填
    if _table_exists(c, 'part_usage_mart'):
        for r in c.execute('SELECT id FROM part_usage_mart').fetchall():
            pid = str(r['id'] or '')
            mu_id = _hash_id('MU-', 'legacy', pid)
            mu = c.execute('SELECT material_category, quantity_type, quantity_min, quantity_max, '
                           'report_unit, conversion_factor, evidence_json, status FROM material_usages '
                           'WHERE id=?', (mu_id,)).fetchone()
            if not mu:
                c.execute('UPDATE part_usage_mart SET material_usage_id=NULL, status=? WHERE id=?',
                          ('pending', pid))
                continue
            c.execute('UPDATE part_usage_mart SET material_usage_id=?, material_category=?, '
                      'quantity_type=?, quantity_min=?, quantity_max=?, report_unit=?, '
                      'conversion_factor=?, evidence_json=?, status=? WHERE id=?',
                      (mu_id, mu['material_category'], mu['quantity_type'], mu['quantity_min'],
                       mu['quantity_max'], mu['report_unit'], mu['conversion_factor'],
                       mu['evidence_json'], mu['status'], pid))
    return True


def migrate(conn, state_obj=None, actor='system'):
    """执行全部迁移步骤；幂等，可重复执行。返回统计结果。"""
    c = conn.cursor()
    ensure_schema(conn)
    seed_dictionaries(conn, state_obj)
    mappings = load_site_mappings(conn)
    fault_map = load_fault_group_map(conn)
    keywords = load_keywords(conn)
    task_index = _load_task_index(conn.cursor())
    stats = {'caliberVersion': CALIBER_VERSION, 'schemaVersion': SCHEMA_VERSION,
             'migratedAt': now_iso(), 'actor': actor}

    legacy_sources = (('LEGACY-PATROLS-V1', 'patrols_mart', 'id', '历史巡视任务迁移'),
                      ('LEGACY-TICKETS-V1', 'tickets_mart', 'id', '历史工单迁移'),
                      ('LEGACY-SCHEDULE-V1', 'schedule_days', 'date', '历史排课迁移'),
                      ('LEGACY-PARTS-V1', 'part_usage_mart', 'id', '历史配件迁移'))
    has_table = {}
    for batch_id, table, key, label in legacy_sources:
        has_table[table] = _table_exists(c, table)
        if not has_table[table]:
            # 旧库快照可能从未同步过该 mart：跳过对应迁移步骤并在统计中说明
            stats['skippedMissingMart'] = (stats.get('skippedMissingMart') or []) + [table]
            continue
        _batch_start(c, batch_id, 'table', table,
                     [r[0] for r in c.execute('SELECT %s FROM %s' % (key, table))], actor, label)

    task_records = {}
    if has_table['patrols_mart']:
        if _batch_missing(c, 'LEGACY-PATROLS-V1'):
            task_records = _migrate_patrol_tasks(c, mappings, 'LEGACY-PATROLS-V1', actor, stats)
        else:
            task_records = _load_task_records(c)
            stats['patrolTasks'] = {'total': len(task_records), 'reused': True}
    if has_table['tickets_mart']:
        _migrate_tickets(c, mappings, fault_map, task_records, 'LEGACY-TICKETS-V1', actor, stats,
                         _ticket_uid_map(state_obj), task_index)
    if has_table['schedule_days']:
        _migrate_schedule(c, mappings, 'LEGACY-SCHEDULE-V1', actor, stats)
    if has_table['part_usage_mart']:
        _migrate_materials(c, mappings, 'LEGACY-PARTS-V1', actor, stats, keywords)

    ranges = {
        'LEGACY-PATROLS-V1': ('patrols_mart', 'SELECT MIN(date), MAX(date) FROM patrols_mart'),
        'LEGACY-TICKETS-V1': ('tickets_mart',
                              'SELECT MIN(substr(created_at,1,10)), MAX(substr(created_at,1,10)) '
                              'FROM tickets_mart'),
        'LEGACY-SCHEDULE-V1': ('schedule_days', 'SELECT MIN(date), MAX(date) FROM schedule_days'),
        'LEGACY-PARTS-V1': ('part_usage_mart', 'SELECT MIN(date), MAX(date) FROM part_usage_mart'),
    }
    counts = _batch_counts(c)
    for batch_id, cts in counts.items():
        min_date = max_date = None
        entry = ranges.get(batch_id)
        if entry and has_table.get(entry[0], True):
            row = c.execute(entry[1]).fetchone()
            min_date, max_date = (row[0], row[1]) if row else (None, None)
        _batch_finish(c, batch_id, cts, min_date, max_date)
    relink_mart(conn)
    stats['batches'] = counts
    c.execute('INSERT OR REPLACE INTO state_meta (key, value, updated_at) VALUES (?,?,?)',
              (MIGRATION_KEY, json.dumps(stats, ensure_ascii=False), now_iso()))
    return stats


def _batch_missing(c, batch_id):
    row = c.execute('SELECT COUNT(*) FROM import_rows WHERE batch_id=?', (batch_id,)).fetchone()
    return not row or not row[0]


def _load_task_records(c):
    out = {}
    for r in c.execute('SELECT id, patrol_task_id, record_status, actual_work, source_id '
                       'FROM work_records WHERE source_type=?', ('patrol',)).fetchall():
        out[str(r['patrol_task_id'] or r['source_id'] or '')] = {
            'work_record_id': r['id'], 'record_status': r['record_status'],
            'actual_work': r['actual_work'], 'log_no': ''}
    for r in c.execute('SELECT id, log_no FROM patrols_mart WHERE log_no IS NOT NULL').fetchall():
        key = str(r['id'] or '')
        if key in out:
            out[key]['log_no'] = str(r['log_no'] or '')
    return out


def _load_task_index(c):
    """全部巡视任务（含未完成），用于识别「有日志但任务未完成」的冲突。

    旧库快照可能缺 auto / log_no 列，缺列时按默认值读取，不中断迁移。
    """
    cols = set(_table_cols(c, 'patrols_mart'))
    if not cols:
        return {}
    select = ['id', 'status',
              'auto' if 'auto' in cols else '0 AS auto',
              'log_no' if 'log_no' in cols else "'' AS log_no"]
    out = {}
    for r in c.execute('SELECT %s FROM patrols_mart' % ', '.join(select)).fetchall():
        out[str(r['id'] or '')] = {'status': str(r['status'] or ''),
                                   'auto': int(r['auto'] or 0),
                                   'log_no': str(r['log_no'] or '')}
    return out


def _batch_counts(c):
    out = {}
    for r in c.execute('SELECT batch_id, status, COUNT(*) FROM import_rows GROUP BY batch_id, status'):
        d = out.setdefault(r[0], {'total': 0, 'accepted': 0, 'skipped': 0, 'failed': 0})
        d['total'] += r[2]
        if r[1] in d:
            d[r[1]] += r[2]
    return out


# ---------- 只读查询 ----------

def _norm_month(month):
    m = str(month or '').strip()
    if re.match(r'^\d{4}-\d{2}$', m):
        return m
    return time.strftime('%Y-%m')


def readiness(conn, month=None):
    """月报数据完整性概览；缺失一律用状态表达，不返回 0 冒充已统计。"""
    month = _norm_month(month)
    c = conn.cursor()
    out = {'month': month, 'caliberVersion': CALIBER_VERSION, 'schemaVersion': SCHEMA_VERSION}

    row = c.execute('SELECT value, updated_at FROM state_meta WHERE key=?',
                    (MIGRATION_KEY,)).fetchone()
    out['migration'] = {'at': row['updated_at'], 'stats': json.loads(row['value'])} if row else None

    out['workRecords'] = {
        'total': c.execute('SELECT COUNT(*) FROM work_records').fetchone()[0],
        'byStatus': dict((r[0], r[1]) for r in c.execute(
            'SELECT record_status, COUNT(*) FROM work_records GROUP BY record_status')),
        'byWorkType': dict((r[0] or '未分类', r[1]) for r in c.execute(
            'SELECT work_type, COUNT(*) FROM work_records GROUP BY work_type')),
        'bySiteType': dict((r[0], r[1]) for r in c.execute(
            'SELECT site_type, COUNT(*) FROM work_records GROUP BY site_type')),
        'impactFieldsNull': c.execute(
            'SELECT COUNT(*) FROM work_records WHERE teaching_interrupted IS NULL').fetchone()[0],
    }
    month_rows = c.execute(
        'SELECT record_status, COUNT(*) FROM work_records WHERE substr(work_date,1,7)=? '
        'GROUP BY record_status', (month,)).fetchall()
    out['monthRecords'] = {'month': month,
                           'byStatus': dict((r[0], r[1]) for r in month_rows)}

    cov = dict((r[0], r[1]) for r in c.execute(
        'SELECT status, COUNT(*) FROM schedule_coverage '
        'WHERE substr(date,1,7)=? GROUP BY status', (month,)))
    covered = set(r[0] for r in c.execute(
        'SELECT date FROM schedule_coverage WHERE substr(date,1,7)=? '
        "AND status IN ('imported','confirmed_empty','not_applicable')", (month,)))
    all_days = _month_dates(month)
    missing_dates = [d for d in all_days if d not in covered]
    out['schedule'] = {
        'coverage': cov,
        'expectedDays': len(all_days),
        'importedDays': cov.get('imported', 0),
        'confirmedEmptyDays': cov.get('confirmed_empty', 0),
        'notApplicableDays': cov.get('not_applicable', 0),
        'missingDays': len(missing_dates),
        'missingDates': missing_dates,
        'occupancy': c.execute('SELECT COUNT(*) FROM schedule_slot_occupancy '
                               'WHERE substr(date,1,7)=?', (month,)).fetchone()[0],
        'conflicts': c.execute('SELECT COUNT(*) FROM schedule_slot_occupancy '
                               'WHERE substr(date,1,7)=? AND conflict_flag=1',
                               (month,)).fetchone()[0],
        'openIssues': c.execute('SELECT COUNT(*) FROM schedule_parse_issues '
                                'WHERE status=?', ('open',)).fetchone()[0],
    }
    out['materials'] = dict((r[0], r[1]) for r in c.execute(
        'SELECT status, COUNT(*) FROM material_usages GROUP BY status'))
    out['assetReplacements'] = dict((r[0], r[1]) for r in c.execute(
        'SELECT status, COUNT(*) FROM asset_replacements GROUP BY status'))
    out['specialEvents'] = dict((r[0], r[1]) for r in c.execute(
        'SELECT status, COUNT(*) FROM special_events GROUP BY status'))
    out['workCalendar'] = {'configured': c.execute('SELECT COUNT(*) FROM work_calendar').fetchone()[0]}
    out['openParseIssues'] = [dict(r) for r in c.execute(
        'SELECT date, issue_type, severity, detail FROM schedule_parse_issues '
        'WHERE status=? ORDER BY date DESC LIMIT 20', ('open',))]
    return out


def sources(conn, month=None):
    """导入血缘概览。"""
    month = _norm_month(month)
    c = conn.cursor()
    batches = [dict(r) for r in c.execute(
        'SELECT id, source_type, file_name, sha256, imported_at, imported_by, parser_version, '
        'status, row_count, accepted_count, skipped_count, failed_count, note '
        'FROM import_batches ORDER BY imported_at DESC')]
    rows = [dict(r) for r in c.execute(
        'SELECT batch_id, status, COUNT(*) AS count FROM import_rows GROUP BY batch_id, status')]
    return {'month': month, 'caliberVersion': CALIBER_VERSION, 'batches': batches, 'rows': rows}


def runs(conn, month=None):
    c = conn.cursor()
    return [dict(r) for r in c.execute(
        'SELECT id, month, run_no, caliber_version, template_version, status, generated_at, '
        'generated_by, approved_at, approved_by FROM report_runs '
        'WHERE month=? ORDER BY run_no DESC', (_norm_month(month),))]


# ---------- 人工补充与审核 ----------

SITE_TYPES = ('media', 'lab', 'unallocated')
EVENT_TYPES = ('exam_support', 'installation_support', 'special_project', 'environment_work',
               'network_project', 'third_party_test', 'tool_project')
REVIEW_TARGETS = ('work_records', 'material_usages', 'asset_replacements', 'special_events',
                  'special_event_sessions', 'special_event_items')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _manual_id(prefix):
    return prefix + uuid.uuid4().hex[:20].upper()


def _require(value, field, label):
    text = str(value or '').strip()
    if not text:
        raise ValueError('缺少 %s（%s）' % (field, label))
    return text


def _require_date(value, field):
    text = str(value or '').strip()[:10]
    if not DATE_RE.match(text):
        raise ValueError('%s 需为 YYYY-MM-DD' % field)
    return text


def _to_int(value, field):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError('%s 需为整数' % field)


def _manual_site(conn, data):
    """显式区域优先；否则按站点映射解析；都取不到时为 unallocated。"""
    explicit = str(data.get('site_type') or '').strip()
    if explicit:
        if explicit not in SITE_TYPES:
            raise ValueError('site_type 只能是 media / lab / unallocated')
        return explicit
    seed_dictionaries(conn, _load_state_obj(conn))
    site_type, _rc, _mid, _matched = resolve_site(
        load_site_mappings(conn), data.get('room'), data.get('building'))
    return site_type


def _manual_evidence(data, basis):
    evidence = data.get('evidence')
    if evidence is None:
        evidence = []
    if not isinstance(evidence, list):
        raise ValueError('evidence 需为数组')
    return json.dumps({'manual': True, 'basis': basis, 'items': evidence}, ensure_ascii=False)


def create_material_usage(conn, data, actor):
    """人工新增耗材记录；估算记录必须给最小/最大值、公式和依据。"""
    c = conn.cursor()
    name = _require(data.get('material_name'), 'material_name', '耗材名称')
    date = _require_date(data.get('usage_date'), 'usage_date')
    unit = _require(data.get('unit'), 'unit', '单位')
    basis = _require(data.get('basis'), 'basis', '依据')
    qtype = str(data.get('quantity_type') or 'exact').strip()
    formula = str(data.get('formula') or '').strip() or None
    if qtype == 'exact':
        q_exact = _to_int(data.get('quantity_exact'), 'quantity_exact')
        q_min = q_max = q_exact
    elif qtype == 'estimated':
        q_exact = None
        q_min = _to_int(data.get('quantity_min'), 'quantity_min')
        q_max = _to_int(data.get('quantity_max'), 'quantity_max')
        if q_min > q_max:
            raise ValueError('quantity_min 不能大于 quantity_max')
        if not formula:
            raise ValueError('估算记录必须提供 formula')
    else:
        raise ValueError('quantity_type 只能是 exact 或 estimated')

    report_unit = str(data.get('report_unit') or '').strip() or None
    factor = data.get('conversion_factor')
    r_min = r_max = None
    if report_unit and factor not in (None, ''):
        factor = float(factor)
        r_min, r_max = q_min * factor, q_max * factor

    mid = _manual_id('MU-')
    c.execute('INSERT INTO material_usages '
              '(id, work_record_id, usage_date, material_name, material_category, site_type, '
              'building, room, quantity_type, quantity_exact, quantity_min, quantity_max, unit, '
              'report_quantity_min, report_quantity_max, report_unit, conversion_factor, formula, '
              'basis, evidence_json, source_batch_id, source_row_no, status, created_by, '
              'approved_by, created_at, updated_at) '
              'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
              (mid, data.get('work_record_id') or None, date, name,
               str(data.get('material_category') or '').strip() or None,
               _manual_site(conn, data), str(data.get('building') or '').strip(),
               str(data.get('room') or '').strip(), qtype, q_exact, q_min, q_max, unit,
               r_min, r_max, report_unit, factor, formula, basis,
               _manual_evidence(data, basis), None, None, 'pending', actor, None,
               now_iso(), now_iso()))
    return dict(c.execute('SELECT * FROM material_usages WHERE id=?', (mid,)).fetchone())


def create_asset_replacement(conn, data, actor):
    """人工新增关键设备更换记录。"""
    c = conn.cursor()
    name = _require(data.get('asset_name'), 'asset_name', '设备名称')
    category = _require(data.get('asset_category'), 'asset_category', '设备类别')
    date = _require_date(data.get('replacement_date'), 'replacement_date')
    qty = _to_int(data.get('quantity'), 'quantity')
    if qty <= 0:
        raise ValueError('quantity 必须大于 0')
    unit = _require(data.get('unit'), 'unit', '单位')
    basis = _require(data.get('basis'), 'basis', '依据')
    aid = _manual_id('AR-')
    c.execute('INSERT INTO asset_replacements '
              '(id, replacement_date, asset_name, asset_category, quantity, unit, site_type, '
              'building, room, replacement_type, work_record_id, special_event_id, old_asset_sn, '
              'new_asset_sn, reason, status, source_type, source_batch_id, evidence_json, '
              'created_by, approved_by, created_at, updated_at) '
              'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
              (aid, date, name, category, qty, unit, _manual_site(conn, data),
               str(data.get('building') or '').strip(), str(data.get('room') or '').strip(),
               str(data.get('replacement_type') or '').strip() or None,
               data.get('work_record_id') or None, data.get('special_event_id') or None,
               str(data.get('old_asset_sn') or '').strip() or None,
               str(data.get('new_asset_sn') or '').strip() or None, basis, 'pending', 'manual',
               None, _manual_evidence(data, basis), actor, None, now_iso(), now_iso()))
    return dict(c.execute('SELECT * FROM asset_replacements WHERE id=?', (aid,)).fetchone())


def create_special_event(conn, data, actor):
    """人工新增专项事件及其场次和明细；场次与数量分开记录，不相加。"""
    c = conn.cursor()
    etype = _require(data.get('event_type'), 'event_type', '事件类型')
    if etype not in EVENT_TYPES:
        raise ValueError('event_type 只能是 %s' % ' / '.join(EVENT_TYPES))
    title = _require(data.get('title'), 'title', '事件名称')
    start = _require_date(data.get('start_date'), 'start_date')
    end = _require_date(data.get('end_date') or start, 'end_date')
    if end < start:
        raise ValueError('end_date 不能早于 start_date')
    basis = _require(data.get('basis'), 'basis', '依据')

    eid = _manual_id('SE-')
    c.execute('INSERT INTO special_events '
              '(id, event_type, title, start_date, end_date, site_type, building, room, status, '
              'description, source_type, source_batch_id, evidence_json, created_by, approved_by, '
              'created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
              (eid, etype, title, start, end, _manual_site(conn, data),
               str(data.get('building') or '').strip(), str(data.get('room') or '').strip(),
               'planned', str(data.get('description') or '').strip() or None, 'manual', None,
               _manual_evidence(data, basis), actor, None, now_iso(), now_iso()))

    for s in (data.get('sessions') or []):
        if not isinstance(s, dict):
            raise ValueError('sessions 需为对象数组')
        sid = _manual_id('SES-')
        c.execute('INSERT INTO special_event_sessions '
                  '(id, event_id, session_date, session_label, site_type, building, room, status, '
                  'evidence_json) VALUES (?,?,?,?,?,?,?,?,?)',
                  (sid, eid, _require_date(s.get('session_date'), 'session_date'),
                   str(s.get('session_label') or '').strip() or None,
                   str(s.get('site_type') or '').strip() or None,
                   str(s.get('building') or '').strip(), str(s.get('room') or '').strip(),
                   'planned', _manual_evidence(s, basis)))
    for it in (data.get('items') or []):
        if not isinstance(it, dict):
            raise ValueError('items 需为对象数组')
        iid = _manual_id('SEI-')
        qty = it.get('quantity')
        c.execute('INSERT INTO special_event_items '
                  '(id, event_id, item_type, item_name, location, quantity, unit, report_quantity, '
                  'report_unit, status, evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                  (iid, eid, str(it.get('item_type') or '').strip() or None,
                   _require(it.get('item_name'), 'item_name', '明细名称'),
                   str(it.get('location') or '').strip() or None,
                   float(qty) if qty not in (None, '') else None,
                   str(it.get('unit') or '').strip() or None,
                   None, str(it.get('report_unit') or '').strip() or None, 'planned',
                   _manual_evidence(it, basis)))
    return _event_with_details(c, eid)


def _event_with_details(c, event_id):
    row = c.execute('SELECT * FROM special_events WHERE id=?', (event_id,)).fetchone()
    if not row:
        raise ValueError('专项事件不存在：%s' % event_id)
    event = dict(row)
    event['sessions'] = [dict(r) for r in c.execute(
        'SELECT * FROM special_event_sessions WHERE event_id=? ORDER BY session_date, id',
        (event_id,))]
    event['items'] = [dict(r) for r in c.execute(
        'SELECT * FROM special_event_items WHERE event_id=? ORDER BY id', (event_id,))]
    return event


def upsert_work_calendar(conn, data, actor):
    """人工配置预期工作日历；标记为非预期日期必须写原因。"""
    c = conn.cursor()
    date = _require_date(data.get('date'), 'date')
    site_type = str(data.get('site_type') or '').strip()
    if site_type not in SITE_TYPES:
        raise ValueError('site_type 只能是 media / lab / unallocated')
    expected = 0 if str(data.get('expected', 1)).strip() in ('0', 'false', 'False') else 1
    reason = str(data.get('reason') or '').strip()
    if not expected and not reason:
        raise ValueError('标记为非预期日期必须填写 reason')
    c.execute('INSERT OR REPLACE INTO work_calendar '
              '(date, site_type, expected, reason, source, confirmed_by, confirmed_at, note) '
              'VALUES (?,?,?,?,?,?,?,?)',
              (date, site_type, expected, reason or None, 'manual', actor, now_iso(),
               str(data.get('note') or '').strip() or None))
    return dict(c.execute('SELECT * FROM work_calendar WHERE date=? AND site_type=?',
                         (date, site_type)).fetchone())


def review_record(conn, target, row_id, action, note, actor):
    """人工审核：只能把待处理记录改为确认或排除，不删除记录。"""
    if target not in REVIEW_TARGETS:
        raise ValueError('不支持的审核对象：%s' % target)
    if action not in ('confirm', 'reject'):
        raise ValueError('action 只能是 confirm 或 reject')
    note = str(note or '').strip()
    if action == 'reject' and not note:
        raise ValueError('排除记录必须填写原因')
    c = conn.cursor()
    row = c.execute('SELECT * FROM %s WHERE id=?' % target, (row_id,)).fetchone()
    if not row:
        raise ValueError('记录不存在：%s' % row_id)
    now = now_iso()

    if target == 'work_records':
        if row['record_status'] != 'pending_review':
            raise ValueError('只有待审核记录可以审核')
        if action == 'confirm':
            c.execute('UPDATE work_records SET record_status=?, actual_work=1, exclusion_reason=?, '
                      'reviewed_by=?, reviewed_at=?, review_note=?, updated_at=? WHERE id=?',
                      ('valid', '', actor, now, note or None, now, row_id))
        else:
            c.execute('UPDATE work_records SET record_status=?, actual_work=0, exclusion_reason=?, '
                      'reviewed_by=?, reviewed_at=?, review_note=?, updated_at=? WHERE id=?',
                      ('excluded', note, actor, now, note, now, row_id))
    elif target in ('material_usages', 'asset_replacements', 'special_events'):
        if row['status'] not in ('pending', 'planned'):
            raise ValueError('只有待处理记录可以审核')
        c.execute('UPDATE %s SET status=?, approved_by=?, updated_at=? WHERE id=?' % target,
                  ('confirmed' if action == 'confirm' else 'rejected', actor, now, row_id))
    else:
        if row['status'] not in ('pending', 'planned'):
            raise ValueError('只有待处理记录可以审核')
        try:
            evidence = json.loads(row['evidence_json'] or '{}')
        except ValueError:
            evidence = {}
        if not isinstance(evidence, dict):
            evidence = {'items': evidence}
        evidence['review'] = {'by': actor, 'at': now, 'action': action, 'note': note}
        c.execute('UPDATE %s SET status=?, evidence_json=? WHERE id=?' % target,
                  ('confirmed' if action == 'confirm' else 'rejected',
                   json.dumps(evidence, ensure_ascii=False), row_id))
    return dict(c.execute('SELECT * FROM %s WHERE id=?' % target, (row_id,)).fetchone())


def list_manual(conn, month=None):
    """人工补充记录与待审核队列。"""
    month = _norm_month(month)
    c = conn.cursor()
    out = {'month': month, 'caliberVersion': CALIBER_VERSION}
    out['workRecords'] = [dict(r) for r in c.execute(
        "SELECT id, work_date, site_type, building, room, work_type, fault_detail, "
        "record_status, exclusion_reason FROM work_records "
        "WHERE substr(work_date,1,7)=? AND record_status='pending_review' "
        'ORDER BY work_date, id', (month,))]
    out['materials'] = [dict(r) for r in c.execute(
        'SELECT * FROM material_usages WHERE substr(usage_date,1,7)=? ORDER BY usage_date, id',
        (month,))]
    out['assetReplacements'] = [dict(r) for r in c.execute(
        'SELECT * FROM asset_replacements WHERE substr(replacement_date,1,7)=? '
        'ORDER BY replacement_date, id', (month,))]
    events = [dict(r) for r in c.execute(
        'SELECT * FROM special_events WHERE substr(start_date,1,7)=? OR substr(end_date,1,7)=? '
        'ORDER BY start_date, id', (month, month))]
    out['specialEvents'] = [_event_with_details(c, e['id']) for e in events]
    out['workCalendar'] = [dict(r) for r in c.execute(
        'SELECT * FROM work_calendar WHERE substr(date,1,7)=? ORDER BY date, site_type', (month,))]
    return out


def create_blueprint(get_db, require_auth, require_perm, audit_write=None, require_admin=None):
    """注册 /api/report/monthly 只读接口。依赖由 server.py 注入，避免循环导入。"""
    from flask import Blueprint, jsonify, request

    bp = Blueprint('monthly_report', __name__, url_prefix='/api/report/monthly')

    @bp.route('', methods=['GET'])
    @bp.route('/', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def monthly_overview(user):
        month = _norm_month(request.args.get('month'))
        conn = get_db()
        try:
            return jsonify({'month': month,
                            'caliberVersion': CALIBER_VERSION,
                            'templateVersion': TEMPLATE_VERSION,
                            'schemaVersion': SCHEMA_VERSION,
                            'readiness': readiness(conn, month),
                            'runs': runs(conn, month)})
        finally:
            conn.close()

    @bp.route('/runs', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def monthly_runs(user):
        conn = get_db()
        try:
            return jsonify({'runs': runs(conn, request.args.get('month'))})
        finally:
            conn.close()

    @bp.route('/runs/<run_id>', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def monthly_run_detail(user, run_id):
        conn = get_db()
        try:
            row = conn.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone()
            if not row:
                return jsonify({'error': '运行版本不存在'}), 404
            return jsonify({'run': dict(row)})
        finally:
            conn.close()

    @bp.route('/sources', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def monthly_sources(user):
        conn = get_db()
        try:
            return jsonify(sources(conn, request.args.get('month')))
        finally:
            conn.close()

    @bp.route('/manual', methods=['GET'])
    @require_auth
    @require_perm('reports')
    def monthly_manual_list(user):
        conn = get_db()
        try:
            return jsonify(list_manual(conn, request.args.get('month')))
        finally:
            conn.close()

    def _write(fn, action_label, actor):
        data = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            try:
                row = fn(conn, data, actor)
                conn.commit()
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '写入失败：%s' % e}), 500
        finally:
            conn.close()
        if audit_write:
            audit_write(actor, '月报', action_label, str(row.get('id') or row.get('date') or ''),
                        json.dumps(data, ensure_ascii=False)[:1000])
        return jsonify({'ok': True, 'record': row})

    @bp.route('/manual/materials', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_edit')
    def monthly_create_material(user):
        return _write(create_material_usage, '新增耗材记录', user)

    @bp.route('/manual/assets', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_edit')
    def monthly_create_asset(user):
        return _write(create_asset_replacement, '新增关键设备更换', user)

    @bp.route('/manual/events', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_edit')
    def monthly_create_event(user):
        return _write(create_special_event, '新增专项事件', user)

    @bp.route('/manual/calendar', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_edit')
    def monthly_upsert_calendar(user):
        return _write(upsert_work_calendar, '配置预期工作日历', user)

    @bp.route('/review', methods=['POST'])
    @require_auth
    @require_perm('monthly_report_approve')
    def monthly_review(user):
        data = request.get_json(silent=True) or {}
        target = str(data.get('target') or '')
        row_id = str(data.get('id') or '')
        conn = get_db()
        try:
            try:
                row = review_record(conn, target, row_id, str(data.get('action') or ''),
                                    data.get('note'), user)
                conn.commit()
            except ValueError as e:
                conn.rollback()
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                conn.rollback()
                return jsonify({'error': '审核失败：%s' % e}), 500
        finally:
            conn.close()
        if audit_write:
            audit_write(user, '月报', '人工审核', '%s:%s' % (target, row_id),
                        '%s；%s' % (data.get('action'), str(data.get('note') or '')))
        return jsonify({'ok': True, 'record': row})

    if require_admin:
        @bp.route('/migrate', methods=['POST'])
        @require_admin
        def monthly_migrate(admin):
            """界面触发历史数据迁移：幂等，不删除、不改写原始数据。"""
            if not _MIGRATE_LOCK.acquire(blocking=False):
                return jsonify({'error': '迁移正在执行，请等本次完成后重试'}), 409
            conn = get_db()
            try:
                try:
                    row = conn.execute('SELECT json FROM state WHERE id = 1').fetchone()
                    state_obj = json.loads(row['json']) if row and row['json'] else {}
                    stats = migrate(conn, state_obj, actor=admin)
                    conn.commit()
                except Exception as e:
                    conn.rollback()
                    return jsonify({'error': '迁移失败：%s' % e}), 500
            finally:
                conn.close()
                _MIGRATE_LOCK.release()
            if audit_write:
                audit_write(admin, '月报', '执行数据迁移', CALIBER_VERSION,
                            json.dumps(stats, ensure_ascii=False)[:1000])
            return jsonify({'ok': True, 'stats': stats})

    return bp
