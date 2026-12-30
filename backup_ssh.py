#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Full backup (MTD flash and eMMC) of any Linux/OpenWrt router with SSH or telnet access.
# The partitions are streamed directly to the PC: nothing is written to the flash.
#
# Usage: backup_ssh.py [select]

import os
import sys
import re
import time
import shutil
import socket
import gzip
import hashlib

import xmir_base
import ssh2
import ssh2.session
import gateway
from router_tool import T, die, open_telnet, port_open, TelnetError


BACKUP_DIR = 'backups'
READ_TIMEOUT = 30  # seconds without any data
LARGE_SIZE = 300 * 1024 * 1024  # eMMC partitions larger than this are saved only on request


# JDCloud: "plugin" is always saved, "storage" is only a cache
ALWAYS_SAVE = ('plugin',)
NEVER_SAVE = {
  'swap':    T('虚拟内存, 不需要备份', 'virtual memory, not needed'),
  'storage': T('缓存盘, 不需要备份', 'cache disk, not needed'),
}


class NoConnect(Exception): pass

class AuthFailed(Exception): pass


class Router():
  def __init__(self, ip, port, login):
    self.ip = ip
    self.port = port
    self.login = login
    self.passw = None
    self.sock = None
    self.ssh = None

  def close(self):
    for func in (lambda: self.ssh.disconnect(), lambda: self.sock.close()):
      try:
        func()
      except Exception:
        pass
    self.ssh = None
    self.sock = None

  def connect(self, passw):
    # new connection for every attempt: dropbear limits the number of auth tries
    self.close()
    try:
      self.sock = socket.create_connection((self.ip, self.port), timeout = 4)
      self.sock.settimeout(None)
      self.ssh = ssh2.session.Session()
      self.ssh.set_timeout(10 * 1000)
      self.ssh.handshake(self.sock)
    except Exception as e:
      self.close()
      raise NoConnect(str(e) or type(e).__name__)
    try:
      if not passw:
        self.ssh.userauth_list(self.login)  # server may accept login without password
      if not self.ssh.userauth_authenticated():
        self.ssh.userauth_password(self.login, passw)
    except Exception:
      pass
    if not self.ssh.userauth_authenticated():
      self.close()
      raise AuthFailed()
    self.passw = passw
    self.ssh.set_timeout(READ_TIMEOUT * 1000)

  def stream(self, cmd):
    # stderr must be redirected, otherwise unread data can block the channel
    channel = self.ssh.open_session()
    channel.execute(f'( {cmd} ) 2>/dev/null')
    while True:
      size, data = channel.read(64 * 1024)
      if size < 0:
        raise ConnectionError(f'SSH read error {size}')
      if size == 0:
        break
      yield data
    channel.close()
    channel.wait_closed()

  def run(self, cmd):
    return b''.join(self.stream(cmd)).decode('utf-8', 'replace')

  def read_part(self, part):
    return self.stream(part['cmd'])


class TelnetRouter():
  # slow fallback for routers without SSH server
  def __init__(self, gw):
    self.gw = gw
    self.passw = None
    self.connect(None)

  def connect(self, passw):
    self.telnet = open_telnet(self.gw)

  @property
  def ssh(self):
    return self.telnet  # None: not connected

  def close(self):
    if self.telnet:
      self.telnet.close()
    self.telnet = None

  def run(self, cmd):
    return self.telnet.run(f'( {cmd} ) 2>/dev/null', timeout = 30)[1]

  def read_part(self, part):
    tmp = '/tmp/_yong_backup.tmp'
    if part['size'] is None:
      # output of a command: its size must be known before reading
      self.telnet.check(f"( {part['cmd']} ) > {tmp} 2>/dev/null", timeout = 120)
      dev = tmp
      size = int(self.telnet.check(f'wc -c < {tmp}'))
    else:
      dev = self.run(f"for d in {part['devices']} ; do [ -r $d ] && echo $d && break ; done").strip()
      size = part['size']
    try:
      yield from self.telnet.read_blocks(dev, size)
    finally:
      if dev == tmp and self.telnet:
        self.telnet.run(f'rm -f {tmp}')


def safe_name(name):
  return re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('_.') or 'unknown'


def connect_to_router(gw):
  while True:
    ip = gw.ip_addr
    port = gw.ssh_port
    if port != 22 and not port_open(ip, port):
      port = 22
    print(T(f'连接 SSH {ip}:{port} ...', f'Connect to SSH server {ip}:{port} ...'))
    router = Router(ip, port, gw.login)
    passwords = [ '', 'root' ]
    if gw.passw:
      passwords.insert(0, gw.passw)
    try:
      for attempt in range(len(passwords) + 3):
        if attempt < len(passwords):
          passw = passwords[attempt]
        else:
          passw = input(T(f'请输入 SSH 用户 "{gw.login}" 的密码: ', f'Enter SSH password for user "{gw.login}": '))
        try:
          router.connect(passw)
        except AuthFailed:
          continue
        gw.ssh_port = port
        gw.passw = passw
        print(T('SSH 连接成功', 'SSH connection OK'))
        return router
      die(T('SSH 密码不正确!', 'SSH password is not correct!'))
    except NoConnect as e:
      print(T(f'无法连接 SSH {ip}:{port} ({e})', f'Cannot connect to SSH server {ip}:{port} ({e})'))
    if port_open(ip, 23):
      print(T('telnet 已开放. 建议先用菜单 2 开启 SSH, 备份会快很多.', 'telnet is open. It is better to enable SSH first (menu 2): the backup is much faster.'))
      if input(T('仍然用 telnet 备份 (慢)? [y/N]: ', 'Make the backup via telnet anyway (slow)? [y/N]: ')).strip().lower() in ('y', 'yes'):
        return TelnetRouter(gw)
      sys.exit(1)
    addr = input(T('输入路由器 IP (或 IP:端口), 直接回车退出: ', 'Enter router IP-address (or IP:PORT), empty for exit: ')).strip()
    if not addr:
      sys.exit(1)
    ip, _, new_port = addr.partition(':')
    if new_port and not new_port.isdigit():
      print(T('端口不正确!', 'Incorrect port number!'))
      continue
    gw.ip_addr = ip
    gw.ssh_port = int(new_port) if new_port else 22


def size_str(size):
  return f'{size / 1024 / 1024:.1f} MiB' if size >= 1024 * 1024 else f'{size // 1024} KiB'


CONFIG_PART = {
  'title': 'config "/etc + overlay"',
  'size': None,  # not known before reading
  'file': 'config_etc_overlay.tar.gz',
  'cmd': 'cd / ; d=etc ; [ -d overlay/upper ] && d="etc overlay/upper" ; tar cf - $d | gzip',
  'large': False,
  'skip': '',
}


def dd_cmd(devices, options):
  # read the first existing device node
  return f'for d in {devices} ; do [ -r $d ] && exec dd if=$d {options} ; done'


def get_mtd_list(router):
  text = router.run('cat /proc/mtd')
  parts = [ ]
  for num, size, name in re.findall(r'^mtd(\d+): ([0-9a-fA-F]+) [0-9a-fA-F]+ "(.*)"', text, re.M):
    devices = f'/dev/mtd{num}ro /dev/mtd{num} /dev/mtdblock{num} /dev/mtdblock/{num}'
    parts.append( {
      'title': f'mtd{num} "{name}"',
      'size': int(size, 16),
      'file': f'mtd{num}_{safe_name(name)}.bin',
      'devices': devices,
      'cmd': dd_cmd(devices, 'bs=64k'),
      'large': False,
      'skip': '',
    } )
  return parts


def get_emmc_list(router):
  text = router.run('for d in /sys/class/block/mmcblk* ; do [ -e $d/size ] && '
                    'echo "${d##*/}|$(cat $d/size)|$(cat $d/start)|$(cat $d/device/type)|'
                    '$(sed -n "s/^PARTNAME=//p" $d/uevent)" ; done')
  disks = { }
  for line in text.splitlines():
    dev, size, start, dev_type, label = line.split('|', 4)
    m = re.fullmatch(r'(mmcblk\d+)(?:p(\d+)|(boot\d+|gp\d+))?', dev)
    if not m or not size.isdigit():
      continue  # rpmb and other special devices are not readable
    disk = disks.setdefault(m[1], { 'type': '', 'size': 0, 'hw': [ ], 'parts': [ ] })
    size = int(size) * 512
    if m[2]:
      disk['parts'].append( (int(m[2]), dev, size, int(start or 0), label) )
    elif m[3]:
      disk['hw'].append( (dev, size) )
    else:
      disk['type'] = dev_type
      disk['size'] = size

  parts = [ ]
  def add(dev, size, label = '', suffix = '', options = 'bs=64k'):
    parts.append( {
      'title': dev + suffix + (f' "{label}"' if label else ''),
      'size': size,
      'file': dev + suffix + (f'_{safe_name(label)}' if label else '') + '.bin',
      'devices': f'/dev/{dev} /dev/block/{dev}',
      'cmd': dd_cmd(f'/dev/{dev} /dev/block/{dev}', options),
      'large': size > LARGE_SIZE and label.lower() not in ALWAYS_SAVE,
      'skip': NEVER_SAVE.get(label.lower(), ''),
    } )

  for name, disk in sorted(disks.items()):
    if disk['type'] == 'SD':
      print(T(f'{name} 是 SD 卡, 跳过', f'NOTE: {name} is SD card, skipped'))
      continue
    for dev, size in sorted(disk['hw']):
      add(dev, size)
    if not disk['parts']:
      add(name, disk['size'])
      continue
    # partition table and everything else located before first partition (bootloader on some devices)
    first = min(start for _, _, _, start, _ in disk['parts'])
    if first > 0:
      add(name, first * 512, suffix = '_head', options = f'bs=512 count={first}')
    for _, dev, size, _, label in sorted(disk['parts']):
      add(dev, size, label)
  return parts


def save_partition(router, part, filename):
  # returns MD5 of the saved file
  size = part['size']
  fn_part = filename + '.incomplete'
  md5 = hashlib.md5()
  done = 0
  shown = -1
  start = time.time()
  title = f'  {part["title"]}'
  with open(fn_part, 'wb') as file:
    for data in router.read_part(part):
      file.write(data)
      md5.update(data)
      done += len(data)
      now = time.time()
      if size and now - shown >= 0.5:
        shown = now
        speed = done / max(now - start, 0.1)
        left = int((size - done) / speed)
        print(T(f'\r{title}: {done * 100 // size}%  {speed / 1024 / 1024:.1f} MiB/s  剩余 {left // 60}:{left % 60:02d}   ',
                f'\r{title}: {done * 100 // size}%  {speed / 1024 / 1024:.1f} MiB/s  left {left // 60}:{left % 60:02d}   '), end = '', flush = True)
  if size is None:
    with gzip.open(fn_part) as file:  # raises an exception if the archive is damaged
      if not file.read(1):
        raise IOError(T('归档是空的', 'the archive is empty'))
      while file.read(1024 * 1024):
        pass
    size = done
  print(f'\r{title}: {done} / {size} bytes' + ' ' * 20)
  if done != size:
    raise IOError(T(f'收到 {done} 字节, 应为 {size} 字节', f'received {done} bytes, expected {size} bytes'))
  os.replace(fn_part, filename)
  return md5.hexdigest()


def input_numbers(prompt, count):
  # "1,3,5-7" -> { 1, 3, 5, 6, 7 }
  while True:
    text = input(prompt).strip()
    numbers = set()
    try:
      for item in re.split(r'[,，\s]+', text):
        if item:
          first, _, last = item.partition('-')
          numbers.update(range(int(first), int(last or first) + 1))
      if all(1 <= n <= count for n in numbers):
        return numbers
    except ValueError:
      pass
    print(T('编号不正确, 请重新输入', 'Incorrect number, try again'))


def show_list(parts):
  for i, part in enumerate(parts, 1):
    note = f'  ({part["skip"]})' if part['skip'] else ''
    print(f'  {i:3d} - {part["title"]}: {size_str(part["size"])}{note}')


def choose_parts(parts, select):
  # returns (selected, skipped)
  if select:
    show_list(parts)
    numbers = input_numbers(T('输入要备份的编号, 例如 1,3,5-7 (直接回车取消): ', 'Enter the numbers to back up, e.g. 1,3,5-7 (empty = cancel): '), len(parts))
    chosen = [ part for i, part in enumerate(parts, 1) if i in numbers ]
    if not chosen:
      sys.exit(0)
    return chosen, [ ]
  skipped = [ part for part in parts if part['skip'] ]
  large = [ part for part in parts if part['large'] and not part['skip'] ]
  if large:
    print('')
    print(T('下面的大分区一般是用户数据, 默认不备份:', 'These large partitions usually contain user data and are skipped by default:'))
    show_list(large)
    numbers = input_numbers(T('需要备份哪些? 输入编号, 直接回车 = 都不备份: ', 'Which of them to back up? Enter the numbers, empty = none: '), len(large))
    skipped += [ part for i, part in enumerate(large, 1) if i not in numbers ]
  return [ part for part in parts if part not in skipped ], skipped


def main():
  gw = gateway.Gateway(detect_device = False, detect_ssh = False)
  select = sys.argv[1:] == [ 'select' ]
  router = connect_to_router(gw)

  parts = [ part for part in get_mtd_list(router) + get_emmc_list(router) if part['size'] > 0 ]
  if not parts:
    die(T('没有找到 MTD 或 eMMC 分区!', 'MTD or eMMC partitions not found on this device!'))
  parts, skipped = choose_parts(parts, select)

  total = sum(part['size'] for part in parts)
  os.makedirs(BACKUP_DIR, exist_ok = True)
  if shutil.disk_usage(BACKUP_DIR).free < total + 64 * 1024 * 1024:
    die(T(f'电脑磁盘空间不足! 需要 {size_str(total)}', f'Not enough free disk space! Required: {size_str(total)}'))
  if not select:
    parts.insert(0, CONFIG_PART)

  model = router.run('cat /tmp/sysinfo/model || cat /proc/device-tree/model || cat /proc/sys/kernel/hostname')
  model = model.replace('\0', '').strip()
  out_dir = f'{BACKUP_DIR}/{safe_name(model)}_{time.strftime("%Y%m%d_%H%M%S")}'
  os.makedirs(out_dir)
  print('')
  print(T(f'设备: {model}', f'Device: {model}'))
  print(T(f'共 {len(parts)} 项, {size_str(total)}', f'Items: {len(parts)}, total size: {size_str(total)}'))
  print(T(f'保存到: {os.path.abspath(out_dir)}', f'Backup directory: {os.path.abspath(out_dir)}'))
  print('')

  info = router.run('for f in /proc/mtd /proc/partitions /proc/cmdline /proc/version /etc/openwrt_release ; do '
                    'echo "=== $f" ; cat $f ; echo ; done')
  with open(f'{out_dir}/device_info.txt', 'w', encoding = 'utf-8', newline = '\n') as file:
    file.write(f'=== model\n{model}\n\n{info}')
    file.write('=== saved partitions\n')
    for part in parts:
      file.write(f'{part["file"]}' + (f'  {part["size"]} bytes' if part['size'] else '') + '\n')
    for part in skipped:
      file.write(f'SKIPPED: {part["title"]}\n')

  failed = [ ]
  for part in parts:
    name = part['file']
    try:
      if not router.ssh:
        router.connect(router.passw)
      md5 = save_partition(router, part, f'{out_dir}/{name}')
      with open(f'{out_dir}/mtd_backup.md5', 'a', newline = '\n') as file:
        file.write(f'{md5}  {name}\n')
    except Exception as e:
      print(T(f'\n  出错: {name}: {str(e) or type(e).__name__}', f'\n  ERROR: {name}: {str(e) or type(e).__name__}'))
      failed.append(name)
      router.close()  # use new connection for next partition
  router.close()

  print('')
  if skipped:
    print(T('没有备份: ', 'Skipped: ') + ', '.join(part['title'] for part in skipped))
  if failed:
    die(T('备份不完整! 失败: ', 'Backup is NOT complete! Failed: ') + ', '.join(failed))
  print(T(f'备份完成! {len(parts)} 项已保存到 {os.path.abspath(out_dir)}', f'Completed! {len(parts)} items saved to {os.path.abspath(out_dir)}'))
  print(T('里面有本机独有的无线校准数据和你的密码配置: 请另存一份, 不要发给别人.', 'It contains the unique radio calibration data and your passwords: keep a second copy and do not share it.'))


if __name__ == '__main__':
  sys.stdout.reconfigure(errors = 'replace')
  try:
    main()
  except TelnetError as e:
    die(str(e))
  except KeyboardInterrupt:
    die(T('用户中断, 备份不完整!', 'Interrupted by user. Backup is NOT complete!'))
