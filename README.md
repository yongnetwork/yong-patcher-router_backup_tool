**简体中文** | [繁體中文](README.zh-TW.md) | [English](README.en.md)

![Yongnetwork Patcher](docs/banner.png)

# Yongnetwork Patcher 路由器通用版

开启路由器的 SSH，并把闪存分区完整备份到电脑。适用于已解锁 telnet 或 SSH 的 Linux / OpenWrt 类路由器
（NAND、NOR、eMMC；CPU：ARM、ARM64、MIPS 小端）。操作过程不需要联网。

📖 **图文教程：[路由器刷机前必做：一键开启 SSH、完整备份分区工具](https://www.getpicion.com/archives/9565)**

## 下载

[下载最新版 ZIP](https://github.com/yongnetwork/yong-patcher-router_backup_tool/archive/refs/heads/main.zip)，完整解压后使用。需要 64 位 Windows，已自带 Python。

## 使用说明

详细步骤请看[教程](https://www.getpicion.com/archives/9565)。

1. 电脑连接路由器，双击 `启动run.bat`（英文界面用 `run_en.bat`）。
2. 菜单 1：设置路由器 IP。
3. 菜单 2：开启 SSH。固件自带 SSH 就直接启用，没有则安装 `data/payload_ssh` 里的 dropbear。
4. 菜单 3：完整备份；菜单 4：自选分区备份。文件保存在 `backups` 文件夹。
5. 菜单 5：恢复备份，仅 eMMC 机型。

路由器的 telnet 必须先用对应机型的方法解锁，本工具不负责解锁。

## 测试情况

- 京东云 AX3000 哪吒：开启 SSH 和备份已在真机验证。
- 其他机型按通用方式适配，尚未逐一测试。
- 恢复功能只在模拟磁盘上验证过写入流程，还没有在真机上完整走过，请谨慎使用。

## 备份说明

- `mtd_backup.md5` 是各文件的校验值，`device_info.txt` 是分区信息。
- ART / Factory 分区是本机独有的无线校准数据，丢失后无法找回，请另存一份。
- 备份里有宽带账号、WiFi 密码等配置，不要发给别人。

## 恢复备份

必须先开启 SSH。写入前会核对校验值、是否同一台机器、分区名、大小和位置，写入后读回校验。

- **分区表没变过**：可以单独恢复某个分区，例如京东云的 `plugin`。系统正在使用的分区不能写。
- **刷过其他固件、分区表变了**：只能整机恢复，而且路由器必须从内存启动（用 uboot 加载 initramfs 固件），否则会拒绝执行。
- 恢复中途断电会变砖。

## 移除本工具安装的 dropbear

普通固件：

```sh
/etc/init.d/yongssh stop; /etc/init.d/yongssh disable; rm -rf /etc/yongssh /etc/init.d/yongssh
```

小米原厂固件，执行后重启：

```sh
uci delete firewall.yongssh; uci commit firewall; rm -rf /etc/crontabs/yongssh
```

## 致谢与说明

基于 [XMiR-Patcher](https://github.com/openwrt-xiaomi/xmir-patcher) 修改，原项目代码的权利归原作者所有。

请只在自己拥有或获得授权的路由器上使用。刷机和恢复有变砖风险，由使用者自行承担。

更多教程：[getpicion.com](https://www.getpicion.com)
