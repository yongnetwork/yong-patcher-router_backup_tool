[简体中文](README.md) | **繁體中文** | [English](README.en.md)

![Yongnetwork Patcher](docs/banner.png)

# Yongnetwork Patcher 路由器通用版

開啟路由器的 SSH，並把快閃記憶體分割區完整備份到電腦。適用於已解鎖 telnet 或 SSH 的 Linux / OpenWrt 類路由器
（NAND、NOR、eMMC；CPU：ARM、ARM64、MIPS 小端序）。操作過程不需要連上網際網路。

📖 **圖文教學（簡體中文）：[路由器刷機前必做：一鍵開啟 SSH、完整備份分割區工具](https://www.getpicion.com/archives/9565)**

## 下載

[下載最新版 ZIP](https://github.com/yongnetwork/yong-patcher-router_backup_tool/archive/refs/heads/main.zip)，完整解壓縮後使用。需要 64 位元 Windows，已內建 Python。

## 使用說明

詳細步驟請看[教學](https://www.getpicion.com/archives/9565)。

1. 電腦連接路由器，按兩下 `启动run.bat`（介面為簡體中文；英文介面請用 `run_en.bat`）。
2. 選單 1：設定路由器 IP。
3. 選單 2：開啟 SSH。韌體內建 SSH 就直接啟用，沒有則安裝 `data/payload_ssh` 裡的 dropbear。
4. 選單 3：完整備份；選單 4：自選分割區備份。檔案儲存在 `backups` 資料夾。
5. 選單 5：還原備份，僅限 eMMC 機型。

路由器的 telnet 必須先用對應機型的方法解鎖，本工具不負責解鎖。

## 測試情況

- 京東雲 AX3000 哪吒：開啟 SSH 和備份已在實機驗證。
- 其他機型以通用方式支援，尚未逐一測試。
- 還原功能只在模擬磁碟上驗證過寫入流程，還沒有在實機上完整走過，請謹慎使用。

## 備份說明

- `mtd_backup.md5` 是各檔案的校驗值，`device_info.txt` 是分割區資訊。
- ART / Factory 分割區是本機獨有的無線校準資料，遺失後無法找回，請另存一份。
- 備份裡有寬頻帳號、WiFi 密碼等設定，不要傳給別人。

## 還原備份

必須先開啟 SSH。寫入前會核對校驗值、是否為同一台機器、分割區名稱、大小和位置，寫入後會讀回校驗。

- **分割表沒有變過**：可以單獨還原某個分割區，例如京東雲的 `plugin`。系統正在使用的分割區不能寫入。
- **刷過其他韌體、分割表變了**：只能整機還原，而且路由器必須從記憶體開機（用 uboot 載入 initramfs 韌體），否則會拒絕執行。
- 還原中途斷電會變磚。

## 移除本工具安裝的 dropbear

一般韌體：

```sh
/etc/init.d/yongssh stop; /etc/init.d/yongssh disable; rm -rf /etc/yongssh /etc/init.d/yongssh
```

小米原廠韌體，執行後重新開機：

```sh
uci delete firewall.yongssh; uci commit firewall; rm -rf /etc/crontabs/yongssh
```

## 致謝與說明

基於 [XMiR-Patcher](https://github.com/openwrt-xiaomi/xmir-patcher) 修改，原專案程式碼的權利歸原作者所有。

請只在自己擁有或獲得授權的路由器上使用。刷機和還原有變磚風險，由使用者自行承擔。

更多教學：[getpicion.com](https://www.getpicion.com)
