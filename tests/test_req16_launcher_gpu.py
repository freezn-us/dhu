# -*- coding: utf-8 -*-
"""req16: 启动器禁用 GPU 加速，规避 Edge/Chrome 应用窗口闪退。

纯单元测试：mock 掉 browser_candidates / subprocess.Popen，
验证 open_page 传给浏览器的参数里含 --disable-gpu 且保留 --app=。
"""
import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import launcher  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print('  PASS %s' % name)
    else:
        FAIL += 1
        print('  FAIL %s %s' % (name, detail))


def main():
    print('=== req16 启动器 GPU 加速禁用 ===')
    edge = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    url = 'http://127.0.0.1:8420/'

    # 1) 常量定义
    check('TC-1601 定义 BROWSER_FLAGS',
          hasattr(launcher, 'BROWSER_FLAGS') and isinstance(launcher.BROWSER_FLAGS, list))
    check('TC-1602 含 --disable-gpu',
          '--disable-gpu' in launcher.BROWSER_FLAGS)
    check('TC-1603 含 --disable-gpu-compositing',
          '--disable-gpu-compositing' in launcher.BROWSER_FLAGS)

    # 2) open_page 传参（mock Popen）
    calls = []
    with mock.patch.object(launcher, 'browser_candidates', return_value=[edge]), \
         mock.patch.object(launcher.subprocess, 'Popen',
                           side_effect=lambda args, **kw: calls.append((args, kw))):
        desc = launcher.open_page(url)

    check('TC-1604 只启动一次浏览器', len(calls) == 1, calls)
    if calls:
        args, kw = calls[0]
        check('TC-1605 保留 --app= 应用窗口', any(str(a).startswith('--app=') for a in args), args)
        check('TC-1606 传入 --disable-gpu', '--disable-gpu' in args, args)
        check('TC-1607 传入 --disable-gpu-compositing', '--disable-gpu-compositing' in args, args)
        check('TC-1608 --app= 指向本系统地址',
              '--app=' + url in args, args)
        check('TC-1609 浏览器路径为首个候选', args[0] == edge, args)
        check('TC-1610 仍使用 close_fds', kw.get('close_fds') is True, kw)
    check('TC-1611 返回说明含禁用GPU', '禁用GPU' in desc, desc)

    # 3) 无浏览器候选时降级默认浏览器（不应传 GPU 参数）
    with mock.patch.object(launcher, 'browser_candidates', return_value=[]), \
         mock.patch.object(launcher.webbrowser, 'open') as wb:
        desc2 = launcher.open_page(url)
    check('TC-1612 无候选时走默认浏览器', desc2 == '默认浏览器', desc2)
    check('TC-1613 默认浏览器仍打开本系统', wb.call_args[0][0] == url, wb.call_args)

    print('\n结果: %d PASS, %d FAIL' % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
