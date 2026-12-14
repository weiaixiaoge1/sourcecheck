# 源体检（SourceCheck）

[English](README.en.md)

Android 影视源（TVBox / 影视仓 Spider）体检工具：导入 `.py` 源文件，在应用内联网运行各接口，输出结构化的可用性判定与报告。

- 包名：`com.yg.sourcecheck`
- 当前版本：2.6.7（versionCode 42）
- 平台：Android 8.0+（API 26），arm64-v8a

## 功能

- **导入源**：单选、多选 `.py` 文件，或导入整个源文件夹；`.json` / `.txt` 作为配套文件按原名保存。
- **联网体检**：逐源调用 `init` / `homeContent` / `categoryContent` / `searchContent` / `detailContent` / `playerContent` 等接口，记录每一步的真实响应与失败原因。
- **六态判定**：可用 / 部分可用 / 待验证 / 环境异常 / 需配置 / 疑似失效，并附 `reason_code` 与可读的下一步建议。
- **媒体探测**：可选的限量 HTTP 探测；开启深度验证时额外取一个 HLS 首分片并做 Android MediaPlayer 解码冒烟（每次静音、最多 8 秒）。
- **报告导出**：导出 JSON 报告与原生错误日志；报告不写入媒体 URL 和请求头值。
- **批量队列**：整批复用 worker 或每源独立 worker，超时自动回收后继续。

## 证据口径

工具严格区分不同层级的证据，避免把「接口返回」当成「能播放」：

| 观测 | 含义 |
| --- | --- |
| 接口调用成功 | 只说明该接口返回了结构合法的数据 |
| 媒体 HTTP 有效 | 只说明拿到了有效响应体（如 206/200） |
| HLS 分片有效 | 只说明首个分片可下载，不代表全部分片可播 |
| 解码冒烟通过 | 说明 MediaPlayer 有推进或渲染帧，仍不代表完整观看通过 |

`media_decoding_verified` 默认恒为 `false`，只有在深度验证真正取得渲染证据时才记录。403 仅在播放阶段出现时归类为「媒体访问受限」，不推断为源失效。

## 架构

```
android/src/com/yg/sourcecheck/   Java：UI、导入、批量队列、worker 生命周期、媒体冒烟
android/src/main/assets/python/   Python：spider_check.py，在 Chaquopy 进程内执行源
tests/                            Python + 纯 Java 回归测试
runtime/wheels/                   Android/CPython 3.10 依赖轮子
verification-2.6.7/               该版本的构建与验收材料
```

运行时：Chaquopy 17.2.0 + CPython 3.10。源代码在独立的 `:spider_worker` 进程中加载，超时由父进程回收。

## 构建

需要 JDK、Android SDK（build-tools 含 `aapt` / `dx` / `zipalign` / `apksigner`）与 Python 3。

```sh
./build_apk.sh
```

`build_apk.sh` 会调用 `prepare_runtime.py` 重新生成 Chaquopy 运行时资产。该脚本依赖 Chaquopy 17.2.0 的官方制品（`chaquopy_java` jar、`bootstrap.imy`、`stdlib.zip`、arm64 目标包等），需按脚本内 `ART` 路径自行准备；仓库内已包含依赖轮子。CI 使用运行时缓存时仍会把当前 Python 检测器重新打包，并校验 APK 内代码与源码一致。

签名：仓库不含发布用 keystore。脚本首次运行会生成新的自签名证书，用于本地安装；它与本项目历史发布的证书不同，因此不能覆盖安装到已装旧签名的设备上。

## 测试

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
sh tests/run_java_tests.sh
```

当前基线：Python 120 项、Java 4263 条断言。构建前还会校验版本一致；APK 验收会核对包内 Python checker 与当前源码一致。

## 发版

平时推送到 `main` 只跑回归测试。需要出包时先同步修改 Manifest、界面和 Python checker 的版本号，再打相同版本标签；CI 会校验版本一致、要求原发布签名密钥，然后构建并自动创建 Release：

```sh
git tag v2.6.7 && git push origin v2.6.7
```

CI Release 使用 GitHub Secrets 中的发布 keystore 签名，可覆盖安装同签名历史版本。没有正确的发布 keystore Secret 时构建会失败，不会悄悄回退到临时证书。发布前检查 tag、Manifest、界面版本与 Python checker 必须完全一致。

## 免责声明

本项目是**检测工具**，不内置任何影视源、片源或站点凭证。请仅对自己拥有或获得授权的内容源使用；使用者的行为与后果由使用者自行承担。
