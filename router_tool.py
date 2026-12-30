#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Universal router tool: enable SSH offline through telnet, then make a backup.
# 1. the SSH server of the stock firmware is used if there is one;
# 2. otherwise a static dropbear for the CPU of the router is installed (data/payload_ssh).
# Files are sent through the telnet session or LAN: neither the router nor the PC needs internet.
#
# Usage: router_tool.py ssh | backup | select

import os
import sys
import re
import gzip
import time
import base64
import socket
import hashlib
import threading
import subprocess
import http.server

import xmir_base
import telnetlib
from telnetlib import IAC, DO, DONT, WILL, WONT, SB, SE, NAWS
import gateway


EN = os.environ.get('PATCHER_LANG', '').lower() == 'en'  # set by run_en.bat

def T(zh, en):
  return en if EN else zh


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PAYLOAD_DIR = os.path.join(BASE_DIR, 'data', 'payload_ssh')

END_RE = re.compile(rb'__END_(\d+)_')

# OpenWrt busybox shell accepts at most 512 characters per input line: longer lines are cut
LINE_MAX = [ 400, 200 ]


class TelnetError(Exception): pass


def printf_chunks(data, budget):
  # split data into printf format strings (inside single quotes) of at most ~budget characters;
  # printable bytes are sent as is, the others as octal escapes \NNN
  chunks = [ ]
  cur = [ ]
  length = 0
  for i, b in enumerate(data):
    if 32 <= b < 127 and b not in b"'\\%" and not (b == 45 and not cur):  # '-' must not start a format
      s = chr(b)
    elif i + 1 < len(data) and 48 <= data[i + 1] <= 57:  # next character is a digit: full 3-digit escape
      s = '\\%03o' % b
    else:
      s = '\\%o' % b
    if length + len(s) > budget:
      chunks.append( (''.join(cur), i) )
      cur = [ ]
      length = 0
      if s == '-':
        s = '\\055'
    cur.append(s)
    length += len(s)
  if cur:
    chunks.append( (''.join(cur), len(data)) )
  return chunks


def die(msg):
  print('')
  print(T('错误: ', 'ERROR: ') + msg)
  print('')
  sys.exit(1)


def port_open(ip, port, timeout = 2):
  try:
    socket.create_connection((ip, port), timeout = timeout).close()
    return True
  except Exception:
    return False


class Telnet():
  tn = None

  def __init__(self, ip, login = 'root', passwords = ('',)):
    self.ip = ip
    self.passw = None  # None: telnet did not ask for a password
    print(T(f'连接 telnet {ip}:23 ...', f'Connect to telnet {ip}:23 ...'))
    self._open()
    tries = [ p for i, p in enumerate(passwords) if p not in passwords[:i] ]
    for attempt in range(len(tries) + 3):
      if attempt:
        self._open()  # new connection for every attempt: login may drop the old one
      ask = attempt >= len(tries)
      if self._login(login, None if ask else tries[attempt]):
        break
    else:
      raise TelnetError(T('telnet 密码不正确', 'Wrong telnet password'))
    self.has_base64 = self.run('echo SGVsbG8= | base64 -d 2>/dev/null')[1] == 'Hello'
    self.conv = None
    print(T('telnet 登录成功', 'telnet login OK'))

  def _open(self):
    try:
      self.tn.close()
    except Exception:
      pass
    self.tn = telnetlib.Telnet()
    self.tn.set_option_negotiation_callback(self._negotiate)
    try:
      self.tn.open(self.ip, 23, timeout = 5)
    except Exception as e:
      raise TelnetError(T(f'无法连接 telnet {self.ip}:23 ({e})', f'Cannot connect to telnet {self.ip}:23 ({e})'))

  def _negotiate(self, sock, cmd, opt):
    # same answers as telnetlib by default, but accept NAWS: wide terminal = long lines are not wrapped
    if cmd == DO and opt == NAWS:
      sock.sendall(IAC + WILL + NAWS)
      sock.sendall(IAC + SB + NAWS + b'\x03\xE8\x00\x32' + IAC + SE)  # 1000 x 50
    elif cmd in (DO, DONT):
      sock.sendall(IAC + WONT + opt)
    elif cmd in (WILL, WONT):
      sock.sendall(IAC + DONT + opt)

  def _login(self, login, passw):
    # returns False if the password is wrong; passw = None: ask user
    pats = [ re.compile(rb'(?i)(?:login|user ?name):\s*$'), re.compile(rb'(?i)password:\s*$'), re.compile(rb'[#$>]\s*$') ]
    passw_sent = False
    try:
      for _ in range(6):
        idx, _, data = self.tn.expect(pats, timeout = 6 if passw_sent else 4)
        if idx == 0:
          if passw_sent:
            return False
          self.tn.write(login.encode() + b'\n')
        elif idx == 1:
          if passw_sent:
            return False
          if passw is None:
            passw = input(T(f'请输入 telnet 用户 "{login}" 的密码: ', f'Enter telnet password for user "{login}": '))
          self.tn.write(passw.encode() + b'\n')
          passw_sent = True
        else:
          if passw_sent and re.search(rb'(?i)incorrect|denied|fail', data):
            return False
          break  # shell prompt (or no prompt was recognized: check it below)
      # unsolicited window size too, in case the server did not ask for it
      self.tn.sock.sendall(IAC + SB + NAWS + b'\x03\xE8\x00\x32' + IAC + SE)
    except (EOFError, OSError):
      if passw_sent:
        return False
      raise TelnetError(T('telnet 连接被路由器断开', 'telnet connection closed by the router'))
    try:
      code, out = self.run('echo ok', timeout = 5)
    except TelnetError:
      raise TelnetError(T('telnet 登录失败 (没有得到命令行)', 'telnet login failed (no shell prompt)'))
    if out != 'ok':
      raise TelnetError(T('telnet 登录失败 (命令行无响应)', 'telnet login failed (shell does not respond)'))
    if passw_sent:
      self.passw = passw
    return True

  def run(self, cmd, timeout = 10):
    # returns (exit code, output); quotes split the markers so the echoed command line does not match
    line = f'echo "__B""EG__"; {cmd}; echo "__E""ND_$?_"\n'
    try:
      self.tn.write(line.encode('latin1'))
      idx, m, data = self.tn.expect([ END_RE ], timeout)
    except Exception as e:
      raise TelnetError(T(f'telnet 连接中断 ({e})', f'telnet connection lost ({e})'))
    if idx < 0:
      raise TelnetError(T(f'命令超时: {cmd[:80]}', f'Command timeout: {cmd[:80]}'))
    pos = data.rfind(b'__BEG__')
    out = data[pos + 7 : m.start()] if pos >= 0 else b''
    out = out.replace(b'\r\n', b'\n').replace(b'\r', b'')
    out = out[1:] if out.startswith(b'\n') else out
    out = out[:-1] if out.endswith(b'\n') else out
    return int(m.group(1)), out.decode('utf-8', 'replace')

  def check(self, cmd, timeout = 10):
    code, out = self.run(cmd, timeout)
    if code != 0:
      raise TelnetError(T(f'命令失败 (code {code}): {cmd[:80]}\n{out}', f'Command failed (code {code}): {cmd[:80]}\n{out}'))
    return out

  def md5(self, fn_remote, timeout = 30):
    out = self.run(f"md5sum '{fn_remote}' 2>/dev/null", timeout)[1].strip()
    return out[:32].lower() if re.match(r'[0-9a-fA-F]{32}\s', out) else None

  def resync(self):
    # Ctrl+C stops a hanging command and drops an unfinished input line (e.g. open quote)
    for timeout in (5, 10, 20):
      try:
        self.tn.write(b'\x03')
        time.sleep(0.5)
        self.tn.write(b'\x03\n')
        time.sleep(0.5)
        self.tn.read_very_eager()
      except Exception as e:
        raise TelnetError(T(f'telnet 连接中断 ({e})', f'telnet connection lost ({e})'))
      try:
        if self.run('echo ok', timeout = timeout)[1] == 'ok':
          return
      except TelnetError:
        pass
    raise TelnetError(T('telnet 命令行无响应', 'telnet shell does not respond'))

  def upload(self, fn_local, fn_remote):
    with open(fn_local, 'rb') as file:
      data = file.read()
    return self.upload_data(data, fn_remote, os.path.basename(fn_local))

  def upload_data(self, data, fn_remote, name, use_http = True):
    md5 = hashlib.md5(data).hexdigest()
    if not use_http or not self._upload_http(data, fn_remote, md5):
      for line_max in LINE_MAX:
        try:
          self._upload_telnet(data, fn_remote, name, line_max)
          break
        except TelnetError as e:
          print('')
          if line_max == LINE_MAX[-1]:
            raise
          print(T(f'  传输出错 ({e}), 改用更短的行重试 ...', f'  Transfer error ({e}), retry with shorter lines ...'))
          self.resync()
    if self.md5(fn_remote) != md5:
      raise TelnetError(T(f'上传后 MD5 不一致: {fn_remote}', f'MD5 mismatch after upload: {fn_remote}'))
    print(T(f'  上传完成, MD5 校验正确: {md5}', f'  Upload complete, MD5 OK: {md5}'))
    return md5

  def _upload_http(self, data, fn_remote, md5):
    # fast way: router downloads the file from a temporary HTTP server on this PC (LAN only)
    if self.run('command -v wget')[0] != 0:
      return False
    try:
      sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      sock.connect((self.ip, 23))
      pc_ip = sock.getsockname()[0]
      sock.close()
      class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
          self.send_response(200)
          self.send_header('Content-Type', 'application/octet-stream')
          self.send_header('Content-Length', str(len(data)))
          self.end_headers()
          self.wfile.write(data)
        def log_message(self, *args):
          pass
      server = http.server.HTTPServer((pc_ip, 0), Handler)
    except Exception:
      return False
    url = f'http://{pc_ip}:{server.server_address[1]}/file'
    threading.Thread(target = server.serve_forever, daemon = True).start()
    print(T(f'  通过局域网 HTTP 传输 ({url}) ...', f'  Transfer via LAN HTTP ({url}) ...'))
    print(T('  (如果弹出 Windows 防火墙提示, 请点 "允许访问")', '  (if a Windows Firewall prompt appears, click "Allow access")'))
    try:
      code = self.run(f"rm -f '{fn_remote}' ; wget -q -T 10 -O '{fn_remote}' '{url}' 2>&1", timeout = 40)[0]
    except TelnetError:
      code = -1
      self.resync()
    finally:
      server.shutdown()
      server.server_close()
    if code == 0 and self.md5(fn_remote) == md5:
      return True
    self.run(f"rm -f '{fn_remote}'")
    print(T('  HTTP 传输失败, 改用 telnet 传输 (较慢) ...', '  HTTP transfer failed, use telnet transfer (slower) ...'))
    return False

  def _upload_telnet(self, data, fn_remote, name, line_max):
    tmp = '/tmp/_upload.part'
    self.check(f"rm -f '{tmp}' '{fn_remote}'")
    unpack = 'cat'
    if len(data) > 2000 and self.run('echo test | gzip | gzip -d 2>/dev/null')[1] == 'test':
      data = gzip.compress(data, 9)  # about half of the size
      unpack = 'gzip -d'
    # room for the command around the data and the markers added by run()
    budget = line_max - len(f'echo "__B""EG__"; printf \'\' >> {tmp}; echo "__E""ND_$?_"') - 8
    if self.has_base64:
      size = budget // 4 * 4
      payload = base64.b64encode(data).decode('ascii')
      chunks = [ (payload[i : i + size], len(data) * min(i + size, len(payload)) // len(payload)) for i in range(0, len(payload), size) ]
      make = lambda chunk: f"echo -n '{chunk}' >> {tmp}"
      finish = f"base64 -d < {tmp} | {unpack} > '{fn_remote}' && rm -f {tmp}"
    else:
      chunks = printf_chunks(data, budget)
      make = lambda chunk: f"printf '{chunk}' >> {tmp}"
      finish = f"{unpack} < {tmp} > '{fn_remote}' && rm -f {tmp}"
    percent = -1
    for chunk, done in chunks:
      self.check(make(chunk))
      if done * 100 // len(data) != percent:
        percent = done * 100 // len(data)
        print(T(f'\r  上传 {name}: {percent}% ', f'\r  Upload {name}: {percent}% '), end = '', flush = True)
    print('')
    self.check(finish, timeout = 30)

  def _detect_conv(self):
    if self.has_base64:
      self.conv = ('base64', lambda text: base64.b64decode(''.join(text.split())))
    elif self.run('echo -n A | hexdump -v -e \'64/1 "%02x" "\\n"\'')[1].strip() == '41':
      self.conv = ('hexdump -v -e \'64/1 "%02x" "\\n"\'', lambda text: bytes.fromhex(''.join(text.split())))
    elif self.run('echo -n A | od -v -b')[1].split()[1:2] == [ '101' ]:
      # busybox od: "offset byte byte ..." in octal
      self.conv = ('od -v -b', lambda text: bytes(int(x, 8) for line in text.splitlines() for x in line.split()[1:]))
    else:
      raise TelnetError(T('路由器上没有 base64 / hexdump / od, 无法通过 telnet 备份', 'No base64 / hexdump / od on the router, cannot make a backup via telnet'))

  def read_blocks(self, fn_remote, size):
    # yields the first <size> bytes of a remote file or device
    if not self.conv:
      self._detect_conv()
    conv, decode = self.conv
    bs, count = 4096, 12  # 48 KiB per command
    done = 0
    while done < size:
      out = self.check(f"dd if='{fn_remote}' bs={bs} skip={done // bs} count={count} 2>/dev/null | {conv}", timeout = 60)
      chunk = decode(out)[: size - done]
      if len(chunk) != min(bs * count, size - done):
        raise TelnetError(T(f'读取不完整: {fn_remote}', f'Incomplete read: {fn_remote}'))
      done += len(chunk)
      yield chunk

  def close(self):
    try:
      self.tn.write(b'exit\n')
      self.tn.close()
    except Exception:
      pass


def get_gw():
  return gateway.Gateway(detect_device = False, detect_ssh = False)


def telnet_passwords(gw):
  passwords = [ '', 'root' ]
  if gw.passw is not None:
    passwords.insert(0, gw.passw)
  try:
    # stock Xiaomi firmware: default telnet password is derived from the serial number
    sn = gw.get_init_info(timeout = 3).get('id')
    if sn:
      passwords.append(gw.get_xqpassword(sn))
  except Exception:
    pass  # not Xiaomi
  return passwords


def open_telnet(gw):
  ip = gw.ip_addr
  if not port_open(ip, 23):
    raise TelnetError(T(f'{ip} 的 SSH 和 telnet 都没有开放. 请检查 IP 和网线, 或先用对应机型的方法解锁 telnet.',
                        f'Neither SSH nor telnet is open on {ip}. Check the IP and the cable, or unlock telnet first with the method for your model.'))
  t = Telnet(ip, gw.login, telnet_passwords(gw))
  if t.passw is not None:
    gw.passw = t.passw
  return t


def check_ssh_login(gw, port):
  # returns the working password or None
  from backup_ssh import Router, AuthFailed, NoConnect
  passwords = [ '', 'root' ]
  if gw.passw:
    passwords.insert(0, gw.passw)
  for passw in passwords:
    router = Router(gw.ip_addr, port, gw.login)
    try:
      router.connect(passw)
      router.close()
      return passw
    except (AuthFailed, NoConnect):
      pass
  return None


def wait_port(ip, port, seconds):
  end = time.time() + seconds
  while time.time() < end:
    if port_open(ip, port):
      return True
    time.sleep(1)
  return False


# ---------------------------------------------------------------------------

def is_xiaomi(t):
  return t.run('[ -d /usr/share/xiaoqiang ] || command -v bdata >/dev/null')[0] == 0


def start_stock_ssh(t):
  # SSH server of the firmware: returns its port, or None
  if t.run('[ -x /etc/init.d/dropbear ] && { [ -x /usr/sbin/dropbear ] || command -v dropbear >/dev/null; }')[0] == 0:
    name = 'dropbear'
  elif t.run('[ -x /etc/init.d/sshd ] && [ -x /usr/sbin/sshd ]')[0] == 0:
    name = 'sshd'
  else:
    return None
  print(T(f'固件自带 SSH 服务 ({name}), 直接启用 ...', f'The firmware has its own SSH server ({name}), enable it ...'))
  init = f'/etc/init.d/{name}'
  port = 22
  if name == 'dropbear':
    conf = 'dropbear.@dropbear[0]'
    if t.run(f'uci -q get {conf} >/dev/null')[0] == 0:
      t.run('[ -f /etc/config/dropbear.bak ] || cp -p /etc/config/dropbear /etc/config/dropbear.bak')
      off = ('0', 'off', 'no', 'false', 'disabled')
      # enable: OpenWrt, jdc_enable: JDCloud
      for opt, value in (('enable', '1'), ('jdc_enable', '1'), ('PasswordAuth', 'on'), ('RootPasswordAuth', 'on'), ('RootLogin', 'on')):
        if t.run(f'uci -q get {conf}.{opt}')[1].strip().lower() in off:
          t.run(f'uci set {conf}.{opt}={value}')
      t.run('uci commit dropbear')
      value = t.run(f'uci -q get {conf}.Port')[1].split()
      port = int(value[0]) if value and value[0].isdigit() else 22
    # JDCloud: init script also requires this file
    t.run(f'grep -q /etc/jdc_dropbear {init} && touch /etc/jdc_dropbear')
    if is_xiaomi(t):
      t.run('nvram set ssh_en=1; nvram commit')
      t.run(f"sed -i 's/release/XXXXXX/g' {init}")  # SSH is blocked on the "release" channel
  t.run(f'{init} enable 2>&1', timeout = 30)
  print(t.run(f'{init} restart 2>&1', timeout = 60)[1])
  if wait_port(t.ip, port, 20):  # host key generation can be slow
    return port
  print(T('自带的 SSH 服务没有启动.', 'The SSH server of the firmware did not start.'))
  return None


def static_binaries(t):
  # static dropbear binaries that may run on this CPU, best first
  cpu = t.run('uname -m')[1].strip().lower()
  if cpu in ('aarch64', 'arm64'):
    names = [ 'arm64' ]
  elif cpu.startswith('armv7') or cpu.startswith('armv8'):
    names = [ 'armv7a', 'armv5' ]
  elif cpu.startswith('arm'):
    names = [ 'armv5' ]
  elif cpu.startswith('mips'):
    # "uname -m" does not show the byte order: read it from an ELF header (1: little, 2: big endian)
    little = t.run('[ "$(dd if=/proc/self/exe bs=1 skip=5 count=1 2>/dev/null)" = "$(printf \'\\001\')" ]')[0] == 0
    names = [ 'mips' ] if little else [ ]
  else:
    names = [ ]
  return cpu, [ os.path.join(PAYLOAD_DIR, f'dropbearmulti_{name}') for name in names ]


def install_static_ssh(t, port = 22, persist = True):
  # static dropbear + own host keys in a separate folder; nothing of the firmware is replaced
  cpu, files = static_binaries(t)
  if not files:
    raise TelnetError(T(f'没有适合这个 CPU ({cpu}) 的 SSH 程序. 可以直接用菜单 3 备份 (会自动改用 telnet, 较慢).',
                        f'No SSH server for this CPU ({cpu}). Use menu 3: the backup will be made via telnet (slower).'))
  print(T(f'安装 dropbear 静态版, CPU: {cpu} (无需联网) ...', f'Install static dropbear, CPU: {cpu} (no internet needed) ...'))
  tmp = '/tmp/yongssh'
  t.check(f'mkdir -p {tmp}')
  for fn in files:
    if not os.path.exists(fn):
      raise TelnetError(T(f'缺少文件: {fn}', f'File not found: {fn}'))
    md5 = t.upload(fn, f'{tmp}/dropbearmulti')
    out = t.run(f'chmod 755 {tmp}/dropbearmulti; {tmp}/dropbearmulti dropbear -V 2>&1')[1]
    if 'Dropbear v' in out:
      break
    print(T(f'  不能运行: {out}', f'  Cannot run: {out}'))
  else:
    t.run(f'rm -rf {tmp}')
    raise TelnetError(T('SSH 程序不能在这个路由器上运行', 'The SSH server cannot run on this router'))

  # permanent folder: only a few folders survive a reboot on Xiaomi stock firmware
  xiaomi = is_xiaomi(t)
  folder = tmp
  autostart = False
  if persist and t.run('[ -f /etc/rc.common ]')[0] == 0:
    dest = '/etc/crontabs/yongssh' if xiaomi else '/etc/yongssh'
    t.run(f'mkdir -p {dest} && cp {tmp}/dropbearmulti {dest}/ && chmod 755 {dest}/dropbearmulti', timeout = 30)
    if t.md5(f'{dest}/dropbearmulti') == md5:
      folder = dest
      t.run(f'rm -rf {tmp}')
    else:
      t.run(f'rm -rf {dest}')
      print(T('  闪存空间不足或只读, 只能临时运行.', '  Flash is full or read-only, SSH will run only until reboot.'))

  keys = ''
  for kind in ('ed25519', 'ecdsa'):
    key = f'{folder}/{kind}_key'
    t.run(f'[ -s {key} ] || {folder}/dropbearmulti dropbearkey -t {kind} -f {key} >/dev/null 2>&1', timeout = 60)
    keys += f' -r {key}'
  # dropbear refuses users whose shell is not in /etc/shells
  t.run("s=$(sed -n 's/^root:.*://p' /etc/passwd | head -n 1); [ -z \"$s\" ] || grep -qx \"$s\" /etc/shells 2>/dev/null || echo \"$s\" >> /etc/shells")
  start = f'{folder}/start.sh'
  script = ('#!/bin/sh\n'
            f'pid={tmp}.pid\n'
            '[ -f $pid ] && kill -0 $(cat $pid) 2>/dev/null && exit 0\n'
            f'{folder}/dropbearmulti dropbear -B -p {port} -P $pid{keys}\n')
  t.upload_data(script.encode(), start, 'start.sh', use_http = False)
  t.check(f'chmod 755 {start}')
  if folder != tmp:
    if xiaomi:
      t.check(f"uci set firewall.yongssh=include; uci set firewall.yongssh.type=script; uci set firewall.yongssh.path={start}; uci set firewall.yongssh.enabled=1; uci commit firewall")
      autostart = True
    else:
      init = f'#!/bin/sh /etc/rc.common\nSTART=95\nstart() {{\n  {start}\n}}\nstop() {{\n  kill $(cat {tmp}.pid) 2>/dev/null\n}}\n'
      t.upload_data(init.encode(), '/etc/init.d/yongssh', 'init.d/yongssh', use_http = False)
      autostart = t.run('chmod 755 /etc/init.d/yongssh; /etc/init.d/yongssh enable; ls /etc/rc.d/S*yongssh >/dev/null 2>&1')[0] == 0
  print(t.run(f'{start} 2>&1', timeout = 30)[1])
  if not wait_port(t.ip, port, 10):
    raise TelnetError(T(f'SSH 端口 {port} 没有开放, 请在 telnet 中执行 logread | grep -i dropbear 查看原因',
                        f'SSH port {port} is still closed, run "logread | grep -i dropbear" in telnet to see why'))
  if not autostart:
    print(T('注意: SSH 只能临时使用, 路由器重启后需要重新执行菜单 2.', 'NOTE: SSH works only until the router is rebooted, then run menu 2 again.'))
  return port


def set_root_password(t):
  # telnet without login prompt, but the root password is unknown or locked
  print(T('SSH 已开启, 但不知道 root 的密码.', 'SSH is enabled, but the root password is unknown.'))
  passw = input(T('输入一个新的 root 密码 (字母和数字, 直接回车 = 不修改): ', 'Enter a new root password (letters and digits, empty = do not change): ')).strip()
  if not passw:
    return None
  if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', passw):
    print(T('密码只能用字母、数字和 . _ -', 'Only letters, digits and . _ - are allowed'))
    return None
  t.run(f"(echo '{passw}'; sleep 1; echo '{passw}') | passwd root 2>&1", timeout = 15)
  return passw


def show_ssh(gw, port, passw):
  gw.ssh_port = port
  gw.passw = passw
  opt = '' if port == 22 else f'-p {port} '
  print('')
  print(T(f'SSH 已开启: ssh {opt}{gw.login}@{gw.ip_addr}  (密码: {passw or "无"})', f'SSH enabled: ssh {opt}{gw.login}@{gw.ip_addr}  (password: {passw or "none"})'))
  print(T('如果提示 "no matching host key type", 请加上参数 -o HostKeyAlgorithms=ssh-rsa', 'If it says "no matching host key type", add -o HostKeyAlgorithms=ssh-rsa'))


def enable_ssh(gw):
  ip = gw.ip_addr
  for port in sorted({ 22, gw.ssh_port }):
    if port_open(ip, port):
      print(T(f'{ip} 的 SSH (端口 {port}) 已经开启.', f'SSH (port {port}) is already enabled on {ip}.'))
      passw = check_ssh_login(gw, port)
      if passw is not None:
        show_ssh(gw, port, passw)
      else:
        print(T('备份时请输入 root 密码.', 'Enter the root password when making the backup.'))
      return
  t = open_telnet(gw)
  try:
    port = start_stock_ssh(t) or install_static_ssh(t)
    passw = check_ssh_login(gw, port)
    if passw is None and t.passw is None:
      gw.passw = set_root_password(t)
      passw = check_ssh_login(gw, port)
  finally:
    t.close()
  if passw is None:
    gw.ssh_port = port
    print(T('SSH 端口已开放, 但密码登录没有成功, 备份时请手动输入 root 密码.', 'The SSH port is open, but the password login failed. Enter the root password when making the backup.'))
  else:
    show_ssh(gw, port, passw)


def backup(gw, select = False):
  subprocess.run([ sys.executable, 'backup_ssh.py' ] + ([ 'select' ] if select else [ ]))


def main():
  os.chdir(BASE_DIR)
  sys.stdout.reconfigure(errors = 'replace')
  action = sys.argv[1] if len(sys.argv) > 1 else ''
  actions = { 'ssh': enable_ssh, 'backup': backup, 'select': lambda gw: backup(gw, True) }
  if action not in actions:
    die(T('用法: router_tool.py ssh | backup | select', 'Usage: router_tool.py ssh | backup | select'))
  try:
    actions[action](get_gw())
  except TelnetError as e:
    die(str(e))
  except KeyboardInterrupt:
    die(T('用户中断', 'Interrupted by user'))


if __name__ == '__main__':
  main()
