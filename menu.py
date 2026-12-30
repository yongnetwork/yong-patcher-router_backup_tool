#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import sys
import subprocess

import xmir_base
import gateway


EN = os.environ.get('PATCHER_LANG', '').lower() == 'en'  # set by run_en.bat

def T(zh, en):
  return en if EN else zh


BANNER_TOP = T('getpicion.com勇爱设计network出品yongnetwork.com', 'getpicion.com Yong Design Network - yongnetwork.com')
BANNER_BOTTOM = T('更多教程工具尽在getpicion.com', 'More tutorials and tools: getpicion.com')

BANNER = r"""
{top}
==========================================
                _             _          _
  __ _    ___  | |_   _ __   (_)   ___  (_)   ___    _ __         ___    ___    _ __ ___
 / _` |  / _ \ | __| | '_ \  | |  / __| | |  / _ \  | '_ \       / __|  / _ \  | '_ ` _ \
| (_| | |  __/ | |_  | |_) | | | | (__  | | | (_) | | | | |  _  | (__  | (_) | | | | | | |
 \__, |  \___|  \__| | .__/  |_|  \___| |_|  \___/  |_| |_| (_)  \___|  \___/  |_| |_| |_|
 |___/               |_|

{bottom}
"""

gw = gateway.Gateway(detect_device = False, detect_ssh = False)

def get_default_gateways():
  # IP addresses of the routers this PC is connected to
  try:
    if os.name == 'nt':
      text = subprocess.run([ 'route', 'print', '-4', '0.0.0.0' ], capture_output = True, timeout = 5).stdout.decode('latin1')
      found = re.findall(r'^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)', text, re.M)
    else:
      text = subprocess.run([ 'ip', '-4', 'route' ], capture_output = True, timeout = 5).stdout.decode('latin1')
      found = re.findall(r'^default via (\d+\.\d+\.\d+\.\d+)', text, re.M)
    return list(dict.fromkeys(found))
  except Exception:
    return [ ]

def menu_show():
  print('')
  print('=' * 58)
  print('')
  print(T('Yongnetwork Patcher 路由器通用版', 'Yongnetwork Patcher (universal)'))
  print('')
  print(T(' 1 - 设置路由器IP (当前: {})', ' 1 - Set router IP-address (current value: {})').format(gw.ip_addr))
  print(T(' 2 - 开启SSH (需已解锁telnet, 无需联网)', ' 2 - Enable SSH (telnet must be unlocked, no internet needed)'))
  print(T(' 3 - 完整备份到 "backups" 文件夹 (建议先开启SSH)', ' 3 - Create full backup to "backups" folder (enable SSH first)'))
  print(T(' 4 - 自选分区备份', ' 4 - Back up selected partitions'))
  print(T(' 5 - 恢复备份 (仅 eMMC 机型)', ' 5 - Restore a backup (eMMC routers only)'))
  print(T(' 0 - 退出', ' 0 - Exit'))
  print('')

def menu():
  while True:
    menu_show()
    select = input('Select: ').strip()
    print('')
    if select == '1':
      gateways = get_default_gateways()
      default = gateways[0] if len(gateways) == 1 else ''  # several routers: user must choose
      if gateways:
        print(T('电脑当前连接的路由器: ', 'Routers this PC is connected to: ') + ', '.join(gateways))
      hint = T(f' (直接回车 = {default})', f' (empty = {default})') if default else T(' (直接回车 = 不修改)', ' (empty = do not change)')
      ip_addr = input(T('输入路由器IP', 'Enter device IP-address') + hint + ': ').strip() or default
      if ip_addr:
        subprocess.run([ sys.executable, 'gateway.py', ip_addr ])
    elif select == '2':
      subprocess.run([ sys.executable, 'router_tool.py', 'ssh' ])
    elif select == '3':
      subprocess.run([ sys.executable, 'router_tool.py', 'backup' ])
    elif select == '4':
      subprocess.run([ sys.executable, 'router_tool.py', 'select' ])
    elif select == '5':
      subprocess.run([ sys.executable, 'restore_ssh.py' ])
    elif select == '0':
      sys.exit(0)


sys.stdout.reconfigure(errors = 'replace')  # output may be redirected to non-Chinese encoding
print(BANNER.replace('{top}', BANNER_TOP).replace('{bottom}', BANNER_BOTTOM))
menu()
