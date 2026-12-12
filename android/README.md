# 财神指路 · Android 版

网页版 APP（https://yg0082.github.io/caishen-zhilu/）的 WebView 套壳。
打开即显示网页版，数据每天由管线自动更新，壳本身不用为数据发新版。

纯 Java + 系统框架，零第三方依赖（不用 AndroidX/Kotlin），
一个 Activity + WebView，JS、DOM 存储、返回键、缩放都已开好。

## 构建（两种方式，产物一致）

### A. 本机手动编（当前 3.21 就是这么编的）

本机 Gradle 守护进程在沙箱里跑不起来（Java 回环 TCP 被出口策略拦截），
所以 3.21 用 aapt2 + d8 手工编。需要 JDK 17 + Android SDK（API 34）：

```bash
cd android
BT=~/android-sdk/build-tools/34.0.0
AJ=~/android-sdk/platforms/android-34/android.jar
rm -rf /tmp/cs_build && mkdir -p /tmp/cs_build
# 1. 编资源、链接出未签名包
$BT/aapt2 compile --dir app/src/main/res -o /tmp/cs_build/res.zip
$BT/aapt2 link -o /tmp/cs_build/app-unsigned.apk -I $AJ \
  --manifest app/src/main/AndroidManifest.xml --java /tmp/cs_build/gen /tmp/cs_build/res.zip \
  --auto-add-overlay --rename-manifest-package com.yg0082.caishenzhilu \
  --min-sdk-version 24 --target-sdk-version 34 \
  --version-code 24 --version-name 3.21
# 2. 编 Java、打 dex（d8 要求输出目录已存在，先 mkdir）
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath $AJ -d /tmp/cs_build/classes \
  /tmp/cs_build/gen/com/yg0082/caishenzhilu/R.java \
  app/src/main/java/com/yg0082/caishenzhilu/MainActivity.java \
  app/src/main/java/com/yg0082/caishenzhilu/ApkFileProvider.java
mkdir -p /tmp/cs_build/dex
$BT/d8 --lib $AJ --min-api 24 --output /tmp/cs_build/dex \
  /tmp/cs_build/classes/com/yg0082/caishenzhilu/*.class
(cd /tmp/cs_build/dex && zip -r /tmp/cs_build/app-unsigned.apk classes.dex)
# 3. 对齐、签名（file: 后面必须写绝对路径，写 ~/ 会被当成相对路径）
$BT/zipalign -f -p 4 /tmp/cs_build/app-unsigned.apk /tmp/cs_build/app-aligned.apk
$BT/apksigner sign --ks /home/hatch/workspace/keystores/caishen-zhilu-release.keystore \
  --ks-key-alias caishen \
  --ks-pass file:/home/hatch/workspace/keystores/caishen-zhilu-keystore-password.txt \
  --key-pass file:/home/hatch/workspace/keystores/caishen-zhilu-keystore-password.txt \
  --out /tmp/cs_build/caishen-zhilu-v3.21.apk /tmp/cs_build/app-aligned.apk
# 4. 验
$BT/apksigner verify --verbose --print-certs /tmp/cs_build/caishen-zhilu-v3.21.apk
$BT/aapt dump badging /tmp/cs_build/caishen-zhilu-v3.21.apk | grep -E "package:|application-label|launchable-activity"
```

### B. Gradle 编（正常机器或 GitHub Actions）

```bash
export CAISHEN_KEYSTORE_PATH=~/workspace/keystores/caishen-zhilu-release.keystore
export CAISHEN_KEYSTORE_PASSWORD="$(cat ~/workspace/keystores/caishen-zhilu-keystore-password.txt)"
export CAISHEN_KEY_ALIAS=caishen
export CAISHEN_KEY_PASSWORD="$CAISHEN_KEYSTORE_PASSWORD"
./gradlew assembleRelease
```

产物：`app/build/outputs/apk/release/app-release.apk`，改名后随 Release 发。
仓库根目录的 `.github/workflows/android.yml` 会在 `android/` 有改动时
自动编一个未签名 release 包（artifact），下载后按 A 的第 3–4 步签名即可。

## 签名（固定，勿换）

所有版本都用同一个密钥库签名，否则手机上无法直接覆盖更新：

- 密钥库：`~/workspace/keystores/caishen-zhilu-release.keystore`（PKCS12，别名 `caishen`）
- 密码：同目录 `caishen-zhilu-keystore-password.txt`（只存本地，绝不进仓库、不发聊天）
- 验签：`apksigner verify --verbose --print-certs <apk>`

## 发新版

1. `app/build.gradle` 里 `versionCode` +1、`versionName` 改新号。
2. 按上编 release 包、验签。
3. 把改动推到仓库 `android/`，在 GitHub 建 Release（tag 如 `v3.21`），附上 APK。

## 隐私

本壳不收集任何信息，不登录、不注册；只加载网页版 APP 的地址。
