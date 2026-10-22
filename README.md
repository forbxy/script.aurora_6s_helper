# 极光 6S / 4 Pro 助手

适用于腾讯极光 **6S（A4112）** 和 **4 Pro（A4111）**，支持 CoreELEC **NG 21.x / NO 22.x**，兼容 RTL8852 和 AP6275P 无线版本。

## 功能介绍

- **硬件修复**：修复 Wi-Fi、蓝牙和灯条，支持恢复修复前的配置；NO 支持芝杜 V12 遥控器输入修复，并跳过插件自带 DTB 引起的 30 秒开机等待，蓝牙开机初始化失败时自动重试一次。
- **6S / 4 Pro RTL8852 待机唤醒（NG / NO）**：初始化后和每次待机前，自动选取当前已配对且受支持的蓝牙遥控器（已连接优先，最多 10 只），新增或取消配对无需重做硬件修复，唤醒后自动恢复蓝牙；可选择待机前关闭有线网卡、醒后恢复。RC173 排除在动态名单外，保留原有电源键唤醒；其他加入名单的遥控器可能由方向键等唤醒，不保证仅电源键。
- **灯光控制**：调节颜色、亮度和呼吸速度，支持常亮、呼吸、关闭，可分别设置日常与播放时的灯效，开机自动应用。
- **安装 Android / CE 双系统**：将外置盘上的 CE、插件和设置迁入 eMMC，自选 Android 用户数据容量，其余可分配空间用于 CE。
- **移除内置 CE**：移除 eMMC 中的 CE，将其空间归还 Android。
- **修复双系统启动/布局**：处理已支持的启动异常和 Android OTA 后的布局问题，符合条件时恢复 OTA 目标系统启动。
- **eMMC 备份与还原**：手动完整备份 eMMC，支持在原机校验并还原备份。
- **eMMC 健康度**：查看芯片型号、容量、寿命估计和备用块状态。
- **启动第一屏**：预览和更换开机 Logo，支持 PNG、JPG、BMP 图片，也可恢复内置原厂第一屏。
- **导入安卓蓝牙配对**：在 4 Pro / 6S 上读取原厂安卓 11 保存的 BLE、经典蓝牙或双模配对，将选中的认证导入 CE；自动覆盖 CE 对应设备的认证，保留 CE 独有配对和覆盖前备份。

安装、移除双系统会重置 Android 应用和用户数据，且不会自动备份。相关写盘操作请从外置 CE 发起，并按界面提示操作；插件作者不对刷双系统造成的损失负责。

## 导入安卓蓝牙配对

1. 在安卓中完成遥控器或其他蓝牙设备的配对，正常关机后进入 CE。
2. 打开助手，选择 **导入安卓蓝牙配对**，等待读取完成。
3. 选择要导入的设备，默认全选。确认选择后会自动覆盖 CE 对应设备的认证，无需逐项处理冲突。
4. 导入完成后按提示重启系统，再轻按设备按键唤醒并测试连接。

4 Pro / 6S 在 NG 21.x / NO 22.x 下使用同一入口，自动识别安卓 11 加密版与非加密版固件的 data 格式。加密版支持已知的元数据加密和 fscrypt v2 格式，按系统选择 TEE 读取方式，并在读取后恢复原进程和目录；非加密版直接读取，不需要元数据密钥或 TEE 会话。两种格式均通过用户态 ext4 工具读取 data，支持带 casefold 特性的文件系统，不依赖 CE 内核的 CONFIG_UNICODE，也不改写安卓分区。缺少长期密钥、不完整或无法识别的配对会跳过并说明原因。

设备使用固定身份地址且未保存 IRK 时，仍可导入已有的长期密钥；Android PID 记录中全零的可选 IRK 不会作为无效配对处理。无法导入的记录也会显示设备名称和具体原因，且不会默认选中。

导入时蓝牙连接可能短暂断开；已有配置一致时会直接跳过，无需重启蓝牙。覆盖前备份保存在 `/storage/.cache/aurora-android-bluetooth/backups`。认证导入可以独立使用，不需要自动回连服务；语音、音频和厂商专有功能仍需 CE 侧支持。

4 Pro AP6275P 的安卓与 CE 蓝牙主机地址不一致时，助手会核对博通 PCI ID、唯一的 UART 蓝牙控制器及正在运行的初始化程序。支持的配置会显示两个地址，确认后备份并保存地址对齐配置，随所选配对一起导入，重启系统后生效。原 CE 地址下的配对记录会保留；仅在 CE 配对的设备可能需要重新配对。需要撤销时，在助手主菜单选择“恢复导入前的 CE 蓝牙地址”，恢复配置后重启。该功能不修改安卓分区，不改写芯片永久存储；其他芯片、多个适配器或无法核实的初始化配置仍会停止导入。

导入失败时，提示框显示失败阶段及文件错误编号、缺失路径等信息；Kodi 日志中搜索 `[Aurora6S][BluetoothImport]` 可查看读取、TEE 恢复、地址核对、写入和回滚记录。日志不记录配对密钥、解密内容或完整系统命令参数。主机地址不一致时会列出安卓与 CE 地址，需确认适配器与初始化配置后再处理。

## 构建与发布安装包

本地执行 `python3 build_package.py`，安装包生成在 `dist/`。

发布时先修改 `addon.xml` 版本并提交，再创建、推送同版本的 `v` 标签，例如：

```sh
git tag -a v1.10.3 -m "Release v1.10.3"
git push origin master v1.10.3
```

推送标签后，GitHub Actions 自动校验版本、运行测试、构建安装包并创建 Release，附带 ZIP 和 `.sha256` 校验文件。标签与插件版本不一致时停止发布。重新运行工作流会更新同名附件。

本地可执行 `python3 .github/scripts/prepare_release.py v1.10.3` 检查并生成相同的发布文件；加 `--check` 仅校验版本。

## 源码与素材来源

| 组件 | 源码来源 |
| --- | --- |
| RTL8852BE Wi-Fi 驱动及内存模块（`8852be.ko`、`rtkm.ko`） | [CoreELEC/RTL8852BE-aml](https://github.com/CoreELEC/RTL8852BE-aml/tree/5da5adca92ac38a6c3a782147d45e48da577dce3) |
| TCA6507 灯条驱动（`leds-tca6507.ko`） | [CoreELEC/linux-amlogic — leds-tca6507.c](https://github.com/CoreELEC/linux-amlogic/blob/50c8e8154c5aba3c7cd8438d04dd5fdd51733e41/drivers/leds/leds-tca6507.c) |
| Realtek 蓝牙配置（`rtl8852bs_config`） | 基于 [CoreELEC/rtkbt-firmware-aml](https://github.com/CoreELEC/rtkbt-firmware-aml) 的配置进行修复 |
| AP6275P / BCM43752 Wi-Fi（NG/NO 系统自带博通驱动，插件不附带模块） | [CoreELEC/ap6xxx-aml](https://github.com/CoreELEC/ap6xxx-aml/tree/f0130717e2cdfc0d339a10e5b430ef15ee6b0c29) |

插件打包的 NG 驱动模块编译自上述固定提交。蓝牙使用 CoreELEC 自带的驱动和启动服务，RTL8852 使用插件提供的修复配置，AP6275P 使用系统博通固件。

| 组件或参考 | 来源 |
| --- | --- |
| eMMC 分区工具 ampart | [7Ji/ampart](https://github.com/7Ji/ampart/tree/1539ff2f6fa73ef78dfde3ac585fb9c93244e85e)，使用上游 v1.4.1 的 aarch64 静态可执行文件，GPL-3.0 |
| eMMC 安装流程参考 | [AM9 Pro 开源安装器](https://github.com/dangerouslaser/ugoos-am9-pro-coreelec-emmc/blob/581ca4f7a441461b957d814cc9beb1a1cca6cfe5/ce-emmc-install.sh)，本插件后端由本项目 `CE_android/tools` 研究流程整理 |
| Android 动态分区与 OTA 快照格式 | AOSP Android 11：[liblp](https://android.googlesource.com/platform/system/core/+/refs/heads/android11-release/fs_mgr/liblp/include/liblp/metadata_format.h)、[libsnapshot](https://android.googlesource.com/platform/system/core/+/refs/heads/android11-release/fs_mgr/libsnapshot/snapshot.proto)，用于本项目解析实现的格式参考 |
| Amlogic Logo 资源格式参考 | [AM9 Pro aml-logo-tool](https://github.com/dangerouslaser/ugoos-am9-pro-coreelec-emmc/blob/main/img-tools/aml-logo-tool.py) |
| 图片处理 | [Pillow](https://github.com/python-pillow/Pillow)，使用 CE 系统提供的库 |
| 原厂第一屏素材 | 从极光 6S 原厂 Logo 分区提取，详见 [素材说明](resources/logo/README.md) |

ampart 的可执行文件、源码、构建文件、许可证和来源记录随插件一并提供，源码位于 `resources/emmc/vendor/ampart`


## 开源许可

插件原创代码采用 **GPL-2.0-or-later**（GPL 第 2 版或更新版本），见 [授权声明](NOTICE) 和 [许可证全文](LICENSE)。可按许可证使用、修改和再分发；分发修改版时须保留相关声明，并按 GPL 提供对应源码。

ampart、驱动、设备树和原厂 Logo 等第三方组件保留各自许可与权利，不统一重新授权；详见 [第三方说明](THIRD_PARTY_NOTICES.md)。
