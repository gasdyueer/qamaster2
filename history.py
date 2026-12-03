"""截图与回答的本地记录。

目录结构：
    log/
    ├── index.html                  # 汇总页面，双击即可用浏览器查看
    └── 2026-10-23/
        └── 2026-10-23_143012_9f3c/
            ├── shot.png            # 原始截图
            └── meta.json           # 问题、每次回答、耗时、模型
"""

import datetime
import html
import json
import os
import uuid

MAX_INDEX_RECORDS = 300


class History:
    def __init__(self, root: str, model: str):
        self.root = os.path.abspath(root)
        self.model = model
        os.makedirs(self.root, exist_ok=True)
        self.index_path = os.path.join(self.root, "index.html")

    # --- 写入 ---
    def start_record(self, image, note: str = "") -> dict:
        """保存一张截图，返回记录句柄（folder + meta）。"""
        now = datetime.datetime.now()
        rid = now.strftime("%Y-%m-%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
        folder = os.path.join(self.root, now.strftime("%Y-%m-%d"), rid)
        os.makedirs(folder, exist_ok=True)

        image.save(os.path.join(folder, "shot.png"))
        meta = {
            "id": rid,
            "created": now.isoformat(timespec="seconds"),
            "model": self.model,
            "image": "shot.png",
            "image_size": list(image.size),
            "note": note,
            "attempts": [],
        }
        self._write_meta(folder, meta)
        return {"folder": folder, "meta": meta}

    def append_attempt(
        self,
        record: dict,
        *,
        answer: str,
        elapsed: float,
        question: str,
        temperature: float,
        error: str = None,
    ) -> dict:
        """追加一次回答（含失败情况），并刷新 index.html。"""
        meta = record["meta"]
        attempt = {
            "n": len(meta["attempts"]) + 1,
            "at": datetime.datetime.now().isoformat(timespec="seconds"),
            "question": question,
            "answer": answer,
            "elapsed": round(elapsed, 2),
            "temperature": temperature,
            "error": error,
        }
        meta["attempts"].append(attempt)
        self._write_meta(record["folder"], meta)
        self.rebuild_index()
        return attempt

    @staticmethod
    def _write_meta(folder: str, meta: dict) -> None:
        path = os.path.join(folder, "meta.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    # --- 索引页 ---
    def _collect(self):
        records = []
        for day in sorted(os.listdir(self.root)):
            day_dir = os.path.join(self.root, day)
            if day.startswith(".") or not os.path.isdir(day_dir) or day == "__pycache__":
                continue
            for rid in os.listdir(day_dir):
                folder = os.path.join(day_dir, rid)
                meta_path = os.path.join(folder, "meta.json")
                if not os.path.isfile(meta_path):
                    continue
                try:
                    with open(meta_path, "r", encoding="utf-8") as fh:
                        meta = json.load(fh)
                except Exception:
                    continue
                records.append((meta.get("created", ""), meta, folder))
        records.sort(key=lambda item: item[0], reverse=True)
        return records[:MAX_INDEX_RECORDS]

    def rebuild_index(self) -> str:
        """重新生成 index.html，返回文件路径。"""
        records = self._collect()
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cards = []
        for _, meta, folder in records:
            rel = os.path.relpath(folder, self.root).replace(os.sep, "/")
            attempts = meta.get("attempts", [])
            blocks = []
            for attempt in attempts:
                error = attempt.get("error")
                body = html.escape(attempt.get("answer") or "")
                cls = "answer err" if error else "answer"
                if error and not body:
                    body = html.escape(str(error))
                blocks.append(
                    '<div class="attempt">'
                    f'<div class="meta">第 {attempt.get("n")} 次 · '
                    f'{float(attempt.get("elapsed") or 0):.1f}s · '
                    f'temp {attempt.get("temperature")} · {html.escape(attempt.get("at", ""))}</div>'
                    f'<div class="q">问：{html.escape(attempt.get("question", ""))}</div>'
                    f'<pre class="{cls}">{body}</pre>'
                    "</div>"
                )
            attempts_html = "".join(blocks) or '<p class="no-attempt">尚无回答</p>'
            cards.append(
                '<article class="card">'
                f'<div class="card-head">'
                f'<a href="{rel}/shot.png" target="_blank">'
                f'<img src="{rel}/shot.png" alt="截图" loading="lazy"></a>'
                f'<div class="info"><div class="time">{html.escape(meta.get("created", ""))}</div>'
                f'<div class="badges"><span>{html.escape(meta.get("model", ""))}</span>'
                f'<span>{len(attempts)} 次回答</span>'
                f'<span>{meta.get("image_size", ["?", "?"])[0]}×{meta.get("image_size", ["?", "?"])[1]}</span></div>'
                f'<div class="path">{html.escape(rel)}/</div></div></div>'
                f'<div class="attempts">{attempts_html}</div>'
                "</article>"
            )

        body = "".join(cards) or '<p class="empty">还没有记录。截图并让模型回答后，这里会自动出现。</p>'
        page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QAMaster2 答题记录</title>
<style>
:root {{ color-scheme: light; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 24px; background: #f4f5f7; color: #1f2328;
       font-family: system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; }}
header {{ display: flex; align-items: baseline; gap: 16px; flex-wrap: wrap; margin-bottom: 18px; }}
h1 {{ font-size: 20px; margin: 0; }}
.stats {{ color: #57606a; font-size: 13px; }}
button {{ border: 1px solid #d0d7de; background: #fff; border-radius: 6px;
         padding: 4px 10px; font-size: 13px; cursor: pointer; }}
button:hover {{ background: #f6f8fa; }}
.card {{ background: #fff; border: 1px solid #d8dee4; border-radius: 10px;
        padding: 14px; margin-bottom: 16px; }}
.card-head {{ display: flex; gap: 14px; align-items: flex-start; }}
.card-head img {{ width: 220px; max-height: 160px; object-fit: contain;
                 border: 1px solid #eaeef2; border-radius: 6px; background: #fafbfc; }}
.info {{ font-size: 13px; color: #57606a; }}
.info .time {{ font-size: 15px; color: #1f2328; font-weight: 600; margin-bottom: 6px; }}
.badges span {{ display: inline-block; background: #eff2f5; border-radius: 999px;
                padding: 1px 9px; margin: 0 6px 6px 0; }}
.path {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; color: #8c959f; }}
.attempts {{ margin-top: 12px; border-top: 1px dashed #e4e8ed; padding-top: 10px; }}
.attempt + .attempt {{ margin-top: 12px; }}
.meta {{ font-size: 12px; color: #8c959f; margin-bottom: 4px; }}
.q {{ font-size: 13px; color: #57606a; margin-bottom: 6px; word-break: break-word; }}
.answer {{ margin: 0; padding: 10px 12px; background: #fbfcfd; border: 1px solid #eaeef2;
          border-radius: 8px; white-space: pre-wrap; word-break: break-word;
          font-family: ui-monospace, Consolas, "Microsoft YaHei", monospace; font-size: 13px; line-height: 1.6; }}
.answer.err {{ background: #fff5f5; border-color: #ffcdd2; color: #b42318; }}
.empty, .no-attempt {{ color: #8c959f; font-size: 14px; }}
footer {{ margin-top: 24px; color: #8c959f; font-size: 12px; }}
</style>
</head>
<body>
<header>
  <h1>QAMaster2 · 答题记录</h1>
  <span class="stats">共 {len(records)} 条（最多显示最近 {MAX_INDEX_RECORDS} 条） · 更新于 {now}</span>
  <button onclick="location.reload()">刷新</button>
</header>
{body}
<footer>图片与回答均保存在本机：{html.escape(self.root)}<br>每次 AI 回答后本页面自动重建，刷新即可看到新记录。</footer>
</body>
</html>
"""
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(page)
        os.replace(tmp, self.index_path)
        return self.index_path
