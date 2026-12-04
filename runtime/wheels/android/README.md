# APK 内置 Spider 依赖

检测器运行时固定随 APK 打包，检测过程中不执行 pip，也不依赖手机临时联网安装包。

新增缺失依赖时：

1. 把与 Chaquopy CPython 3.10 兼容的 `.whl` 放进本目录 `runtime/wheels/android/`。
2. 纯 Python wheel 使用 `py3-none-any`；带 `.so` 的 wheel 必须是 Android arm64 / CPython 3.10 构建，例如 `cp310-cp310-android_24_arm64_v8a`。
3. 执行 `python3 prepare_runtime.py` 后再构建 APK。构建器会自动纳入本目录中所有 wheel；宿主机 wheel 放在上级 `runtime/wheels/`，不会打进 Android 包。
4. 运行 `runtime_selftest` 与 Python 回归，并核验 APK 内资源哈希。

源运行时报“缺依赖”时，按报告中的导入模块名与发行包名定位 wheel；该包及其依赖都需一起放入 Android wheel 目录。原生扩展会检查 ELF 与 arm64 架构，不匹配的 wheel 构建时会报错。