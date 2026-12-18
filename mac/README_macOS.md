# Nota macOS 版本构建与运行指南

本目录已将 `Nota v2.1.1` 的核心运行代码完成 macOS 适配（移除了仅限 Windows 的 API 强依赖，改用 macOS 原生 Cocoa/WKWebView、标准 `~/Library/Application Support/Nota` 数据目录、`fcntl` 单实例锁、macOS Chrome/Edge 导出 PDF 及 PyInstaller `.app` 打包支持）。

> **说明**：由于 macOS `.app` 安装包需要内置 macOS 原生二进制依赖（PyTorch、OpenCV、PyMuPDF、PyObjC 等），最终的 `.app` / `.dmg` 打包必须在 macOS 环境下执行（不能直接在 Windows 上交叉编译）。

## 方式一：在苹果电脑（Mac）上一键打包 `.app` 和 `.dmg`

1. 将整个 `Nota_macOS` 文件夹复制到 Mac 电脑上。
2. 打开 macOS **终端（Terminal）**，进入该目录并运行：
   ```bash
   chmod +x build_macos.sh
   ./build_macos.sh
   ```
3. 等待完成后，在 `dist/` 目录下即可获得：
   - `dist/Nota.app`（可直接拖入「应用程序」）
   - `dist/Nota-v2.1.1-macOS-arm64.dmg`（或 Intel 芯片的 `x86_64.dmg`）

## 方式二：没有 Mac？用 GitHub Actions 云端免费自动打包

1. 将 `Nota_macOS` 文件夹上传到一个新的 GitHub 仓库（公开或私有均可）。
2. 打开仓库的 **Actions** 页面，运行 **Build Nota macOS App** 工作流。
3. 构建完成后，直接在 Artifacts 中下载：
   - `Nota-macOS-AppleSilicon-arm64`（适用于 M1/M2/M3/M4 芯片 Mac 的 `.dmg` 安装包）
   - `Nota-macOS-Intel-x86_64`（适用于 Intel 芯片 Mac 的 `.dmg` 安装包）
   - `Nota-macOS-Preview-AppleSilicon-arm64` / `Nota-macOS-Preview-Intel-x86_64`（真实 macOS 启动后的桌面/窗口截图 `nota_macos_fullscreen.png` 及运行日志 `nota_runtime.log`）

## 方式三：在 Mac 上直接源码运行（无需打包）

在 Mac 上赋予权限后双击 `启动Nota_macOS.command` 即可自动创建虚拟环境并启动桌面端：
```bash
chmod +x 启动Nota_macOS.command
./启动Nota_macOS.command
```

## 首次打开提示“无法验证开发者”的处理

因为未使用 Apple 开发者付费证书公证，首次在 Mac 上打开 `Nota.app` 时，请：
- 在「访达」中**右键点击** `Nota.app` -> 选择 **打开**；或
- 在终端执行：`xattr -cr /Applications/Nota.app`
