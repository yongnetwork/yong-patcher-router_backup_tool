#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Restore eMMC partitions from a backup made by backup_ssh.py (or by the older "一键备份.bat").
#
# Safety rules:
# - checksums of the backup files are verified before anything is written;
# - the partition table of the backup is compared with the router: number, name, size and position;
# - partitions used by the running system are never written;
# - partitions with the same content are skipped, written data is read back and compared;
# - if the partition table is different, everything is restored at once, and only
#   if the router runs from RAM (initramfs).

import os
import sys
import re
import glob
import gzip
import time
import struct
import hashlib

import xmir_base
import gateway
from router_tool import T, die, TelnetError
from backup_ssh import connect_to_router, TelnetRouter, input_numbers, size_str, BACKUP_DIR, READ_TIMEOUT


LONG_TIMEOUT = 600  # seconds: sync or MD5 of a large partition
CHUNK = 1024 * 1024
STAGED_MAX = 80 * 1024 * 1024  # smaller files are uploaded to RAM and verified before writing
TMP_FILE = '/tmp/_yong_restore.bin'
# mount points which can be unmounted while the system is running
FREE_MOUNTS = ('/opt', '/log', '/mnt/', '/media/', '/tmp/')
BOOT_PARTS = re.compile(r'(0:)?(SBL\d?|MIBIB|BOOTCONFIG\d*|QSEE|TZ|DEVCFG|RPM|CDT|APPSBL|APPSBLENV|DDRCNF|BL2|FIP|U-?BOOT|U-?BOOT-ENV|ART|FACTORY|EEPROM)(_\d)?', re.I)
CALIBRATION = re.compile(r'(0:)?(ART|FACTORY|EEPROM)', re.I)
# some eMMC controllers return this filler instead of data which cannot be read any more
BAD_FILLER = b'UECC' + b'\xcc' * 28


class RestoreError(Exception): pass


# ---------------------------------------------------------------------------
# backup folder

def parse_gpt(head):
  # returns { number: { label, start, size } }, sizes in bytes, start in sectors
  if head[512:520] != b'EFI PART':
    return None
  entries_lba, count, entry_size = struct.unpack('<QII', head[512 + 72 : 512 + 88])
  parts = { }
  for i in range(count):
    entry = head[entries_lba * 512 + i * entry_size :][: entry_size]
    if len(entry) < 128 or entry[:16] == bytes(16):
      continue
    first, last = struct.unpack('<QQ', entry[32:48])
    label = entry[56:128].decode('utf-16-le', 'replace').split('\0')[0]
    parts[i + 1] = { 'label': label, 'start': first, 'size': (last - first + 1) * 512 }
  return parts


class Backup():
  def __init__(self, folder):
    self.folder = folder
    self.sums = { }  # file name -> (algorithm, checksum)
    for name, algo in (('mtd_backup.md5', 'md5'), ('SHA256SUMS.txt', 'sha256')):
      fn = os.path.join(folder, name)
      if os.path.exists(fn):
        with open(fn, encoding = 'utf-8') as file:
          for checksum, file_name in re.findall(r'^([0-9a-f]{32,64}) [ *](.+?)\r?$', file.read(), re.M):
            self.sums[file_name] = (algo, checksum)
    if not self.sums:
      raise RestoreError(T('这个文件夹里没有完整的备份 (缺少校验文件)', 'No complete backup in this folder (checksum file not found)'))
    self.head = None  # file with the partition table
    self.files = { }  # partition number -> file name
    for name in self.sums:
      if name in ('mmcblk0_head.bin', 'gpt_primary.bin'):
        self.head = name
      m = re.fullmatch(r'mmcblk0p(\d+)(?:_.*)?\.(?:bin|img|img\.gz)', name)
      if m:
        self.files[int(m[1])] = name
    if not self.head:
      raise RestoreError(T('备份里没有 eMMC 分区表. 目前只支持恢复 eMMC 机型, 不支持 NAND / NOR (mtd).',
                           'No eMMC partition table in the backup. Only eMMC routers are supported, not NAND / NOR (mtd).'))
    self.verify(self.head)
    with open(self.path(self.head), 'rb') as file:
      self.parts = parse_gpt(file.read())
    if not self.parts:
      raise RestoreError(T('备份里的分区表无法识别 (不是 GPT)', 'The partition table of the backup is not GPT'))

  def path(self, name):
    return os.path.join(self.folder, name)

  def verify(self, name):
    # checksum of the file on the PC; returns True if it contains the filler of unreadable blocks
    algo, checksum = self.sums[name]
    if not os.path.exists(self.path(name)):
      raise RestoreError(T(f'备份缺少文件: {name}', f'File is missing in the backup: {name}'))
    hasher = hashlib.new(algo)
    with open(self.path(name), 'rb') as file:
      for data in iter(lambda: file.read(CHUNK), b''):
        hasher.update(data)
    if hasher.hexdigest() != checksum:
      raise RestoreError(T(f'备份文件已损坏 (校验值不对): {name}', f'The backup file is damaged (wrong checksum): {name}'))

  def read(self, name):
    opener = gzip.open if name.endswith('.gz') else open
    with opener(self.path(name), 'rb') as file:
      for data in iter(lambda: file.read(CHUNK), b''):
        yield data

  def inspect(self, name):
    # returns size and MD5 of the partition data, and True if there is filler of unreadable blocks
    size = 0
    md5 = hashlib.md5()
    bad = False
    for data in self.read(name):
      size += len(data)
      md5.update(data)
      bad = bad or BAD_FILLER in data
    return size, md5.hexdigest(), bad


def choose_backup():
  folders = [ os.path.dirname(fn) for mask in ('mtd_backup.md5', 'SHA256SUMS.txt') for fn in glob.glob(f'{BACKUP_DIR}/*/{mask}') ]
  folders.sort(key = os.path.getmtime, reverse = True)
  if folders:
    print(T('已有的备份 (最新的在最前):', 'Backups (newest first):'))
    for i, folder in enumerate(folders, 1):
      print(f'  {i} - {os.path.basename(folder)}')
  text = input(T('输入编号, 或粘贴备份文件夹的完整路径 (直接回车取消): ', 'Enter the number, or paste the full path of a backup folder (empty = cancel): ')).strip().strip('"')
  if not text:
    sys.exit(0)
  if text.isdigit():
    if not 1 <= int(text) <= len(folders):
      raise RestoreError(T('编号不正确', 'Incorrect number'))
    return Backup(folders[int(text) - 1])
  if not os.path.isdir(text):
    raise RestoreError(T(f'找不到文件夹: {text}', f'Folder not found: {text}'))
  return Backup(text)


# ---------------------------------------------------------------------------
# router

def run_long(router, cmd):
  router.ssh.set_timeout(LONG_TIMEOUT * 1000)
  try:
    return router.run(cmd)
  finally:
    router.ssh.set_timeout(READ_TIMEOUT * 1000)


def push(router, cmd, chunks, size, title):
  # run a command on the router and send data to its stdin
  router.ssh.set_timeout(LONG_TIMEOUT * 1000)
  try:
    channel = router.ssh.open_session()
    channel.execute(f'( {cmd} ) 2>&1')
    done = 0
    shown = 0
    start = time.time()
    for data in chunks:
      for pos in range(0, len(data), 32768):
        piece = data[pos : pos + 32768]
        written = channel.write(piece)[1]
        if written != len(piece):
          raise ConnectionError(f'SSH write error: {written} of {len(piece)}')
      done += len(data)
      if time.time() - shown >= 0.5:
        shown = time.time()
        speed = done / max(shown - start, 0.1)
        left = int((size - done) / speed)
        print(T(f'\r{title}: {done * 100 // size}%  {speed / 1024 / 1024:.1f} MiB/s  剩余 {left // 60}:{left % 60:02d}   ',
                f'\r{title}: {done * 100 // size}%  {speed / 1024 / 1024:.1f} MiB/s  left {left // 60}:{left % 60:02d}   '), end = '', flush = True)
    channel.send_eof()
    out = b''
    while True:
      count, data = channel.read()
      if count <= 0:
        break
      out += data
    channel.close()
    channel.wait_closed()
    code = channel.get_exit_status()
    print(f'\r{title}: 100%' + ' ' * 40)
    if code != 0 or done != size:
      raise RestoreError(T(f'写入失败 (code {code}): ', f'Write failed (code {code}): ') + out.decode('utf-8', 'replace').strip())
  finally:
    router.ssh.set_timeout(READ_TIMEOUT * 1000)


class Device():
  disk = '/dev/mmcblk0'

  def __init__(self, router):
    self.router = router
    self.parts = { }
    self.usage = { }  # partition device -> list of ('mount', path) or ('swap', '')
    self.sectors = 0
    self.load()

  def load(self):
    text = self.router.run(
      'for d in /sys/class/block/* ; do n=${d##*/} ; echo "D|$n|$(cat $d/dev)|$(cat $d/size)|$(cat $d/start)|$(sed -n "s/^PARTNAME=//p" $d/uevent)" ; '
      'for s in $d/slaves/* ; do [ -e $s ] && echo "H|$n|${s##*/}" ; done ; '
      '[ -e $d/loop/backing_file ] && echo "H|$n|$(sed "s/.*\\///" $d/loop/backing_file)" ; done ; '
      'sed "s/^/M /" /proc/self/mountinfo ; sed "s/^/S /" /proc/swaps')
    names = { }   # "179:23" -> "mmcblk0p23"
    lower = { }   # dm-0 / loop0 -> devices below
    used = [ ]
    for line in text.splitlines():
      if line.startswith('D|'):
        _, name, number, size, start, label = line.split('|', 5)
        names[number] = name
        m = re.fullmatch(r'mmcblk0p(\d+)', name)
        if m:
          self.parts[int(m[1])] = { 'label': label, 'start': int(start), 'size': int(size) * 512 }
        elif name == 'mmcblk0':
          self.sectors = int(size)
      elif line.startswith('H|'):
        _, name, below = line.split('|', 2)
        lower.setdefault(name, [ ]).append(below)
      elif line.startswith('M '):
        fields = line.split()
        used.append( (fields[3], ('mount', fields[5].replace('\\040', ' '))) )
      elif line.startswith('S /dev/'):
        used.append( (line.split()[1][5:], ('swap', '')) )
    self.usage = { }
    def mark(name, what, depth = 0):
      self.usage.setdefault(name, [ ]).append(what)
      for below in lower.get(name, [ ]) if depth < 5 else [ ]:
        mark(below, what, depth + 1)
    for name, what in used:
      mark(names.get(name, name), what)

  def users(self, num):
    # a file system on the whole disk also uses all partitions
    return self.usage.get(f'mmcblk0p{num}', [ ]) + self.usage.get('mmcblk0', [ ])

  def blocked(self, num):
    # used by the running system: cannot be released
    return [ path for kind, path in self.users(num) if kind == 'mount' and not (path + '/').startswith(FREE_MOUNTS) ]

  def release(self, num):
    dev = f'mmcblk0p{num}'
    for kind, path in self.users(num):
      if kind == 'swap':
        self.router.run(f'swapoff /dev/{dev}')
      else:
        release_mount(self.router, dev, path)
    self.load()
    if self.users(num):
      raise RestoreError(T(f'{dev} 仍在使用中, 没有写入. 请重启路由器后再试.', f'{dev} is still in use, nothing was written. Reboot the router and try again.'))


def release_mount(router, dev, path):
  # Programs of this partition may be restarted by other services: detach the mount first, so
  # that they cannot be started again, then stop those which are still running.
  print(T(f'  停止使用 {path} 的程序并卸载 ...', f'  Stop the programs using {path} and unmount it ...'))
  run_long(router, f'P="{path}" ; L="" ; for p in /proc/[0-9]* ; do '
                   '{ ls -l $p/exe $p/cwd $p/root $p/fd ; cat $p/maps ; tr "\\0" "\\n" < $p/cmdline | sed "s/^/ /" ; } 2>/dev/null | grep -qE " $P(/|\\$)" && L="$L ${p#/proc/}" ; done ; '
                   'sync ; umount "$P" || umount -l "$P" ; [ -n "$L" ] && kill -9 $L ; sleep 1 ; sync')
  for _ in range(15):
    # this folder exists as long as the file system is alive, even if it is already detached
    if router.run(f'ls -d /sys/fs/*/{dev} ; grep " {path} " /proc/mounts').strip() == '':
      return
    time.sleep(1)
  raise RestoreError(T(f'{path} 无法完全卸载, 没有写入. 请重启路由器后再试.', f'Cannot unmount {path}, nothing was written. Reboot the router and try again.'))


def remote_md5(router, target, start, size):
  # target: block device or file; start: first sector
  if start:
    cmd = f'dd if={target} bs=512 skip={start} count={size // 512}'
  else:
    cmd = f'dd if={target} bs=4096 count={(size + 4095) // 4096} | head -c {size}'
  return run_long(router, f'sync ; echo 3 > /proc/sys/vm/drop_caches ; {cmd} | md5sum').strip()[:32].lower()


def write_target(router, backup, name, target, start, size, md5, title):
  # write one partition and verify it
  write = f'dd of={target} bs=512 seek={start} conv=notrunc' if start else f'dd of={target} bs=64k conv=notrunc'
  free = re.search(r'^MemAvailable:\s*(\d+)', router.run('cat /proc/meminfo'), re.M)
  if size <= STAGED_MAX and free and int(free[1]) * 1024 > size + 48 * 1024 * 1024:
    # a broken connection cannot leave a half-written partition
    try:
      push(router, f'cat > {TMP_FILE}', backup.read(name), size, title)
      if remote_md5(router, TMP_FILE, 0, size) != md5:
        raise RestoreError(T('传到路由器后校验不一致, 没有写入', 'Wrong checksum after the upload, nothing was written'))
      out = run_long(router, f'dd if={TMP_FILE} {write[3:]} >/dev/null && sync && echo WRITE_OK')
      if 'WRITE_OK' not in out:
        raise RestoreError(T('写入失败', 'Write failed'))
    finally:
      if router.ssh:
        router.run(f'rm -f {TMP_FILE}')
  else:
    push(router, f'{write} && sync', backup.read(name), size, title)
  if remote_md5(router, target, start, size) != md5:
    raise RestoreError(T('写入后读回的内容不一致 (闪存可能有坏块)', 'The data read back is different (the flash may be damaged)'))
  print(T(f'{title}: 写入并校验完成', f'{title}: written and verified'))


# ---------------------------------------------------------------------------

def confirm(text):
  if input(text + T(' 确认请输入大写 YES: ', ' Type YES to confirm: ')).strip() != 'YES':
    print(T('已取消, 没有写入.', 'Cancelled, nothing was written.'))
    sys.exit(0)


def check_same_unit(router, backup, device):
  # the radio calibration partition is unique for every router
  for num, part in backup.parts.items():
    if CALIBRATION.fullmatch(part['label']) and num in backup.files:
      backup.verify(backup.files[num])
      size, md5, _ = backup.inspect(backup.files[num])
      if size == part['size'] and remote_md5(router, device.disk, part['start'], size) == md5:
        print(T(f'机器核对: "{part["label"]}" 与备份完全一致, 是同一台路由器.', f'Router check: "{part["label"]}" is identical, this is the same router.'))
        return
  print('')
  print(T('警告: 无法确认这份备份属于这台路由器 (无线校准分区不一致或没有备份)!', 'WARNING: this backup may belong to another router (calibration data is different or missing)!'))
  print(T('写入别的机器的备份会丢失本机的 SN / MAC / 无线校准数据, 甚至变砖.', 'Restoring the backup of another router destroys SN / MAC / calibration data and can brick the router.'))
  confirm(T('仍然继续?', 'Continue anyway?'))


def make_plan(router, backup, device, numbers):
  # verify the files and skip partitions with the same content; writes nothing
  print('')
  print(T('检查备份文件, 并与路由器对比 ...', 'Check the backup files and compare them with the router ...'))
  plan = [ ]
  for num in numbers:
    part = backup.parts[num]
    name = backup.files[num]
    title = f'  p{num} "{part["label"]}"'
    backup.verify(name)
    size, md5, bad = backup.inspect(name)
    if size != part['size']:
      raise RestoreError(T(f'{name}: 大小与分区表不符', f'{name}: the size does not match the partition table'))
    if bad:
      print(T(f'{title}: 注意! 备份时闪存有坏块, 这个文件里有一部分不是真实数据', f'{title}: NOTE! The flash had unreadable blocks, a part of this file is not real data'))
    if remote_md5(router, device.disk, part['start'], size) == md5:
      print(T(f'{title}: 内容相同, 不用写', f'{title}: same content, skipped'))
      continue
    print(T(f'{title}: 需要写入 {size_str(size)}', f'{title}: to be written, {size_str(size)}'))
    plan.append( { 'num': num, 'name': name, 'start': part['start'], 'size': size, 'md5': md5, 'label': part['label'], 'title': title } )
  return plan


def write_plan(router, backup, device, plan):
  print('')
  print(T('写入中, 不要断电, 不要拔网线, 不要关闭窗口!', 'Writing. Do NOT power off, unplug the cable or close this window!'))
  for item in plan:
    try:
      write_target(router, backup, item['name'], device.disk, item['start'], item['size'], item['md5'], item['title'])
    except Exception as e:
      print('')
      print(T(f'{item["title"]} 出错: {str(e) or type(e).__name__}', f'{item["title"]} failed: {str(e) or type(e).__name__}'))
      die(T('恢复没有完成! 不要重启或断电, 请马上重新执行一次菜单 5.', 'The restore is NOT complete! Do not reboot or power off, run menu 5 again right now.'))


def offer_format_storage(router, device):
  # the stock firmware of JDCloud does not format this partition itself
  for num, part in device.parts.items():
    if part['label'] != 'storage' or device.users(num):
      continue
    dev = f'{device.disk}p{num}'
    if 'BLOCK' not in router.run(f'[ -b {dev} ] && echo BLOCK'):
      continue
    # two independent checks: an existing file system must never be offered for formatting
    start = b''.join(router.stream(f'dd if={dev} bs=4096 count=1'))
    if len(start) != 4096 or start[1080:1082] == b'\x53\xef' or 'TYPE=' in router.run(f'blkid {dev}'):
      continue
    tool = router.run('command -v mkfs.ext4').strip()
    if not tool:
      continue
    print('')
    print(T(f'存储盘 "storage" ({size_str(part["size"])}) 没有文件系统, 原厂系统不会自动格式化它.', f'"storage" ({size_str(part["size"])}) has no file system, and the stock firmware does not format it.'))
    if input(T('现在格式化为 ext4? 盘里的内容会清空. 确认请输入大写 YES, 直接回车跳过: ', 'Format it as ext4 now? All its content will be lost. Type YES to confirm, empty = skip: ')).strip() != 'YES':
      continue
    out = run_long(router, f'{tool} -F {dev} >/dev/null 2>&1 </dev/null && sync && echo FORMAT_OK')
    print(T('格式化完成', 'Formatted') if 'FORMAT_OK' in out else T('格式化失败', 'Formatting failed'))


def restore_same_layout(router, backup, device):
  print(T('分区表与备份一致, 可以按分区恢复.', 'The partition table is the same, single partitions can be restored.'))
  numbers = sorted(backup.files)
  print('')
  for num in numbers:
    part = backup.parts[num]
    if device.blocked(num):
      note = T('  (系统正在使用, 不能写)', '  (used by the running system, cannot be written)')
    elif part['label'].lower() == 'swap':
      note = T('  (虚拟内存, 不需要恢复)', '  (virtual memory, not needed)')
    elif part['label'] == 'plugin':
      note = T('  (京东云插件 / 跑豆)', '  (JDCloud plugins)')
    elif BOOT_PARTS.fullmatch(part['label']):
      note = T('  (引导 / 校准, 一般不要动)', '  (boot / calibration, usually leave it alone)')
    else:
      note = ''
    print(f'  {num:3d} - {part["label"]}: {size_str(part["size"])}{note}')
  chosen = input_numbers(T('输入要恢复的编号, 例如 23 (直接回车 = 不恢复分区): ', 'Enter the numbers to restore, e.g. 23 (empty = none): '), max(numbers))
  missing = sorted(chosen - set(numbers))
  if missing:
    raise RestoreError(T(f'备份里没有这些分区: {missing}', f'Not in the backup: {missing}'))
  if chosen:
    plan = make_plan(router, backup, device, sorted(chosen))
    blocked = [ item['label'] for item in plan if device.blocked(item['num']) ]
    if blocked:
      raise RestoreError(T(f'系统正在使用, 不能写入: {", ".join(blocked)}. 没有写入任何内容.\n需要恢复它们时, 请让路由器从内存启动 (initramfs) 后再执行.',
                           f'Used by the running system, cannot be written: {", ".join(blocked)}. Nothing was written.\nTo restore them, boot the router from RAM (initramfs) first.'))
    if plan:
      print('')
      print(T('将要覆盖路由器上的: ', 'The following will be overwritten: ') + ', '.join(f'p{item["num"]} "{item["label"]}"' for item in plan))
      if any(BOOT_PARTS.fullmatch(item['label']) for item in plan):
        print(T('警告: 其中有引导或校准分区, 写入中断会变砖!', 'WARNING: boot or calibration partitions are included, an interrupted write bricks the router!'))
      confirm('')
      for item in plan:
        if device.users(item['num']):
          device.release(item['num'])
      write_plan(router, backup, device, plan)
      print('')
      print(T(f'恢复完成, {len(plan)} 个分区已写入并校验.', f'Done, {len(plan)} partitions were written and verified.'))
    else:
      print(T('选择的分区都和备份相同, 不用恢复.', 'All selected partitions are the same as in the backup.'))
  else:
    plan = [ ]
  offer_format_storage(router, device)
  return bool(plan)


def restore_whole_disk(router, backup, device):
  print(T('路由器现在的分区表与备份不同 (刷过其他固件), 需要整机恢复: 分区表 + 所有分区.',
          'The partition table is different (other firmware was installed): the partition table and all partitions must be restored.'))
  skip = ('swap', 'storage')
  numbers = [ num for num, part in sorted(backup.parts.items()) if part['label'] not in skip ]
  missing = [ backup.parts[num]['label'] for num in numbers if num not in backup.files ]
  required = [ label for label in missing if label not in ('plugin', 'log') ]
  if required:
    raise RestoreError(T(f'备份不完整, 不能整机恢复. 缺少: {", ".join(required)}', f'The backup is not complete, missing: {", ".join(required)}'))
  if missing:
    print(T(f'注意: 备份里没有 {", ".join(missing)}, 这些分区不会恢复.', f'NOTE: {", ".join(missing)} not in the backup, will not be restored.'))
  numbers = [ num for num in numbers if num in backup.files ]
  end = max(part['start'] + part['size'] // 512 for part in backup.parts.values())
  if end > device.sectors:
    raise RestoreError(T('这台路由器的闪存比备份的小, 不能恢复', 'The flash of this router is smaller than in the backup'))
  blocked = sorted({ path for num in device.parts for path in device.blocked(num) })
  if blocked:
    raise RestoreError(T(f'路由器的系统正在从闪存运行 ({", ".join(blocked)}), 现在整机恢复会中途崩溃变砖. 没有写入任何内容.\n'
                         '请先让路由器从内存启动 (用 uboot 加载 initramfs 固件), 开启 SSH 后再执行菜单 5.',
                         f'The system runs from the flash ({", ".join(blocked)}): restoring everything now would crash it and brick the router. Nothing was written.\n'
                         'Boot the router from RAM first (load an initramfs image with uboot), enable SSH and run menu 5 again.'))
  plan = make_plan(router, backup, device, numbers)
  size, md5, _ = backup.inspect(backup.head)
  # partition table last: until then the old one stays valid
  plan.append( { 'num': 0, 'name': backup.head, 'start': 0, 'size': size, 'md5': md5, 'label': 'GPT', 'title': T('  分区表', '  partition table') } )
  print('')
  print(T(f'将要覆盖整个系统: 分区表和 {len(plan) - 1} 个分区, 共 {size_str(sum(item["size"] for item in plan))}.',
          f'The whole system will be overwritten: partition table and {len(plan) - 1} partitions, {size_str(sum(item["size"] for item in plan))}.'))
  print(T('中途断电会变砖, 需要拆机用 TTL 或 9008 救砖!', 'A power loss during the restore bricks the router!'))
  confirm('')
  for num in device.parts:
    if device.users(num):
      device.release(num)
  write_plan(router, backup, device, plan)
  print('')
  print(T('整机恢复完成, 全部校验正确. 重启后进入备份时的系统.', 'Everything was restored and verified. After the reboot the old system will start.'))
  print(T('重启后请再执行一次菜单 5 (编号处直接回车), 按提示格式化 storage.', 'After the reboot run menu 5 once more (empty selection) to format "storage" if it is offered.'))
  return True


def main():
  backup = choose_backup()
  print(T(f'备份: {backup.folder}', f'Backup: {backup.folder}'))
  gw = gateway.Gateway(detect_device = False, detect_ssh = False)
  router = connect_to_router(gw)
  if isinstance(router, TelnetRouter):
    raise RestoreError(T('恢复必须使用 SSH, 请先执行菜单 2.', 'SSH is required for the restore, run menu 2 first.'))
  device = Device(router)
  if not device.parts:
    raise RestoreError(T('这台路由器没有 eMMC 分区. 目前只支持恢复 eMMC 机型.', 'No eMMC partitions on this router. Only eMMC routers are supported.'))
  check_same_unit(router, backup, device)
  if device.parts == backup.parts:
    changed = restore_same_layout(router, backup, device)
  else:
    changed = restore_whole_disk(router, backup, device)
  if changed and input(T('现在重启路由器? [y/N]: ', 'Reboot the router now? [y/N]: ')).strip().lower() in ('y', 'yes'):
    router.run('sync ; (sleep 2 ; reboot) >/dev/null 2>&1 &')
    print(T('路由器正在重启 ...', 'The router is rebooting ...'))
  router.close()


if __name__ == '__main__':
  sys.stdout.reconfigure(errors = 'replace')
  try:
    main()
  except (RestoreError, TelnetError) as e:
    die(str(e))
  except KeyboardInterrupt:
    die(T('用户中断. 如果已经开始写入, 不要重启, 请马上重新执行菜单 5.', 'Interrupted by user. If writing had already started, do not reboot, run menu 5 again right now.'))
