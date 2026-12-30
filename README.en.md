[简体中文](README.md) | [繁體中文](README.zh-TW.md) | **English**

![Yongnetwork Patcher](docs/banner.png)

# Yongnetwork Patcher (universal)

Enable SSH on a router and back up all of its flash partitions to your PC. It works with Linux / OpenWrt based routers
that already have telnet or SSH unlocked (NAND, NOR, eMMC; CPU: ARM, ARM64, little-endian MIPS). No internet connection is needed while using it.

📖 **Step-by-step tutorial (in Chinese): [Enable SSH and back up your router before flashing](https://www.getpicion.com/archives/9565)**

## Download

[Download the latest ZIP](https://github.com/yongnetwork/yong-patcher-router_backup_tool/archive/refs/heads/main.zip) and extract all files. 64-bit Windows is required, Python is included.

## Usage

See the [tutorial](https://www.getpicion.com/archives/9565) for detailed steps.

1. Connect the PC to the router and run `run_en.bat` (`启动run.bat` starts the Chinese interface).
2. Menu 1: set the router IP address.
3. Menu 2: enable SSH. The SSH server of the firmware is used if there is one, otherwise dropbear from `data/payload_ssh` is installed.
4. Menu 3: full backup. Menu 4: back up selected partitions. Files are saved to the `backups` folder.
5. Menu 5: restore a backup, eMMC routers only.

This tool does not unlock telnet. Unlock it first with the method for your router model.

## Test status

- JDCloud AX3000 (NeZha): enabling SSH and making backups were tested on a real router.
- Other models are supported in a generic way and have not been tested one by one.
- Restoring was only tested on a simulated disk, not yet from start to finish on a real router. Use it with care.

## About the backup

- `mtd_backup.md5` contains the checksums of the files, `device_info.txt` describes the partitions.
- The ART / Factory partition holds radio calibration data that is unique to your router and cannot be recovered. Keep a second copy.
- The backup contains your broadband account, WiFi passwords and other settings. Do not share it.

## Restoring a backup

SSH must be enabled first. Before writing, the tool checks the checksums, that the backup belongs to the same router, and the name, size and position of every partition. Written data is read back and verified.

- **Partition table unchanged:** single partitions can be restored, for example `plugin` on JDCloud routers. Partitions used by the running system cannot be written.
- **Other firmware was flashed and the partition table changed:** only a full restore is possible, and the router must run from RAM (load an initramfs image with U-Boot). Otherwise the tool refuses to start.
- A power loss during the restore can brick the router.

## Removing the dropbear installed by this tool

Regular firmware:

```sh
/etc/init.d/yongssh stop; /etc/init.d/yongssh disable; rm -rf /etc/yongssh /etc/init.d/yongssh
```

Xiaomi stock firmware, reboot afterwards:

```sh
uci delete firewall.yongssh; uci commit firewall; rm -rf /etc/crontabs/yongssh
```

## Credits and disclaimer

Based on [XMiR-Patcher](https://github.com/openwrt-xiaomi/xmir-patcher). All rights to the original code belong to its authors.

Use this tool only on routers you own or are authorized to manage. Flashing and restoring can brick a router, and you do so at your own risk.

More tutorials: [getpicion.com](https://www.getpicion.com)
