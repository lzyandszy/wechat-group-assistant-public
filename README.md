# 群聊助手

Windows 桌面应用。指定群聊和昵称后，群友可以在消息开头 @ 该昵称，让助手用所选模型自动作答。支持 OpenAI Chat Completions 兼容接口、自动获取模型列表，以及按接口加密保存密钥。

## 试用

从 [Releases](../../releases) 下载 Windows x64 ZIP，解压整个文件夹，打开 XiaoqAssistant.exe。试用包自带 Python 运行环境。详细步骤见 [试用说明](试用说明.md)。

群聊收发依赖 Windows 微信提供的桌面控件。试用包的模型请求和群聊流程通过了本机模拟测试，实际收发取决于微信版本和窗口状态。

## 构建与测试

需要 Windows x64、CPython 3.12 和 .NET Framework 4.8。在仓库根目录运行以下命令。

```powershell
py -3.12 -m pip install --target .wechat-listener -r requirements.txt
py -3.12 -B -X utf8 -m unittest -v test_group_assistant
py -3.12 -B -X utf8 build_preview.py
```

构建产物在 dist 目录。

## 依赖

微信桌面适配使用 [wx4py 0.2.1](https://github.com/claw-codes/wx4py)。该依赖的许可标注为 AGPL-3.0-or-later。试用包包含它的 Python 源文件和许可证，以及其他随包分发的依赖许可文件。
