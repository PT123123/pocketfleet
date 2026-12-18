
## 下发通道实测（2026-10-30）

局域网 F-Droid 仓库（`obtainapk/lanrepo`，`lanpub` 管理）已经能直接下发当前构建，不需要重编：

- 服务在跑：`:8080` 监听 `0.0.0.0`，`GET /index.xml` 返回 200、50,192 字节、18 个 `<application>`；`GET /dev.androidfleet.console_6.apk` 返回 200、89,968 字节，落盘 sha256 `2dee574e…79c0a`。
- 索引条目自证：`PocketFleet` / `dev.androidfleet.console` / `version 0.4.1` / `versioncode 6` / `size 89968` / 同一条 sha256 —— 与 `android/app/build/outputs/apk/debug/app-debug.apk` 逐字节一致（同一 sha 前缀 `2dee574ec21431b1c247`）。
- 新鲜度：`android/app/src`、`worker` 下没有任何文件比那份构建产物更新；只有 `pc/gui.py`（电脑端，未提交）更新，它不进 APK。所以「仓库里那份是不是当前代码编出来的」答案是肯定的，没有 bump versionCode 重新 `lanpub add` 的必要。
- 顺手纠正一处过期产物：`dist/pocketfleet-debug.apk` 之前是 09:24 的旧快照（64,944 字节、sha `cfb54557…`），与手机实际装到的那份不是同一个二进制；已用构建产物覆盖并重新生成旁边的 `.sha256`（现 89,968 字节、`2dee574e…`）。

GitHub Releases 那条通道仍停在 `PocketFleet 0.2.1`（pre-release，2026-10-24），仓库最新提交是 `f2b3a76`。要把 0.4.1 也发到 Releases 需要另外点头，本轮没有动。
