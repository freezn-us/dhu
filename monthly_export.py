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


APP_NAME = '东华大学多媒体教室运维系统'
QUALITY_LABEL = {'blocked': '存在阻塞项', 'warning': '需注意', 'ready': '数据可用'}
FOOT_NOTE = ('数字取自运行版本 %s 的指标快照，导出未重新查询业务表；'
             '「—」表示缺失或未导入，不按 0 计。AI 章节文字需人工审核后发布。')


def _br(text):
    return _esc(text).replace('\n', '<br/>')


def _meta_pairs(doc):
    pairs = []
    for line in _header_lines(doc):
        key, _, val = line.partition('：')
        pairs.append((key, val) if val else ('', line))
    return pairs


def _draft_mark(status):
    return '' if status == 'published' else '草稿'


def _col_widths(columns, rows, total):
    n = len(columns)
    weights = []
    for i in range(n):
        cells = [str(columns[i])] + [str(r[i]) for r in rows if i < len(r)]
        weights.append(float(min(max(max(len(c) for c in cells), 4), 40)))
    s = sum(weights) or 1.0
    return [total * w / s for w in weights]


def render_pdf(doc):
    """把七章快照排成 A4 纵向 PDF：封面 + 页眉页脚 + 页码，未发布版本打「草稿」水印。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import (BaseDocTemplate, Frame, PageBreak, PageTemplate,
                                    Paragraph, Spacer, Table, TableStyle)

    font = 'STSong-Light'
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font))

    run = doc['run']
    status_label = STATUS_LABEL.get(doc['status'], doc['status'])
    quality_label = QUALITY_LABEL.get(doc['quality']['status'], doc['quality']['status'])
    mark = _draft_mark(doc['status'])
    pw, ph = A4
    lm = rm = 20 * mm
    tm = 24 * mm
    bm = 22 * mm
    width = pw - lm - rm
    head_left = '%s · %s 月报' % (APP_NAME, doc['month'])
    head_right = '运行版本 %s（第 %s 版）' % (run['id'], run['run_no'])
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
            self.setFont(font, 8.5)
            self.setFillColor(colors.HexColor('#64748b'))
            self.setStrokeColor(colors.HexColor('#e2e8f0'))
            self.setLineWidth(0.5)
            if page > 1:
                self.drawString(lm, ph - 15 * mm, head_left)
                self.drawRightString(pw - rm, ph - 15 * mm, head_right)
                self.line(lm, ph - 17 * mm, pw - rm, ph - 17 * mm)
            self.line(lm, bm - 6 * mm, pw - rm, bm - 6 * mm)
            self.drawString(lm, bm - 11 * mm, foot_left)
            self.drawRightString(pw - rm, bm - 11 * mm, '第 %d 页 / 共 %d 页' % (page, total))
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
    tpl = BaseDocTemplate(buf, pagesize=A4, leftMargin=lm, rightMargin=rm,
                          topMargin=tm, bottomMargin=bm,
                          title='%s 月报' % doc['month'], author=APP_NAME,
                          subject='%s 月报 %s' % (doc['month'], run['id']))
    tpl.addPageTemplates([PageTemplate(
        id='body', onPage=_watermark,
        frames=[Frame(lm, bm, width, ph - tm - bm, id='body', showBoundary=0)])])

    def st(name, size, leading, **kw):
        return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, **kw)

    s_org = st('org', 15, 22, alignment=1, textColor=colors.HexColor('#475569'))
    s_title = st('title', 30, 40, alignment=1, textColor=colors.HexColor('#0f172a'))
    s_sub = st('sub', 12, 18, alignment=1, textColor=colors.HexColor('#64748b'))
    s_h2 = st('h2', 15, 22, spaceBefore=14, spaceAfter=6,
              textColor=colors.HexColor('#1d4ed8'))
    s_item = st('item', 10.5, 16, leftIndent=6, spaceAfter=3)
    s_note = st('note', 9, 13, leftIndent=16, textColor=colors.HexColor('#64748b'))
    s_tt = st('tt', 10.5, 16, spaceBefore=8, spaceAfter=3,
              textColor=colors.HexColor('#0f172a'))
    s_tnote = st('tnote', 9, 13, spaceAfter=8, textColor=colors.HexColor('#64748b'))
    s_cell = st('cell', 8.5, 12)
    s_cellh = st('cellh', 8.5, 12, textColor=colors.HexColor('#0f172a'))
    s_nar = st('nar', 10.5, 17, spaceBefore=6, spaceAfter=4, borderWidth=0.6,
               borderColor=colors.HexColor('#cbd5e1'), borderPadding=8,
               backColor=colors.HexColor('#fcfdff'))
    s_cite = st('cite', 9, 13, spaceAfter=8, textColor=colors.HexColor('#2563eb'))
    s_foot = st('foot', 9, 14, spaceBefore=14, textColor=colors.HexColor('#64748b'))
    s_meta = st('meta', 10, 15)
    s_metak = st('metak', 10, 15, textColor=colors.HexColor('#475569'))

    story = [Spacer(1, 38 * mm),
             Paragraph(_esc(APP_NAME), s_org),
             Spacer(1, 6 * mm),
             Paragraph(_esc('%s 月报' % doc['month']), s_title),
             Spacer(1, 5 * mm),
             Paragraph(_esc('运行版本 %s（第 %s 版）' % (run['id'], run['run_no'])), s_sub),
             Spacer(1, 3 * mm),
             Paragraph(_esc('状态：%s　　质量：%s' % (status_label, quality_label)), s_sub),
             Spacer(1, 14 * mm)]
    meta = [[Paragraph(_esc(k), s_metak), Paragraph(_esc(v), s_meta)]
            for k, v in _meta_pairs(doc)]
    mt = Table(meta, colWidths=[32 * mm, width - 32 * mm], hAlign='CENTER')
    mt.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
        ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#f8fafc')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    story += [mt, Spacer(1, 10 * mm),
              Paragraph(_esc('本文件由系统按指标快照自动生成；内容与同版本 Markdown / HTML 导出一致。'),
                        s_sub),
              PageBreak()]

    if doc['quality']['blockers']:
        story.append(Paragraph('发布阻塞项', s_h2))
        for b in doc['quality']['blockers']:
            story.append(Paragraph('%s　%s' % (_esc(b.get('issue_type')),
                                              _esc(b.get('detail'))), s_item))

    for ch in doc['chapters']:
        story.append(Paragraph(_esc(ch['title']), s_h2))
        for it in ch['items']:
            cite = _citation_text([{'metric_id': r['metric_id']} for r in (it.get('refs') or [])])
            story.append(Paragraph(
                '<font color="#0f172a">%s</font>：%s%s' % (
                    _esc(it['label']), _br(it['value']), _esc(cite)), s_item))
            if it.get('note'):
                story.append(Paragraph(_br(it['note']), s_note))
        for tb in ch['tables']:
            story.append(Paragraph(_esc(tb['title']), s_tt))
            if not tb['rows']:
                story.append(Paragraph('本月无符合条件的记录。', s_tnote))
                continue
            n = len(tb['columns'])
            data = [[Paragraph(_br(c), s_cellh) for c in tb['columns']]]
            for row in tb['rows']:
                data.append([Paragraph(_br(row[i] if i < len(row) else ''), s_cell)
                             for i in range(n)])
            tbl = Table(data, colWidths=_col_widths(tb['columns'], tb['rows'], width),
                        repeatRows=1, hAlign='LEFT')
            tbl.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#e2e8f0')),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f8fafc')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 4),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 3),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ]))
            story.append(tbl)
            if tb.get('note'):
                story.append(Paragraph(_br(tb['note']), s_tnote))
        for nar in ch['narratives']:
            story.append(Paragraph(_br(nar['content']), s_nar))
            cite = _citation_text(nar.get('citations'))
            if cite:
                story.append(Paragraph(
                    _esc('%s　生成角色：%s' % (cite, nar.get('sectionKey') or '')), s_cite))

    story.append(Paragraph(_esc(FOOT_NOTE % run['id']), s_foot))
    tpl.build(story, canvasmaker=_Canvas)
    return buf.getvalue()


def _docx_field(paragraph, instr):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    run = paragraph.add_run()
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


def _docx_box(paragraph, color='cbd5e1'):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pbdr = OxmlElement('w:pBdr')
    for edge in ('top', 'left', 'bottom', 'right'):
        el = OxmlElement('w:' + edge)
        el.set(qn('w:val'), 'single')
        el.set(qn('w:sz'), '6')
        el.set(qn('w:space'), '6')
        el.set(qn('w:color'), color)
        pbdr.append(el)
    paragraph._p.get_or_add_pPr().append(pbdr)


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
    """把七章快照排成可再编辑的 Word：封面 + 页眉页脚 + 页码，未发布版本打「草稿」水印。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    run = doc['run']
    status_label = STATUS_LABEL.get(doc['status'], doc['status'])
    quality_label = QUALITY_LABEL.get(doc['quality']['status'], doc['quality']['status'])
    mark = _draft_mark(doc['status'])
    d = Document()

    normal = d.styles['Normal']
    normal.font.name = '微软雅黑'
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')

    sec = d.sections[0]
    sec.top_margin = Cm(2.4)
    sec.bottom_margin = Cm(2.0)
    sec.left_margin = Cm(2.0)
    sec.right_margin = Cm(2.0)
    body_width = Cm(17.0)

    def para(container, text='', size=10.5, bold=False, color=None, align=None,
             indent=None, before=None, after=None):
        p = container.add_paragraph()
        if text:
            add(p, text, size, bold, color)
        if align is not None:
            p.alignment = align
        if indent is not None:
            p.paragraph_format.left_indent = Cm(indent)
        if before is not None:
            p.paragraph_format.space_before = Pt(before)
        if after is not None:
            p.paragraph_format.space_after = Pt(after)
        return p

    def add(p, text, size=10.5, bold=False, color=None):
        r = p.add_run(text)
        r.font.name = '微软雅黑'
        r.font.size = Pt(size)
        r.font.bold = bold
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        r._element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
        return r

    hdr = sec.header.paragraphs[0]
    hdr.paragraph_format.tab_stops.add_tab_stop(body_width, WD_TAB_ALIGNMENT.RIGHT)
    add(hdr, '%s · %s 月报' % (APP_NAME, doc['month']), 9, color='64748b')
    hdr.add_run('\t')
    add(hdr, ('【%s】' % mark if mark else '') + '运行版本 %s' % run['id'], 9, color='64748b')
    if mark:
        _docx_watermark(hdr, mark)

    ftr = sec.footer.paragraphs[0]
    ftr.paragraph_format.tab_stops.add_tab_stop(body_width, WD_TAB_ALIGNMENT.RIGHT)
    add(ftr, '状态：%s　生成时间：%s' % (status_label, run.get('generated_at') or ''),
        9, color='64748b')
    ftr.add_run('\t')
    add(ftr, '第 ', 9, color='64748b')
    _docx_field(ftr, 'PAGE')
    add(ftr, ' 页 / 共 ', 9, color='64748b')
    _docx_field(ftr, 'NUMPAGES')
    add(ftr, ' 页', 9, color='64748b')

    para(d, '', before=60)
    para(d, APP_NAME, 15, color='475569', align=WD_ALIGN_PARAGRAPH.CENTER, after=10)
    para(d, '%s 月报' % doc['month'], 28, bold=True, color='0f172a',
         align=WD_ALIGN_PARAGRAPH.CENTER, after=10)
    para(d, '运行版本 %s（第 %s 版）' % (run['id'], run['run_no']), 12, color='64748b',
         align=WD_ALIGN_PARAGRAPH.CENTER, after=4)
    para(d, '状态：%s　　质量：%s' % (status_label, quality_label), 12, color='64748b',
         align=WD_ALIGN_PARAGRAPH.CENTER, after=24)

    meta = d.add_table(rows=0, cols=2)
    meta.style = 'Table Grid'
    for k, v in _meta_pairs(doc):
        cells = meta.add_row().cells
        cells[0].text = k
        cells[1].text = v
        _docx_shade(cells[0], 'f8fafc')
        cells[0].width = Cm(4.0)
        cells[1].width = Cm(13.0)
        for c in cells:
            for p in c.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(10)
                    r.font.name = '微软雅黑'
                    r._element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
    para(d, '本文件由系统按指标快照自动生成；内容与同版本 Markdown / HTML 导出一致。',
         9, color='64748b', align=WD_ALIGN_PARAGRAPH.CENTER, before=18)
    d.add_page_break()

    if doc['quality']['blockers']:
        para(d, '发布阻塞项', 15, bold=True, color='1d4ed8', before=8, after=6)
        for b in doc['quality']['blockers']:
            para(d, '%s　%s' % (b.get('issue_type'), b.get('detail')), 10.5,
                 indent=0.4, after=3)

    for ch in doc['chapters']:
        para(d, ch['title'], 15, bold=True, color='1d4ed8', before=14, after=6)
        for it in ch['items']:
            p = para(d, '', indent=0.3, after=3)
            add(p, it['label'] + '：', 10.5, bold=True, color='0f172a')
            add(p, str(it['value'] if it['value'] is not None else ''), 10.5)
            cite = _citation_text([{'metric_id': r['metric_id']} for r in (it.get('refs') or [])])
            if cite:
                add(p, cite, 9, color='2563eb')
            if it.get('note'):
                para(d, it['note'], 9, color='64748b', indent=0.8, after=3)
        for tb in ch['tables']:
            para(d, tb['title'], 10.5, bold=True, color='0f172a', before=8, after=3)
            if not tb['rows']:
                para(d, '本月无符合条件的记录。', 9, color='64748b', after=8)
                continue
            widths = _col_widths(tb['columns'], tb['rows'], 17.0)
            t = d.add_table(rows=1, cols=len(tb['columns']))
            t.style = 'Table Grid'
            t.autofit = False
            for i, col in enumerate(tb['columns']):
                cell = t.rows[0].cells[i]
                cell.text = str(col)
                _docx_shade(cell, 'f8fafc')
            for row in tb['rows']:
                cells = t.add_row().cells
                for i in range(len(tb['columns'])):
                    cells[i].text = str(row[i] if i < len(row) else '')
            for ri, row in enumerate(t.rows):
                for i, cell in enumerate(row.cells):
                    cell.width = Cm(widths[i])
                    for p in cell.paragraphs:
                        for r in p.runs:
                            r.font.size = Pt(8.5)
                            r.font.name = '微软雅黑'
                            r._element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
                            if ri == 0:
                                r.font.bold = True
            if tb.get('note'):
                para(d, tb['note'], 9, color='64748b', after=8)
        for nar in ch['narratives']:
            p = para(d, nar['content'], 10.5, before=6, after=2)
            _docx_box(p)
            cite = _citation_text(nar.get('citations'))
            if cite:
                para(d, '%s　生成角色：%s' % (cite, nar.get('sectionKey') or ''), 9,
                     color='2563eb', after=8)

    para(d, FOOT_NOTE % run['id'], 9, color='64748b', before=14)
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
