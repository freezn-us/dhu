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
import time

CALIBER_VERSION = 'monthly-v1'
TEMPLATE_VERSION = 'monthly-template-v1'
SCHEMA_VERSION = 1
MIGRATION_KEY = 'monthly_backfill_v1'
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

# 关键设备名称关键字：进入 asset_replacements 候选，不计入耗材
KEY_ASSET_KEYWORDS = ('功放', '小蜜蜂', '交换机', '配线架')
# 安装项目设备关键字：既不是耗材也不是关键设备更换，需人工录入专项事件
INSTALL_ITEM_KEYWORDS = ('屏蔽仪', '监控摄像机', 'IP广播', '广播')

PATROL_STAGE_NAMES = ('日常巡检', '巡检', '课前巡检')
SYS_UPDATE_STAGE_NAMES = ('系统软件更新', '系统/软件更新')

# 排课版式行（不是教室），来自 schedule_parser.SPECIAL_KEEP 的显式判定
LAYOUT_PATTERNS = (
    (r'^待定$', '待定占位行'),
    (r'^松江体育馆电化$', '体育馆分组标题'),
    (r'^松1254\(不使用\)$', '标注不使用'),
)
# 名称像教室但需要人工确认归属的行
UNCONFIRMED_ROOM_PATTERNS = (
    (r'^机房$', '仅有「机房」二字，需确认是分组标题还是教室'),
    (r'^1号学院楼同传室$', '同传室未纳入现有统计范围，需确认归属'),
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
    for pattern, note in LAYOUT_PATTERNS:
        _insert_site_mapping(c, 'room', 'regex', pattern, 'unallocated', 'layout', '', 5,
                             'system-seed', note)
    for pattern, note in UNCONFIRMED_ROOM_PATTERNS:
        _insert_site_mapping(c, 'room', 'regex', pattern, 'lab' if '机房' in note else 'unallocated',
                             'unknown', '', 6, 'system-seed', note)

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
                         priority, source, note):
    mid = _hash_id('SM-', target, mtype, pattern)
    c.execute('INSERT OR IGNORE INTO site_mappings '
              '(id, match_target, match_type, match_pattern, site_type, room_class, building, '
              'priority, enabled, source, confirmed_by, confirmed_at, note) '
              'VALUES (?,?,?,?,?,?,?,?,1,?,?,?,?)',
              (mid, target, mtype, pattern, site_type, room_class, building, priority,
               source, 'system-seed' if source != 'manual' else None,
               now_iso() if source != 'manual' else None, note))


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


# ---------- 迁移 ----------

def _batch_start(c, batch_id, source_type, file_name, ids, actor, note):
    sha = _sha256_text('\n'.join(sorted(str(i) for i in ids)))
    c.execute('INSERT OR REPLACE INTO import_batches '
              '(id, source_type, file_name, sha256, imported_at, imported_by, parser_version, '
              'status, row_count, accepted_count, skipped_count, failed_count, note) '
              'VALUES (?,?,?,?,?,?,?,?,0,0,0,0,?)',
              (batch_id, source_type, file_name, sha, now_iso(), actor,
               LEGACY_PARSER_VERSION, 'partial', note))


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


def _migrate_tickets(c, mappings, fault_map, task_records, batch_id, actor, stats, uid_map=None):
    rows = c.execute('SELECT * FROM tickets_mart ORDER BY created_at, id').fetchall()
    stats['tickets'] = {'total': len(rows), 'accepted': 0, 'pending': 0, 'duplicate': 0,
                        'excluded': 0, 'cancelled': 0, 'failed': 0, 'unmappedSite': 0,
                        'unclassifiedFault': 0}
    log_to_task = {v['log_no']: k for k, v in task_records.items() if v.get('log_no')}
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
            else:
                record_status, actual = 'pending_review', 1
                reason = '缺少巡视任务关联或导入批次，需人工确认'
                stats['tickets']['pending'] += 1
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
                               'dateAssumed': False}, ensure_ascii=False),
                   now_iso(), now_iso()))
        row_status = 'accepted' if record_status == 'valid' else (
            'failed' if record_status == 'cancelled' else 'skipped')
        _import_row(c, batch_id, idx, raw, row_status, reason or None, 'work_records', wr_id)
    return stats


def _migrate_schedule(c, mappings, batch_id, actor, stats):
    days = c.execute('SELECT * FROM schedule_days ORDER BY date').fetchall()
    stats['schedule'] = {'days': len(days), 'imported': 0, 'missing': 0, 'rooms': 0,
                         'occupancy': 0, 'conflicts': 0, 'issues': 0, 'layout': 0,
                         'unmapped': 0}
    dates = [str(d['date']) for d in days]
    rooms_by_date = {}
    for r in c.execute('SELECT * FROM schedule_rooms').fetchall():
        rooms_by_date.setdefault(str(r['date']), []).append(r)

    for idx, d in enumerate(days, 1):
        date = str(d['date'])
        try:
            slots = json.loads(d['slots_json'] or '[]')
        except Exception:
            slots = []
        c.execute('INSERT OR IGNORE INTO schedule_coverage '
                  '(date, expected, status, source_type, source_ref, source_sha256, confirmed_by, '
                  'confirmed_at, note) VALUES (?,?,?,?,?,?,?,?,?)',
                  (date, 1, 'imported', 'pdf', str(d['source_name'] or ''),
                   str(d['source_sha256'] or ''), str(d['imported_by'] or ''),
                   str(d['imported_at'] or ''), ''))
        c.execute('UPDATE schedule_days SET parser_version=COALESCE(parser_version, ?), '
                  'coverage_status=COALESCE(coverage_status, ?), quality_status=? WHERE date=?',
                  (LEGACY_PARSER_VERSION, 'imported', 'ready', date))
        stats['schedule']['imported'] += 1

        day_issues = 0
        for r in rooms_by_date.get(date, []):
            name = str(r['name'] or '')
            site_type, room_class, mapping_id, matched = resolve_site(mappings, name, r['building'])
            flags = []
            if not matched:
                flags.append('未映射')
                stats['schedule']['unmapped'] += 1
                _add_parse_issue(c, date, d['source_sha256'], '未映射', 'warning',
                                 '教室「%s」未命中站点映射' % name)
                day_issues += 1
            if room_class == 'layout':
                flags.append('版式行')
                stats['schedule']['layout'] += 1
                _add_parse_issue(c, date, d['source_sha256'], '版式行', 'info',
                                 '「%s」判定为版式行，不参与课时' % name)
                day_issues += 1
            elif room_class == 'unknown':
                flags.append('类型待确认')
                _add_parse_issue(c, date, d['source_sha256'], '未确认教室类型', 'warning',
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
                    _add_parse_issue(c, date, d['source_sha256'], '冲突', 'warning',
                                     '「%s」第 %d 节同时存在 %s' % (name, slot_index, '/'.join(kinds)))
                    day_issues += 1
                c.execute('INSERT OR IGNORE INTO schedule_slot_occupancy '
                          '(date, room_name, slot_index, kind, slot_minutes, raw_marks_json, '
                          'source_page, source_sha256, conflict_flag, resolution_status, resolution_note) '
                          'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                          (date, name, slot_index, kinds[0], int(slot.get('minutes') or 45),
                           json.dumps(kinds, ensure_ascii=False), None,
                           str(d['source_sha256'] or ''), conflict,
                           'pending' if conflict else 'resolved', ''))
                stats['schedule']['occupancy'] += 1
        if day_issues:
            c.execute('UPDATE schedule_days SET quality_status=? WHERE date=?', ('warning', date))
        stats['schedule']['issues'] += day_issues
        _import_row(c, batch_id, idx, {'date': date, 'source_name': d['source_name'],
                                       'rooms': len(rooms_by_date.get(date, []))},
                    'accepted', None, 'schedule_coverage', date)

    # 未导入日期：写 missing，不写 0（改造清单 7.4.6）
    if dates:
        import datetime
        start = datetime.date.fromisoformat(min(dates))
        end = datetime.date.fromisoformat(max(dates))
        existing = set(dates)
        cur = start
        while cur <= end:
            ds = cur.isoformat()
            if ds not in existing:
                c.execute('INSERT OR IGNORE INTO schedule_coverage '
                          '(date, expected, status, source_type, note) VALUES (?,?,?,?,?)',
                          (ds, 1, 'missing', 'calendar', '自然日默认预期，未导入课表'))
                stats['schedule']['missing'] += 1
            cur += datetime.timedelta(days=1)
    return stats


def _add_parse_issue(c, date, sha, issue_type, severity, detail):
    iid = _hash_id('SPI-', date, issue_type, detail)
    c.execute('INSERT OR IGNORE INTO schedule_parse_issues '
              '(id, date, source_sha256, page_no, issue_type, severity, detail, status, created_at) '
              'VALUES (?,?,?,?,?,?,?,?,?)',
              (iid, date, str(sha or ''), None, issue_type, severity, detail, 'open', now_iso()))


def _migrate_materials(c, mappings, batch_id, actor, stats):
    rows = c.execute('SELECT * FROM part_usage_mart ORDER BY date, id').fetchall()
    stats['materials'] = {'total': len(rows), 'usage': 0, 'assetCandidates': 0,
                          'skipped': 0, 'pending': 0}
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

        if any(k in name for k in KEY_ASSET_KEYWORDS):
            aid = _hash_id('AR-', 'legacy', pid)
            c.execute('INSERT OR IGNORE INTO asset_replacements '
                      '(id, replacement_date, asset_name, asset_category, quantity, unit, site_type, '
                      'building, room, replacement_type, work_record_id, reason, status, source_type, '
                      'source_batch_id, evidence_json, created_by, created_at, updated_at) '
                      'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (aid, date, name, None, qty, unit, site_type, str(p['building'] or ''),
                       str(p['room'] or ''), None, work_record_id,
                       '由配件明细迁移的候选，需人工确认是否为关键设备更换', 'pending', 'legacy',
                       batch_id, json.dumps({'source': 'part_usage_mart', 'id': pid},
                                            ensure_ascii=False), actor, now_iso(), now_iso()))
            _import_row(c, batch_id, idx, raw, 'skipped', '疑似关键设备，转入关键设备更换候选',
                        'asset_replacements', aid)
            stats['materials']['assetCandidates'] += 1
            continue
        if any(k in name for k in INSTALL_ITEM_KEYWORDS):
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
    """把规范化表的判定结果投影回 mart 表的新增字段（只写新增字段，不动旧字段）。"""
    c = conn.cursor()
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
    c.execute("""UPDATE patrols_mart SET
        work_record_id = (SELECT w.id FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        actual_work = (SELECT w.actual_work FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        site_type = (SELECT w.site_type FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        source_batch_id = (SELECT w.source_batch_id FROM work_records w WHERE w.patrol_task_id = patrols_mart.id),
        exclusion_reason = (SELECT w.exclusion_reason FROM work_records w WHERE w.patrol_task_id = patrols_mart.id)
        WHERE EXISTS (SELECT 1 FROM work_records w WHERE w.patrol_task_id = patrols_mart.id)""")
    # 耗材投影：id 由配件明细主键派生，SQL 无法复算哈希，这里逐行回填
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
    stats = {'caliberVersion': CALIBER_VERSION, 'schemaVersion': SCHEMA_VERSION,
             'migratedAt': now_iso(), 'actor': actor}

    _batch_start(c, 'LEGACY-PATROLS-V1', 'table', 'patrols_mart',
                 [r[0] for r in c.execute('SELECT id FROM patrols_mart')], actor, '历史巡视任务迁移')
    _batch_start(c, 'LEGACY-TICKETS-V1', 'table', 'tickets_mart',
                 [r[0] for r in c.execute('SELECT id FROM tickets_mart')], actor, '历史工单迁移')
    _batch_start(c, 'LEGACY-SCHEDULE-V1', 'table', 'schedule_days',
                 [r[0] for r in c.execute('SELECT date FROM schedule_days')], actor, '历史排课迁移')
    _batch_start(c, 'LEGACY-PARTS-V1', 'table', 'part_usage_mart',
                 [r[0] for r in c.execute('SELECT id FROM part_usage_mart')], actor, '历史配件迁移')

    if _batch_missing(c, 'LEGACY-PATROLS-V1'):
        task_records = _migrate_patrol_tasks(c, mappings, 'LEGACY-PATROLS-V1', actor, stats)
    else:
        task_records = _load_task_records(c)
        stats['patrolTasks'] = {'total': len(task_records), 'reused': True}
    _migrate_tickets(c, mappings, fault_map, task_records, 'LEGACY-TICKETS-V1', actor, stats,
                     _ticket_uid_map(state_obj))
    _migrate_schedule(c, mappings, 'LEGACY-SCHEDULE-V1', actor, stats)
    _migrate_materials(c, mappings, 'LEGACY-PARTS-V1', actor, stats)

    ranges = {
        'LEGACY-PATROLS-V1': ('SELECT MIN(date), MAX(date) FROM patrols_mart'),
        'LEGACY-TICKETS-V1': ('SELECT MIN(substr(created_at,1,10)), MAX(substr(created_at,1,10)) '
                              'FROM tickets_mart'),
        'LEGACY-SCHEDULE-V1': ('SELECT MIN(date), MAX(date) FROM schedule_days'),
        'LEGACY-PARTS-V1': ('SELECT MIN(date), MAX(date) FROM part_usage_mart'),
    }
    counts = _batch_counts(c)
    for batch_id, cts in counts.items():
        min_date = max_date = None
        sql = ranges.get(batch_id)
        if sql:
            row = c.execute(sql).fetchone()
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

    out['schedule'] = {
        'coverage': dict((r[0], r[1]) for r in c.execute(
            'SELECT status, COUNT(*) FROM schedule_coverage '
            'WHERE substr(date,1,7)=? GROUP BY status', (month,))),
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


def create_blueprint(get_db, require_auth, require_perm, audit_write=None):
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

    return bp
