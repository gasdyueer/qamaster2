"""用户设置：热键、日志目录等，持久化到程序目录 config.json。"""

import json
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULTS = {
    "capture_hotkey": "`",      # 截图框选
    "repeat_hotkey": "f2",      # 重新回答
    "hotkey_scope": "app",      # app = 仅 QAMaster2 前台时生效；global = 系统全局
    "repeat_count": 1,          # 点一次重答，连续回答几次
    "log_dir": "log",           # 相对程序目录
    "model": "",                # LM Studio 模型 id；空 = 用 QM2_MODEL 或内置默认
}


def load() -> dict:
    """读取配置；文件缺失或损坏时用默认值。"""
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return cfg


def save(cfg: dict) -> None:
    """原子写入 config.json。"""
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def log_root(cfg: dict) -> str:
    """记录目录绝对路径（环境变量 QM2_LOG_DIR 优先，便于测试隔离）。"""
    env = os.environ.get("QM2_LOG_DIR")
    raw = env or cfg.get("log_dir") or "log"
    if not os.path.isabs(raw):
        raw = os.path.join(APP_DIR, raw)
    return os.path.abspath(raw)
