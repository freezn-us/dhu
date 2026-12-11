# -*- coding: utf-8 -*-
"""正式月报导出：Markdown / HTML / 指标 CSV。

导出内容一律来自已生成的快照与文档，不含授权、模型与内部提示信息；
每份导出都写明运行版本、生成时间、口径版本与审核状态（指标规格表 §9）。
"""
import csv
import io
import json

STATUS_LABEL = {'draft': '草稿（未发布）', 'submitted': '待审核', 'published': '已发布',
                'rejected': '已驳回'}


def _esc(text):
    return (str(text if text is not None else '')
            .replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


def _header_lines(doc):
    run = doc['run']
    return [
        '统计月份：%s' % doc['month'],
        '运行版本：%s（第 %s 版）' % (run['id'], run['run_no']),
        '生成时间：%s　生成人：%s' % (run.get('generated_at') or '', run.get('generated_by') or ''),
        '数据截止：%s' % (run.get('cutoff_at') or ''),
        '指标口径：%s　模板：%s　公式版本：%s' % (doc['caliberVersion'], doc['templateVersion'],
                                        doc['formulaVersion']),
        '审核状态：%s%s' % (STATUS_LABEL.get(run['status'], run['status']),
                       '　审核人/时间：%s / %s' % (run.get('approved_by'), run.get('approved_at'))
                       if run.get('approved_by') else ''),
        '质量状态：%s' % {'blocked': '存在阻塞项', 'warning': '存在需注意项',
                     'ready': '可用'}[doc['quality']['status']],
    ]


def _citation_text(refs):
    ids = []
    for r in refs or []:
        mid = r.get('metric_id') if isinstance(r, dict) else str(r)
        if mid and mid not in ids:
            ids.append(mid)
    return '（引用：%s）' % '、'.join(ids) if ids else ''


def render_markdown(doc):
    out = ['# %s 月报（%s）' % (doc['month'], STATUS_LABEL.get(doc['status'], doc['status'])), '']
    out += ['> %s' % line for line in _header_lines(doc)]
    out.append('')
    if doc['quality']['blockers']:
        out.append('## 发布阻塞项')
        out += ['- [%s] %s' % (b.get('issue_type'), b.get('detail'))
                for b in doc['quality']['blockers']]
        out.append('')
    for ch in doc['chapters']:
        out.append('## %s' % ch['title'])
        out.append('')
        for it in ch['items']:
            line = '- **%s**：%s' % (it['label'], it['value'])
            if it.get('refs'):
                line += _citation_text([{'metric_id': r['metric_id']} for r in it['refs']])
            out.append(line)
            if it.get('note'):
                out.append('  - %s' % it['note'])
        for tb in ch['tables']:
            out.append('')
            out.append('**%s**' % tb['title'])
            out.append('')
            if not tb['rows']:
                out.append('_本月无符合条件的记录。_')
            else:
                out.append('| ' + ' | '.join(_esc(c) for c in tb['columns']) + ' |')
                out.append('|' + '---|' * len(tb['columns']))
                for row in tb['rows']:
                    out.append('| ' + ' | '.join(_esc(c).replace('\n', ' ') for c in row) + ' |')
            if tb.get('note'):
                out.append('')
                out.append('> %s' % tb['note'])
            out.append('')
        for nar in ch['narratives']:
            out.append('')
            out.append('%s' % nar['content'])
            cite = _citation_text(nar.get('citations'))
            if cite:
                out.append('')
                out.append('<sub>%s　生成角色：%s</sub>' % (cite, nar.get('sectionKey')))
        out.append('')
    out.append('---')
    out.append('')
    out.append('说明：本表数字全部取自运行版本 %s 的指标快照，导出未重新查询业务表；'
               '「—」表示数据缺失或未导入，不按 0 计。' % doc['run']['id'])
    out.append('AI 生成文字为草稿状态，需人工审核后发布；章节文字中的数字均为快照引用值。')
    return '\n'.join(out)


HTML_CSS = """
body{font-family:"Microsoft YaHei","Segoe UI",Arial,sans-serif;margin:32px;color:#1f2937;line-height:1.7}
h1{font-size:24px;margin:0 0 8px}h2{font-size:19px;margin:26px 0 10px;border-left:4px solid #2563eb;padding-left:10px}
.meta{background:#f1f5f9;border-radius:8px;padding:12px 16px;font-size:13px;color:#334155}
.meta div{margin:2px 0}
ul.items{list-style:none;padding:0}ul.items li{margin:6px 0;padding:8px 12px;background:#f8fafc;border-radius:6px}
ul.items li b{color:#0f172a}
.note{color:#64748b;font-size:12px;margin-left:12px}
table{border-collapse:collapse;width:100%;margin:10px 0 4px;font-size:13px}
th,td{border:1px solid #e2e8f0;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f8fafc}
.tnote{color:#64748b;font-size:12px;margin:2px 0 14px}
.tt{font-weight:600;margin:14px 0 4px}
.nar{margin:10px 0;padding:10px 14px;border:1px dashed #cbd5e1;border-radius:6px;background:#fcfdff}
.cite{color:#2563eb;font-size:12px}
.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;margin-left:8px}
.badge.draft{background:#fef3c7;color:#92400e}.badge.published{background:#dcfce7;color:#166534}
.badge.blocked{background:#fee2e2;color:#991b1b}.badge.warning{background:#fef9c3;color:#854d0e}
.badge.ready{background:#e0f2fe;color:#075985}
footer{margin-top:26px;border-top:1px solid #e2e8f0;padding-top:12px;color:#64748b;font-size:12px}
@media print{body{margin:12mm}.nar{break-inside:avoid}table{break-inside:avoid}}
"""


def render_html(doc):
    q = doc['quality']['status']
    parts = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
             '<title>%s 月报 · %s</title><style>%s</style></head><body>' % (
                 _esc(doc['month']), _esc(STATUS_LABEL.get(doc['status'], doc['status'])), HTML_CSS),
             '<h1>%s 月报<span class="badge %s">%s</span><span class="badge %s">%s</span></h1>' % (
                 _esc(doc['month']),
                 'published' if doc['status'] == 'published' else 'draft',
                 _esc(STATUS_LABEL.get(doc['status'], doc['status'])), q,
                 _esc({'blocked': '存在阻塞项', 'warning': '需注意', 'ready': '数据可用'}[q])),
             '<div class="meta">' + ''.join('<div>%s</div>' % _esc(line)
                                        for line in _header_lines(doc)) + '</div>']
    if doc['quality']['blockers']:
        parts.append('<h2>发布阻塞项</h2><ul class="items">')
        for b in doc['quality']['blockers']:
            parts.append('<li><b>%s</b>　%s</li>' % (_esc(b.get('issue_type')), _esc(b.get('detail'))))
        parts.append('</ul>')
    for ch in doc['chapters']:
        parts.append('<h2>%s</h2>' % _esc(ch['title']))
        if ch['items']:
            parts.append('<ul class="items">')
            for it in ch['items']:
                parts.append('<li><b>%s</b>：%s%s%s</li>' % (
                    _esc(it['label']), _esc(it['value']),
                    _citation_text([{'metric_id': r['metric_id']} for r in (it.get('refs') or [])]),
                    '<div class="note">%s</div>' % _esc(it['note']) if it.get('note') else ''))
            parts.append('</ul>')
        for tb in ch['tables']:
            parts.append('<div class="tt">%s</div>' % _esc(tb['title']))
            if not tb['rows']:
                parts.append('<div class="tnote">本月无符合条件的记录。</div>')
                continue
            parts.append('<table><thead><tr>' + ''.join('<th>%s</th>' % _esc(c)
                                                     for c in tb['columns']) + '</tr></thead><tbody>')
            for row in tb['rows']:
                parts.append('<tr>' + ''.join('<td>%s</td>' % _esc(c) for c in row) + '</tr>')
            parts.append('</tbody></table>')
            if tb.get('note'):
                parts.append('<div class="tnote">%s</div>' % _esc(tb['note']))
        for nar in ch['narratives']:
            parts.append('<div class="nar">%s<div class="cite">%s　生成角色：%s</div></div>' % (
                _esc(nar['content']), _citation_text(nar.get('citations')),
                _esc(nar.get('sectionKey'))))
    parts.append('<footer>数字取自运行版本 %s 的指标快照，导出未重新查询业务表；'
                 '「—」表示缺失或未导入，不按 0 计。AI 章节文字需人工审核后发布。<br>'
                 '口径 %s / 模板 %s / 公式 %s</footer>' % (
                     _esc(doc['run']['id']), _esc(doc['caliberVersion']),
                     _esc(doc['templateVersion']), _esc(doc['formulaVersion'])))
    parts.append('</body></html>')
    return ''.join(parts)


def render_metrics_csv(c, run_id):
    run = dict(c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone())
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['运行版本', run['id']])
    w.writerow(['统计月份', run['month']])
    w.writerow(['审核状态', STATUS_LABEL.get(run['status'], run['status'])])
    w.writerow(['口径版本', run['caliber_version']])
    w.writerow(['公式版本', 'monthly-formula-v1'])
    w.writerow([])
    w.writerow(['指标ID', '维度', '原始值', '生效值', '单位', '数据状态', '质量状态',
                '覆盖率/缺失', '来源', '人工调整', '质量标记', '快照时间'])
    for r in c.execute('SELECT * FROM report_metrics WHERE run_id=? '
                       'ORDER BY metric_id, dimension_json', (run_id,)):
        w.writerow([r['metric_id'], r['dimension_json'], r['raw_value_json'],
                    r['effective_value_json'], r['unit'], r['data_status'], r['quality_status'],
                    r['coverage_json'], r['source_refs_json'], r['adjustment_refs_json'],
                    r['quality_flags_json'], r['created_at']])
    return buf.getvalue()


def render_evidence_md(conn, run_id):
    """证据包说明：把快照关联的源记录列出，供人工复核数字来源。"""
    c = conn.cursor()
    run = dict(c.execute('SELECT * FROM report_runs WHERE id=?', (run_id,)).fetchone())
    out = ['# 月报证据包 · %s' % run['id'], '']
    out += ['- %s' % line for line in _header_lines({'run': run, 'month': run['month'],
                                                    'caliberVersion': run['caliber_version'],
                                                    'templateVersion': run['template_version'],
                                                    'formulaVersion': 'monthly-formula-v1',
                                                    'status': run['status'],
                                                    'quality': {'status': 'ready'}})]
    out.append('')
    evid = c.execute('SELECT * FROM report_evidence WHERE run_id=? '
                     'ORDER BY metric_id, source_table LIMIT 3000', (run_id,)).fetchall()
    if not evid:
        out.append('_本次运行未采集到源记录证据；请先在「月报工作台」执行数据迁移并确认人工记录。_')
    for ev in evid:
        out.append('## %s · %s' % (ev['metric_id'] or '（章节文字）', ev['source_table'] or ''))
        out.append('- 记录 ID：%s' % ev['source_pk'])
        if ev['dimension_json']:
            out.append('- 维度：%s' % ev['dimension_json'])
        if ev['sha256']:
            out.append('- 内容摘要：`%s`' % ev['sha256'][:16])
        raw = ev['raw_json']
        if raw:
            try:
                pretty = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
            except ValueError:
                pretty = str(raw)
            out.append('```json\n%s\n```' % pretty)
        out.append('')
    return '\n'.join(out)
