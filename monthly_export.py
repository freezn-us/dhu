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


def _md_blocks(blocks):
    out = []
    for b in blocks:
        kind = b.get('type')
        if kind == 'p':
            out += [b['text'], '']
        elif kind == 'subhead':
            out += ['### %s' % b['text'], '']
        elif kind == 'label':
            out += ['**%s**' % b['text'], '']
        elif kind == 'bullets':
            for it in b['items']:
                out.append('- **%s**：%s' % (it['label'], it['text']))
            out.append('')
        elif kind == 'table':
            if b.get('title'):
                out += ['**%s**' % b['title'], '']
            if not b['rows']:
                out += ['_本月无符合条件的记录。_', '']
            else:
                out.append('| ' + ' | '.join(_esc(c) for c in b['columns']) + ' |')
                out.append('|' + '---|' * len(b['columns']))
                for row in b['rows']:
                    out.append('| ' + ' | '.join(_esc(c).replace('\n', ' ') for c in row) + ' |')
                out.append('')
            if b.get('note'):
                out += ['> %s' % b['note'], '']
    return out


def _html_blocks(blocks):
    parts = []
    for b in blocks:
        kind = b.get('type')
        if kind == 'p':
            parts.append('<p>%s</p>' % _esc(b['text']))
        elif kind == 'subhead':
            parts.append('<div class="subh">%s</div>' % _esc(b['text']))
        elif kind == 'label':
            parts.append('<div class="lab">%s</div>' % _esc(b['text']))
        elif kind == 'bullets':
            parts.append('<ul class="items">')
            for it in b['items']:
                parts.append('<li><b>%s</b>：%s</li>' % (_esc(it['label']), _esc(it['text'])))
            parts.append('</ul>')
        elif kind == 'table':
            if b.get('title'):
                parts.append('<div class="tt">%s</div>' % _esc(b['title']))
            if not b['rows']:
                parts.append('<div class="tnote">本月无符合条件的记录。</div>')
                continue
            parts.append('<table><thead><tr>' + ''.join('<th>%s</th>' % _esc(c)
                                                     for c in b['columns']) + '</tr></thead><tbody>')
            for row in b['rows']:
                parts.append('<tr>' + ''.join('<td>%s</td>' % _esc(c) for c in row) + '</tr>')
            parts.append('</tbody></table>')
            if b.get('note'):
                parts.append('<div class="tnote">%s</div>' % _esc(b['note']))
    return ''.join(parts)


def render_markdown(doc):
    pub = doc.get('publication')
    if pub:
        out = ['# %s' % ''.join(pub.get('title') or []), '',
               '## %s' % (pub.get('period') or ''), '']
        out += ['> %s' % line for line in _header_lines(doc)]
        out.append('')
        if doc['quality']['blockers']:
            out.append('## 发布阻塞项')
            out += ['- [%s] %s' % (b.get('issue_type'), b.get('detail'))
                    for b in doc['quality']['blockers']]
            out.append('')
        for ch in pub['chapters']:
            out.append('## %s' % ch['title'])
            out.append('')
            out += _md_blocks(ch['blocks'])
        out += ['---', '',
                '说明：本表数字全部取自运行版本 %s 的指标快照，导出未重新查询业务表；'
                '「—」表示数据缺失或未导入，不按 0 计。' % doc['run']['id'],
                'AI 生成文字为草稿状态，需人工审核后发布；章节文字中的数字均为快照引用值。']
        return '\n'.join(out)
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
.period{font-size:20px;font-weight:700;text-align:center;margin:2px 0 18px}
h1.title{text-align:center;font-size:26px;line-height:1.4}
.subh{font-size:14px;font-weight:700;margin:18px 0 6px}
.lab{font-weight:700;margin:12px 0 4px}
table th{background:#1F497D;color:#fff;text-align:center}
@media print{body{margin:12mm}.nar{break-inside:avoid}table{break-inside:avoid}}
"""


def render_html(doc):
    pub = doc.get('publication')
    if pub:
        q = doc['quality']['status']
        parts = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
                 '<title>%s</title><style>%s</style></head><body>' % (
                     _esc(''.join(pub.get('title') or [])), HTML_CSS),
                 '<h1 class="title">%s</h1><div class="period">%s</div>' % (
                     '<br>'.join(_esc(t) for t in (pub.get('title') or [])),
                     _esc(pub.get('period') or '')),
                 '<div class="meta">' + ''.join('<div>%s</div>' % _esc(line)
                                            for line in _header_lines(doc)) + '</div>']
        if doc['quality']['blockers']:
            parts.append('<h2>发布阻塞项</h2><ul class="items">')
            for b in doc['quality']['blockers']:
                parts.append('<li><b>%s</b>　%s</li>' % (_esc(b.get('issue_type')),
                                                         _esc(b.get('detail'))))
            parts.append('</ul>')
        for ch in pub['chapters']:
            parts.append('<h2>%s</h2>' % _esc(ch['title']))
            parts.append(_html_blocks(ch['blocks']))
        parts.append('<footer>数字取自运行版本 %s 的指标快照，导出未重新查询业务表；'
                     '「—」表示缺失或未导入，不按 0 计。AI 章节文字需人工审核后发布。<br>'
                     '口径 %s / 模板 %s / 公式 %s</footer>' % (
                         _esc(doc['run']['id']), _esc(doc['caliberVersion']),
                         _esc(doc['templateVersion']), _esc(doc['formulaVersion'])))
        parts.append('</body></html>')
        return ''.join(parts)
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


APP_NAME = '东华大学多媒体教室运维系统'


def _draft_mark(status):
    return '' if status == 'published' else '草稿'


def render_pdf(doc):
    """按《东华大学运维工作月报》版式排版 PDF：Letter 纸张、无封面、仅保留页脚。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate, Paragraph, Table,
                                    TableStyle)

    font = 'STSong-Light'
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font))
        pdfmetrics.registerFontFamily(font, normal=font, bold=font, italic=font,
                                      boldItalic=font)

    pub = doc['publication']
    run = doc['run']
    status_label = STATUS_LABEL.get(doc['status'], doc['status'])
    mark = _draft_mark(doc['status'])
    pw, ph = letter
    lm = rm = 3.175 * cm
    tm = bm = 2.54 * cm
    width = pw - lm - rm
    foot_left = '状态：%s　生成时间：%s' % (status_label, run.get('generated_at') or '')

    class _Canvas(pdfcanvas.Canvas):
        def __init__(self, *args, **kwargs):
            pdfcanvas.Canvas.__init__(self, *args, **kwargs)
            self._states = []

        def showPage(self):
            self._states.append((dict(self.__dict__), self._pageNumber))
            self._startPage()

        def save(self):
            total = len(self._states)
            for state, page in self._states:
                self.__dict__.update(state)
                self._chrome(page, total)
                pdfcanvas.Canvas.showPage(self)
            pdfcanvas.Canvas.save(self)

        def _chrome(self, page, total):
            self.saveState()
            self.setFont(font, 8)
            self.setFillColor(colors.HexColor('#64748b'))
            self.drawString(lm, bm - 0.9 * cm, foot_left)
            self.drawRightString(pw - rm, bm - 0.9 * cm,
                                 '运行版本 %s（第 %s 版）　第 %d 页 / 共 %d 页'
                                 % (run['id'], run['run_no'], page, total))
            self.restoreState()

    def _watermark(canv, _doc):
        if not mark:
            return
        canv.saveState()
        canv.setFont(font, 96)
        canv.setFillColor(colors.Color(0.86, 0.86, 0.86, alpha=0.55))
        canv.translate(pw / 2.0, ph / 2.0)
        canv.rotate(35)
        canv.drawCentredString(0, 0, mark)
        canv.restoreState()

    buf = io.BytesIO()
    tpl = BaseDocTemplate(buf, pagesize=letter, leftMargin=lm, rightMargin=rm,
                          topMargin=tm, bottomMargin=bm,
                          title='%s 月报' % doc['month'], author=APP_NAME,
                          subject='%s 月报 %s' % (doc['month'], run['id']))
    tpl.addPageTemplates([PageTemplate(
        id='body', onPage=_watermark,
        frames=[Frame(lm, bm, width, ph - tm - bm, id='body', showBoundary=0)])])

    def st(name, size, leading, **kw):
        return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, **kw)

    s_title = st('title', 22, 30, alignment=1)
    s_period = st('period', 14, 22, alignment=1, spaceBefore=4, spaceAfter=10)
    s_h2 = st('h2', 15, 22, spaceBefore=10, spaceAfter=4)
    s_sub = st('sub', 12.5, 19, spaceBefore=8, spaceAfter=3)
    s_body = st('body', 10.5, 17, spaceAfter=3)
    s_note = st('note', 9.5, 14, spaceAfter=4)
    s_bullet = st('bullet', 10.5, 17, leftIndent=14, bulletIndent=2, spaceAfter=2)
    s_label = st('label', 10.5, 17, spaceBefore=6, spaceAfter=2)
    s_cell = st('cell', 9.5, 13)
    s_cellc = st('cellc', 9.5, 13, alignment=1)
    s_head = st('head', 10, 14, alignment=1, textColor=colors.white)

    story = []
    for line in pub.get('title') or []:
        story.append(Paragraph(_esc(line), s_title))
    story.append(Paragraph(_esc(pub.get('period') or ''), s_period))
    if doc['quality']['blockers']:
        story.append(Paragraph('发布阻塞项：%s' % '；'.join(
            '%s %s' % (b.get('issue_type'), b.get('detail'))
            for b in doc['quality']['blockers']), s_note))

    for ch in pub['chapters']:
        story.append(Paragraph(_esc(ch['title']), s_h2))
        for b in ch['blocks']:
            kind = b.get('type')
            if kind == 'p':
                story.append(Paragraph(_esc(b['text']),
                                       s_note if b.get('kind') == 'note' else s_body))
            elif kind == 'subhead':
                story.append(Paragraph(_esc(b['text']), s_sub))
            elif kind == 'label':
                story.append(Paragraph('<b>%s</b>' % _esc(b['text']), s_label))
            elif kind == 'bullets':
                for it in b['items']:
                    story.append(Paragraph('<b>%s</b>：%s' % (_esc(it['label']),
                                                             _esc(it['text'])),
                                           s_bullet, bulletText='·'))
            elif kind == 'table':
                n = len(b['columns'])
                data = [[Paragraph(_esc(c), s_head) for c in b['columns']]]
                cell_style = s_cellc if b.get('align') == 'center' else s_cell
                for row in b['rows']:
                    data.append([Paragraph(_esc(row[i] if i < len(row) else ''), cell_style)
                                 for i in range(n)])
                tbl = Table(data, colWidths=[w * cm for w in (b.get('widths') or [])],
                            repeatRows=1, hAlign='CENTER')
                tbl.setStyle(TableStyle([
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F497D')),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 3),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 3),
                    ('TOPPADDING', (0, 0), (-1, -1), 2),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
                ]))
                story.append(tbl)
                if b.get('note'):
                    story.append(Paragraph(_esc(b['note']), s_note))

    tpl.build(story, canvasmaker=_Canvas)
    return buf.getvalue()


def _docx_field(paragraph, instr, size=8):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    run = paragraph.add_run()
    run.font.name = '微软雅黑'
    run.font.size = Pt(size)
    run._element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    text = OxmlElement('w:instrText')
    text.set(qn('xml:space'), 'preserve')
    text.text = instr
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    for el in (begin, text, end):
        run._r.append(el)


def _docx_shade(cell, fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:fill'), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _docx_watermark(paragraph, text):
    from docx.oxml import parse_xml
    xml = (
        '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:o="urn:schemas-microsoft-com:office:office"><w:r><w:pict>'
        '<v:shapetype id="_x0000_t136" coordsize="21600,21600" o:spt="136" adj="10800" '
        'path="m@7,l@8,m@5,21600l@6,21600e"><v:formulas>'
        '<v:f eqn="sum #0 0 10800"/><v:f eqn="prod #0 2 1"/><v:f eqn="sum 21600 0 @1"/>'
        '<v:f eqn="sum 0 0 @2"/><v:f eqn="sum 21600 0 @3"/><v:f eqn="if @0 @3 0"/>'
        '<v:f eqn="if @0 21600 @1"/><v:f eqn="if @0 0 @2"/><v:f eqn="if @0 @4 21600"/>'
        '<v:f eqn="mid @5 @6"/><v:f eqn="mid @8 @5"/><v:f eqn="mid @7 @8"/>'
        '<v:f eqn="mid @6 @7"/><v:f eqn="sum @6 0 @5"/></v:formulas>'
        '<v:path textpathok="t" o:connecttype="custom" '
        'o:connectlocs="@9,0;@10,10800;@11,21600;@12,10800" o:connectangles="270,180,90,0"/>'
        '<v:textpath on="t" fitshape="t"/>'
        '<v:handles><v:h position="#0,bottomRight" xrange="6629,14971"/></v:handles>'
        '<o:lock v:ext="edit" text="t" shapetype="t"/></v:shapetype>'
        '<v:shape id="PowerPlusWaterMarkObject" o:spid="_x0000_s2049" type="#_x0000_t136" '
        'style="position:absolute;margin-left:0;margin-top:0;width:420pt;height:210pt;'
        'rotation:315;z-index:-251654144;mso-position-horizontal:center;'
        'mso-position-horizontal-relative:margin;mso-position-vertical:center;'
        'mso-position-vertical-relative:margin" o:allowincell="f" fillcolor="#ececec" '
        'stroked="f"><v:textpath style="font-family:&quot;微软雅黑&quot;;font-size:1pt" '
        'string="%s"/></v:shape></w:pict></w:r></w:p>' % text)
    paragraph._p.addnext(parse_xml(xml))


def render_docx(doc):
    """按《东华大学运维工作月报》版式输出可再编辑 Word：无封面，仅保留页脚。"""
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    pub = doc['publication']
    run = doc['run']
    status_label = STATUS_LABEL.get(doc['status'], doc['status'])
    mark = _draft_mark(doc['status'])
    d = Document()

    normal = d.styles['Normal']
    normal.font.name = '微软雅黑'
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.line_spacing = 1.15

    sec = d.sections[0]
    sec.page_width = Cm(21.59)
    sec.page_height = Cm(27.94)
    sec.top_margin = Cm(2.54)
    sec.bottom_margin = Cm(2.54)
    sec.left_margin = Cm(3.175)
    sec.right_margin = Cm(3.175)
    body_width = Cm(15.24)

    def add(p, text, size=10.5, bold=False, color=None):
        r = p.add_run(text)
        r.font.name = '微软雅黑'
        r.font.size = Pt(size)
        r.font.bold = bold
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        r._element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
        return r

    def para(text='', size=10.5, bold=False, color=None, align=None, before=None, after=None):
        p = d.add_paragraph()
        if text:
            add(p, text, size, bold, color)
        if align is not None:
            p.alignment = align
        if before is not None:
            p.paragraph_format.space_before = Pt(before)
        if after is not None:
            p.paragraph_format.space_after = Pt(after)
        return p

    hdr = sec.header.paragraphs[0]
    if mark:
        _docx_watermark(hdr, mark)

    ftr = sec.footer.paragraphs[0]
    ftr.paragraph_format.tab_stops.add_tab_stop(body_width, WD_TAB_ALIGNMENT.RIGHT)
    add(ftr, '状态：%s　生成时间：%s' % (status_label, run.get('generated_at') or ''),
        8, color='64748b')
    ftr.add_run('\t')
    add(ftr, '运行版本 %s（第 %s 版）　第 ' % (run['id'], run['run_no']), 8, color='64748b')
    _docx_field(ftr, 'PAGE')
    add(ftr, ' 页 / 共 ', 8, color='64748b')
    _docx_field(ftr, 'NUMPAGES')
    add(ftr, ' 页', 8, color='64748b')

    for line in pub.get('title') or []:
        para(line, 22, True, align=WD_ALIGN_PARAGRAPH.CENTER, after=0)
    para(pub.get('period') or '', 14, True, align=WD_ALIGN_PARAGRAPH.CENTER,
         before=6, after=10)

    if doc['quality']['blockers']:
        para('发布阻塞项：%s' % '；'.join('%s %s' % (b.get('issue_type'), b.get('detail'))
                                    for b in doc['quality']['blockers']), 9.5, after=6)

    def add_table(block):
        columns, rows = block['columns'], block['rows']
        n = len(columns)
        widths = block.get('widths') or [15.24 / n] * n
        t = d.add_table(rows=1, cols=n)
        t.style = 'Table Grid'
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        layout = OxmlElement('w:tblLayout')
        layout.set(qn('w:type'), 'fixed')
        t._tbl.tblPr.append(layout)
        header = t.rows[0]
        tr_pr = header._tr.get_or_add_trPr()
        repeat = OxmlElement('w:tblHeader')
        repeat.set(qn('w:val'), 'true')
        tr_pr.append(repeat)
        for i, col in enumerate(columns):
            cell = header.cells[i]
            _docx_shade(cell, '1F497D')
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            add(p, str(col), 10, True, 'FFFFFF')
        for row in rows:
            cells = t.add_row().cells
            for i in range(n):
                p = cells[i].paragraphs[0]
                if block.get('align') == 'center':
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                add(p, str(row[i] if i < len(row) else ''), 9.5)
        for row in t.rows:
            for i, cell in enumerate(row.cells):
                cell.width = Cm(widths[i] if i < len(widths) else 15.24 / n)
        for i, col in enumerate(t.columns):
            col.width = Cm(widths[i] if i < len(widths) else 15.24 / n)

    for ch in pub['chapters']:
        para(ch['title'], 15, True, before=10, after=4)
        for b in ch['blocks']:
            kind = b.get('type')
            if kind == 'p':
                para(b['text'], 9.5 if b.get('kind') == 'note' else 10.5, after=3)
            elif kind == 'subhead':
                para(b['text'], 12.5, True, before=8, after=3)
            elif kind == 'label':
                para(b['text'], 10.5, True, before=4, after=2)
            elif kind == 'bullets':
                for it in b['items']:
                    p = d.add_paragraph(style='List Bullet')
                    p.paragraph_format.space_after = Pt(2)
                    add(p, it['label'] + '：', 10.5, True)
                    add(p, it['text'], 10.5)
            elif kind == 'table':
                add_table(b)
                if b.get('note'):
                    para(b['note'], 9.5, after=6)

    d.core_properties.title = '东华大学松江校区多媒体教室及机房运维工作月报'
    d.core_properties.subject = '%s 月报 %s' % (doc['month'], run['id'])
    d.core_properties.author = APP_NAME
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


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
    """证据包说明：明细附表 + 快照关联的源记录，供人工复核数字来源。"""
    import monthly_doc as DOC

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
    detail = DOC.build_detail(conn, run_id)
    out.append('## 明细附表')
    out.append('')
    out.append('> 正文只保留统计与分析；逐日、逐条、逐地点、逐批次与稽核过程明细如下。')
    out.append('')
    for tb in (detail or {}).get('tables', []):
        out.append('### %s' % tb['title'])
        out.append('')
        if not tb['rows']:
            out.append('_本月无符合条件的记录。_')
        else:
            out.append('| ' + ' | '.join(_esc(col) for col in tb['columns']) + ' |')
            out.append('|' + '---|' * len(tb['columns']))
            for row in tb['rows']:
                out.append('| ' + ' | '.join(_esc(v).replace('\n', ' ') for v in row) + ' |')
        if tb.get('note'):
            out.append('')
            out.append('> %s' % tb['note'])
        out.append('')
    out.append('## 源记录证据')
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
