# QAMaster2

一个自己用的小工具：框选屏幕区域截图，交给本地 **LM Studio** 上跑的视觉模型（默认 `qwen3.5-4b`）作答，只处理选择题和简答题，结果自动存档并用一个 HTML 页面查看。

纯本地推理，不联网、不需要任何 API Key，截图和回答都只留在自己电脑上。写它只是为了少几下手动操作，代码量不大，按自己习惯改就行。

## 功能

- 框选截图作答，也可填坐标固定截某块区域
- 输出固定格式：`【题型】【答案】【解析】`
- 快捷键可改，可切「仅本应用 / 系统全局」
- 同一张图重复作答 1~5 次，便于对照
- 每次截图 + 回答存到 `log/日期/记录ID/`，并自动重建 `log/index.html`

## 运行

需要 Python 3.10+、一个装好模型的 LM Studio（默认服务地址 `http://127.0.0.1:1234`）。

```bat
pip install -r requirements.txt
python main.py
```

或者双击 `run.bat`（若存在 `..\.venv` 会优先用它）。

## 配置

首次保存设置时会在程序目录生成 `config.json`：

```json
{
  "capture_hotkey": "`",
  "repeat_hotkey": "f2",
  "hotkey_scope": "app",
  "repeat_count": 1,
  "log_dir": "log",
  "model": ""
}
```

`model` 留空表示用默认模型。环境变量可覆盖：`QM2_LMSTUDIO_URL`、`QM2_MODEL`、`QM2_LOG_DIR`。

## 自检

```bat
python test_lmstudio.py
```

用程序自己画的测试图跑四道题（选择题、简答题、空白图、重复作答），不会截取真实屏幕。

链路自检（不弹窗）：

```bat
python main.py --selftest
```

输出 `SELFTEST_OK` 表示截图 → 回答 → 写记录 → 生成 HTML 正常。

## 说明

- 个人自用工具，不保证通用性，也不打算做成产品。
- 只支持 Windows（依赖全局热键、DPI 感知和 `msyh.ttc` 字体）。
- 模型 OCR 偶尔会吞空格或轻微脑补，关键结论请自己核对。
- 仓库里不含任何真实截图或题目数据；`log/`、`config.json`、`__pycache__` 已在 `.gitignore` 中排除。

## License

MIT
