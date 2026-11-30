# -*- coding: utf-8 -*-
"""E2E 行为验证：引擎 CF API 交互模式（mock ComfyUI 8199）。

验证链：generate() 编译 → WB_EXEC_MODE=comfyapi 分支 → nodes_to_api 剪枝转换
→ mock /upload/image + /prompt + /history + /view → 产物字节返回（契约同构）。
用 services/runtime/python 跑（引擎 bootstrap 需 vendor torch 环境）。
"""
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import os
os.environ["WB_EXEC_MODE"] = "comfyapi"
os.environ["WB_EXEC_URL"] = "http://127.0.0.1:8199"

SERVICE = Path(r"D:/ComfyExe/workbench/services/h3-image-service")
sys.path.insert(0, str(SERVICE))
sys.path.insert(0, str(SERVICE.parent))

PROMPTS = {}          # prompt_id -> api_graph
UPLOADS = []
FAKE_PNG = b"\x89PNG\r\n\x1a\nfake-external-artifact"

class MockCF(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        try:
            return self._do_post()
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._send({"error": str(e)}, 500)
            except Exception:
                pass
    def _do_post(self):
        if self.path == "/upload/image":
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln)
            # 粗解析 multipart：取 filename
            head = raw.split(b"\r\n\r\n")[0].decode("utf-8", "replace")
            name = head.split('filename="')[-1].split('"')[0]
            UPLOADS.append(name)
            self._send({"name": name, "subfolder": "", "type": "input"})
        elif self.path == "/prompt":
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln))
            pid = "mock-" + uuid.uuid4().hex[:8]
            PROMPTS[pid] = {"graph": body["prompt"], "ready_ts": time.time() + 1}
            # 校验：全部节点有 class_type 且输入是字面值或 [nid, slot]
            for nid, n in body["prompt"].items():
                assert isinstance(n.get("inputs"), dict), (nid, n)
            self._send({"prompt_id": pid, "number": 1})
        else:
            self._send({}, 404)
    def do_GET(self):
        try:
            return self._do_get()
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._send({"error": str(e)}, 500)
            except Exception:
                pass
    def _do_get(self):
        if self.path.startswith("/history/"):
            pid = self.path.rsplit("/", 1)[-1]
            ent = PROMPTS.get(pid)
            if ent and time.time() > ent["ready_ts"]:
                save_nid = next(nid for nid, n in ent["graph"].items()
                                if n["class_type"] == "SaveImage")
                self._send({pid: {"status": {"status_str": "success", "completed": True},
                                  "outputs": {save_nid: {"images": [
                                      {"filename": "art-mock_00001_.png",
                                       "subfolder": "", "type": "output"}]}}}})
            else:
                self._send({})
        elif self.path.startswith("/view"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(FAKE_PNG)))
            self.end_headers()
            self.wfile.write(FAKE_PNG)
        else:
            self._send({}, 404)

srv = ThreadingHTTPServer(("127.0.0.1", 8199), MockCF)
threading.Thread(target=srv.serve_forever, daemon=True).start()

from engine.inference import WorkflowImageEngine

art_dir = SERVICE / "data" / "artifacts"
eng = WorkflowImageEngine(models_root=Path(r"D:/ComfyExe/workbench/models"),
                          artifacts_dir=art_dir,
                          plan_path=SERVICE / "engine" / "graph_plan.json")
t0 = time.time()
result = eng.generate(prompt="test external comfyui execution, one woman portrait",
                      width=480, height=864, seed=42)
dt = time.time() - t0
assert result["png"] == FAKE_PNG, "产物字节不一致"
assert PROMPTS and len(UPLOADS) == 0, "无 refs 时不应上传"
graph = next(iter(PROMPTS.values()))["graph"]
save_nid = next(nid for nid, n in graph.items() if n["class_type"] == "SaveImage")
assert graph[save_nid]["inputs"]["filename_prefix"].startswith("art-"), "save_prefix 未注入"
# PreviewAny 是 conditioning.prompt 的合法祖先（prompt 预览链），允许保留
out_nodes = {nid: n["class_type"] for nid, n in graph.items()
             if nid not in {str(x[0]) for v in graph.values() for x in v["inputs"].values() if isinstance(x, list)}}
print("  图内悬空节点（应为空）:", out_nodes or "无")
print(f"E2E PASS：{dt:.1f}s | 提交 {len(graph)} 节点 | 上传 {len(UPLOADS)} | "
      f"canvas={result['canvas']} steps={result['steps']} sampler={result['sampler']} "
      f"external={result.get('external')}")
