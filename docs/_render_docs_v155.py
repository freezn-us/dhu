# -*- coding: utf-8 -*-
"""Render the v1.5.5 handbooks (internal dev doc + external user guide) to A4 PDF.

Version tag and analysis date are stamped on the cover, the info table,
and the running header / footer of every page.
"""
from pathlib import Path
from playwright.sync_api import sync_playwright

DOCS = Path(r"D:\File\AI\dhu\docs")
VERSION = "v1.5.5"
ANALYSIS_DATE = "2026-11-25"

JOBS = [
    {
        "html": DOCS / "开发功能文档_v1.5.5_内部.html",
        "pdf": DOCS / "东华大学多媒体教室运维系统_开发功能文档_v1.5.5_内部.pdf",
        "header": "东华大学多媒体教室运维系统 · 开发功能文档（内部参考）",
        "footer": "内部资料 · 请勿外传",
    },
    {
        "html": DOCS / "功能使用手册_v1.5.5.html",
        "pdf": DOCS / "东华大学多媒体教室运维系统_功能使用手册_v1.5.5.pdf",
        "header": "东华大学多媒体教室运维系统 · 功能使用手册",
        "footer": "东华大学信息中心",
    },
]

HEADER = """<div style="font-family:'Microsoft YaHei',sans-serif;font-size:7.6pt;color:#8a94a6;width:100%;padding:0 16mm;display:flex;justify-content:space-between;letter-spacing:.02em;">
<span>{left}</span><span>{version}　|　分析日期 {date}</span></div>"""

FOOTER = """<div style="font-family:'Microsoft YaHei',sans-serif;font-size:7.6pt;color:#8a94a6;width:100%;padding:0 16mm;display:flex;justify-content:space-between;letter-spacing:.02em;">
<span>{left}</span><span>{version}　·　第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span></div>"""


def launch(pw):
    try:
        return pw.chromium.launch(channel="chrome")
    except Exception as exc:
        print("chrome channel unavailable, fallback to bundled chromium:", exc)
        return pw.chromium.launch()


def main():
    with sync_playwright() as pw:
        browser = launch(pw)
        page = browser.new_page(viewport={"width": 1200, "height": 1600})
        for job in JOBS:
            page.goto(job["html"].as_uri(), wait_until="load")
            page.wait_for_timeout(900)
            page.emulate_media(media="print")
            page.pdf(
                path=str(job["pdf"]),
                format="A4",
                print_background=True,
                prefer_css_page_size=False,
                display_header_footer=True,
                header_template=HEADER.format(
                    left=job["header"], version=VERSION, date=ANALYSIS_DATE
                ),
                footer_template=FOOTER.format(left=job["footer"], version=VERSION),
                margin={"top": "14mm", "bottom": "13mm", "left": "0", "right": "0"},
            )
            print("written:", job["pdf"].name, "->", job["pdf"].stat().st_size, "bytes")
        browser.close()


if __name__ == "__main__":
    main()
