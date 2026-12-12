# Windows 用户 PATH 验证

验证日期：2026-12-12（Asia/Shanghai）

把现有 `uv.exe` 所在的 `%USERPROFILE%\.local\bin` 添加到 Windows 用户 PATH，并保留原有条目和可展开的变量引用。重新读取用户 PATH 后，通过 CMD 验证 `where uv` 和 `uv --version`，确认版本为 0.12.5。

从项目根目录运行 `uv --no-cache run --no-sync python -`，确认解释器使用项目 `.venv`，现有 `deepagents` 依赖可以导入。

```text
INFO uv_path_verification uv selected the project .venv and imported deepagents 0.7.46
```
