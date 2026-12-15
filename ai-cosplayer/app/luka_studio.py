#!/usr/bin/env python3
"""ルカスタジオ：ComfyUI で画像を作り、LoRA 学習まで回すローカルアプリ（標準ライブラリのみ）

起動: python luka_studio.py  → ブラウザで http://127.0.0.1:7870 が開く
"""
import copy
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
KIT_DIR = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
DATASETS = DATA_DIR / "datasets"
TRAINER_DIR = DATA_DIR / "sd-scripts"
CONFIG_PATH = DATA_DIR / "config.json"
WORKFLOW = KIT_DIR / "workflows" / "sdxl_txt2img_api.json"
PROMPTS_DIR = KIT_DIR / "prompts"
PORT = int(os.environ.get("LUKA_PORT", "7870"))
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")

DEFAULT_CONFIG = {"comfy_url": "", "comfy_dir": ""}
CLIENT_ID = str(uuid.uuid4())


# ---------------------------------------------------------------- 設定
def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


def save_config(cfg):
    DATA_DIR.mkdir(exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- ComfyUI
def http_json(url, data=None, timeout=10):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def comfy_url():
    """設定済みの URL か、よく使われるポート（8188: 通常版 / 8000: デスクトップ版）を探す"""
    cfg = load_config()
    cands = [cfg["comfy_url"]] if cfg["comfy_url"] else []
    cands += ["http://127.0.0.1:8188", "http://127.0.0.1:8000"]
    for u in cands:
        try:
            http_json(f"{u}/system_stats", timeout=2)
            return u.rstrip("/")
        except Exception:  # noqa: BLE001
            continue
    return None


def comfy_status():
    u = comfy_url()
    if not u:
        return {"ok": False}
    stats = http_json(f"{u}/system_stats")
    dev = (stats.get("devices") or [{}])[0]
    return {"ok": True, "url": u, "gpu": dev.get("name", ""),
            "vram_gb": round(dev.get("vram_total", 0) / 1024**3, 1),
            "checkpoints": model_list(u, "CheckpointLoaderSimple", "ckpt_name"),
            "loras": model_list(u, "LoraLoader", "lora_name")}


def model_list(u, node, field):
    try:
        info = http_json(f"{u}/object_info/{node}")
        return info[node]["input"]["required"][field][0]
    except Exception:  # noqa: BLE001
        return []


def model_dirs(kind):
    """ComfyUI のモデルフォルダ（checkpoints / loras）を返す"""
    dirs = []
    u = comfy_url()
    if u:
        try:
            fp = http_json(f"{u}/internal/folder_paths")
            v = fp.get(kind) or []
            dirs += v[0] if v and isinstance(v[0], list) else v
        except Exception:  # noqa: BLE001
            pass
    base = load_config().get("comfy_dir")
    if base:
        dirs.append(str(Path(base) / "models" / kind))
    return [Path(d) for d in dirs if d and Path(d).is_dir()]


def find_model(kind, name):
    for d in model_dirs(kind):
        p = d / name
        if p.is_file():
            return p
    return None


def find_node(wf, title):
    for nid, node in wf.items():
        if node.get("_meta", {}).get("title") == title:
            return nid
    raise KeyError(title)


def build_workflow(p, seed):
    wf = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    ckpt, lora = find_node(wf, "checkpoint"), find_node(wf, "lora")
    wf[ckpt]["inputs"]["ckpt_name"] = p["checkpoint"]
    if p.get("lora"):
        st = float(p.get("lora_strength", 0.8))
        wf[lora]["inputs"].update(lora_name=p["lora"], strength_model=st, strength_clip=st)
    else:
        del wf[lora]
        for node in wf.values():
            for k, v in node["inputs"].items():
                if isinstance(v, list) and len(v) == 2 and v[0] == lora:
                    node["inputs"][k] = [ckpt, v[1]]
    wf[find_node(wf, "positive")]["inputs"]["text"] = p["prompt"]
    wf[find_node(wf, "negative")]["inputs"]["text"] = p.get("negative", "")
    lat = wf[find_node(wf, "latent")]["inputs"]
    lat["width"], lat["height"] = int(p.get("width", 832)), int(p.get("height", 1216))
    wf[find_node(wf, "sampler")]["inputs"].update(
        seed=seed, steps=int(p.get("steps", 30)), cfg=float(p.get("cfg", 5.0)))
    folder = re.sub(r"[^A-Za-z0-9_\-]", "_", p.get("folder") or "studio")
    wf[find_node(wf, "save")]["inputs"]["filename_prefix"] = f"luka/{folder}/{seed}"
    for node in wf.values():
        node.pop("_meta", None)
    return wf


def generate(p):
    u = comfy_url()
    if not u:
        raise RuntimeError("ComfyUI が見つかりません。先に ComfyUI を起動してください。")
    count = max(1, min(int(p.get("count", 1)), 200))
    fixed = str(p.get("seed", "")).strip()
    ids = []
    for i in range(count):
        seed = int(fixed) + i if fixed.lstrip("-").isdigit() else random.randint(0, 2**32 - 1)
        r = http_json(f"{u}/prompt", {"prompt": build_workflow(p, seed), "client_id": CLIENT_ID})
        if r.get("node_errors"):
            raise RuntimeError(json.dumps(r["node_errors"], ensure_ascii=False)[:500])
        ids.append(r["prompt_id"])
    return ids


def recent_images(limit=60):
    u = comfy_url()
    if not u:
        return {"images": [], "queue": 0}
    hist = http_json(f"{u}/history?max_items={limit}")
    q = http_json(f"{u}/queue")
    imgs = []
    for pid, h in hist.items():
        for out in (h.get("outputs") or {}).values():
            for im in out.get("images", []):
                if im.get("type") == "output":
                    imgs.append({"filename": im["filename"], "subfolder": im.get("subfolder", ""),
                                 "pid": pid})
    imgs.reverse()
    return {"images": imgs, "queue": len(q.get("queue_running", [])) + len(q.get("queue_pending", []))}


def presets():
    out = []
    for f in sorted(PROMPTS_DIR.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = d.get("settings", {})
        for j in d.get("jobs", []):
            out.append({"label": f"{f.stem} / {j['name']}", "folder": f"{f.stem}/{j['name']}",
                        "prompt": j["prompt"].replace("{base}", d.get("base", "")),
                        "negative": j.get("negative", d.get("negative", "")),
                        "count": j.get("count", 1), "width": s.get("width", 832),
                        "height": s.get("height", 1216), "steps": s.get("steps", 30),
                        "cfg": s.get("cfg", 5.0),
                        "lora": (s.get("lora") or {}).get("name", ""),
                        "lora_strength": (s.get("lora") or {}).get("strength", 0.8)})
    return out


# ---------------------------------------------------------------- データセット
def ds_dir(name):
    if not NAME_RE.match(name or ""):
        raise ValueError("名前は半角英数字・_・- で付けてください")
    return DATASETS / name


def ds_meta(name):
    p = ds_dir(name) / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"trigger": "shrsluka", "cls": "woman"}


def ds_list():
    DATASETS.mkdir(parents=True, exist_ok=True)
    out = []
    for d in sorted(DATASETS.iterdir()):
        if d.is_dir():
            out.append({"name": d.name, "count": len(ds_images(d.name)), **ds_meta(d.name)})
    return out


def ds_images(name):
    d = ds_dir(name) / "images"
    if not d.is_dir():
        return []
    return sorted(f.name for f in d.iterdir() if f.suffix.lower() in IMG_EXT)


def ds_detail(name):
    d = ds_dir(name) / "images"
    items = []
    for f in ds_images(name):
        cap = d / (Path(f).stem + ".txt")
        items.append({"file": f, "caption": cap.read_text(encoding="utf-8") if cap.exists() else ""})
    return {"name": name, **ds_meta(name), "images": items}


def ds_save_meta(name, trigger, cls):
    d = ds_dir(name)
    (d / "images").mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"trigger": trigger, "cls": cls}, ensure_ascii=False), encoding="utf-8")


def safe_filename(name):
    stem = re.sub(r"[^A-Za-z0-9_\-]", "_", Path(name).stem)[:50] or "img"
    ext = Path(name).suffix.lower()
    if ext not in IMG_EXT:
        raise ValueError("画像（png / jpg / webp）だけ追加できます")
    return stem + ext


def ds_add_image(name, filename, data):
    d = ds_dir(name) / "images"
    d.mkdir(parents=True, exist_ok=True)
    fn = safe_filename(filename)
    target = d / fn
    n = 1
    while target.exists():
        target = d / f"{Path(fn).stem}_{n}{Path(fn).suffix}"
        n += 1
    target.write_bytes(data)
    return target.name


def ds_copy_output(name, subfolder, filename):
    """ComfyUI の出力画像をデータセットに入れる"""
    u = comfy_url()
    q = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": "output"})
    with urllib.request.urlopen(f"{u}/view?{q}", timeout=30) as r:
        return ds_add_image(name, filename, r.read())


# ---------------------------------------------------------------- 学習
class Job:
    """セットアップや学習のような長い処理を1つだけ裏で動かし、ログを残す"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.kind = ""
        self.log_path = DATA_DIR / "job.log"
        self.done_msg = ""

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, kind, steps, done_msg=""):
        with self.lock:
            if self.running():
                raise RuntimeError("いま別の処理（%s）が動いています" % self.kind)
            DATA_DIR.mkdir(exist_ok=True)
            self.kind, self.done_msg = kind, done_msg
            self.log_path.write_text(f"=== {kind} 開始 {time.strftime('%H:%M:%S')}\n", encoding="utf-8")
            thread = threading.Thread(target=self._run, args=(steps,), daemon=True)
            self.proc = _ThreadProc(thread)
            thread.start()

    def _run(self, steps):
        with open(self.log_path, "a", encoding="utf-8", errors="replace") as log:
            for cmd, cwd in steps:
                log.write(f"\n> {' '.join(str(c) for c in cmd)}\n")
                log.flush()
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
                p = subprocess.Popen([str(c) for c in cmd], cwd=cwd, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env)
                self.proc.child = p
                for line in iter(p.stdout.readline, b""):
                    log.write(line.decode("utf-8", errors="replace").replace("\r", "\n"))
                    log.flush()
                p.wait()
                if self.proc.cancelled:
                    log.write("\n=== 中止しました\n")
                    self.proc.code = 1
                    return
                if p.returncode != 0:
                    log.write(f"\n=== 失敗しました（終了コード {p.returncode}）\n")
                    self.proc.code = p.returncode
                    return
            log.write(f"\n=== 完了しました {time.strftime('%H:%M:%S')}\n{self.done_msg}\n")
            self.proc.code = 0

    def cancel(self):
        if self.running() and self.proc.child:
            self.proc.cancelled = True
            self.proc.child.kill()

    def status(self):
        tail = ""
        if self.log_path.exists():
            tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-6000:]
        code = None if self.proc is None else self.proc.poll()
        return {"kind": self.kind, "running": self.running(), "code": code, "log": tail}


class _ThreadProc:
    def __init__(self, thread):
        self.thread, self.child, self.code, self.cancelled = thread, None, None, False

    def poll(self):
        return None if self.thread.is_alive() else self.code


JOB = Job()


def find_python():
    """学習環境（venv）を作るための Python 3.10〜3.12 を探す"""
    cands = [["py", "-3.10"], ["py", "-3.11"], ["py", "-3.12"], ["python"], ["python3"]]
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
    cands += [[str(local / v / "python.exe")] for v in ("Python310", "Python311", "Python312")]
    for c in cands:
        if not shutil.which(c[0]) and not Path(c[0]).is_file():
            continue
        try:
            v = subprocess.run(c + ["-c", "import sys;print(sys.version_info[:2])"],
                               capture_output=True, text=True, timeout=20).stdout.strip()
        except Exception:  # noqa: BLE001
            continue
        if v in ("(3, 10)", "(3, 11)", "(3, 12)"):
            return c
    return None


def venv_python():
    win = TRAINER_DIR / "venv" / "Scripts" / "python.exe"
    return win if win.exists() else TRAINER_DIR / "venv" / "bin" / "python"


def trainer_ready():
    return venv_python().exists() and (TRAINER_DIR / "sdxl_train_network.py").exists() \
        and (DATA_DIR / "trainer_ok").exists()


def start_setup():
    if not shutil.which("git"):
        raise RuntimeError("Git が見つかりません。https://git-scm.com/download/win から入れて、このアプリを再起動してください。")
    py = find_python()
    if not py:
        raise RuntimeError("Python 3.10〜3.12 が見つかりません。https://www.python.org/downloads/release/python-31011/ から入れてください（インストール時に「Add python.exe to PATH」にチェック）。")
    steps = []
    if not (TRAINER_DIR / ".git").exists():
        steps.append((["git", "clone", "--depth", "1", "https://github.com/kohya-ss/sd-scripts.git", TRAINER_DIR], DATA_DIR))
    if not venv_python().exists():
        steps.append((py + ["-m", "venv", TRAINER_DIR / "venv"], DATA_DIR))
    vp = venv_python()
    steps += [
        ([vp, "-m", "pip", "install", "--upgrade", "pip"], TRAINER_DIR),
        ([vp, "-m", "pip", "install", "torch==2.8.0", "torchvision==0.23.0",
          "--index-url", "https://download.pytorch.org/whl/cu128"], TRAINER_DIR),
        ([vp, "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"], TRAINER_DIR),
        ([vp, "-c", "import torch,pathlib;assert torch.cuda.is_available(),'GPUが使えません';"
                    "print('GPU:',torch.cuda.get_device_name(0));"
                    f"pathlib.Path(r'{DATA_DIR / 'trainer_ok'}').write_text('ok')"], TRAINER_DIR),
    ]
    DATA_DIR.mkdir(exist_ok=True)
    JOB.start("学習環境のセットアップ", steps, "これで LoRA 学習ができます。")


def start_training(p):
    if not trainer_ready():
        raise RuntimeError("先に「学習環境をセットアップ」を実行してください。")
    name = p["dataset"]
    meta = ds_meta(name)
    imgs = ds_images(name)
    if len(imgs) < 10:
        raise RuntimeError(f"画像が {len(imgs)} 枚です。最低10枚、できれば20〜40枚入れてください。")
    ckpt = find_model("checkpoints", p["checkpoint"])
    if not ckpt:
        raise RuntimeError("ベースモデルのファイルが見つかりません。設定で ComfyUI のフォルダを指定してください。")
    lora_dirs = model_dirs("loras")
    if not lora_dirs:
        raise RuntimeError("ComfyUI の loras フォルダが見つかりません。設定で ComfyUI のフォルダを指定してください。")
    out_name = p.get("output_name") or f"{meta['trigger']}_v1"
    if not NAME_RE.match(out_name):
        raise RuntimeError("LoRA の名前は半角英数字・_・- で付けてください")

    # sd-scripts の形式（<繰り返し回数>_<トリガー> <クラス>）で学習用フォルダを作り直す
    work = ds_dir(name) / "train"
    shutil.rmtree(work, ignore_errors=True)
    repeats = max(1, round(200 / len(imgs)))
    sub = work / f"{repeats}_{meta['trigger']} {meta['cls']}"
    sub.mkdir(parents=True)
    src = ds_dir(name) / "images"
    for f in imgs:
        shutil.copy2(src / f, sub / f)
        cap = src / (Path(f).stem + ".txt")
        extra = cap.read_text(encoding="utf-8").strip() if cap.exists() else ""
        text = f"{meta['trigger']}, {meta['cls']}" + (f", {extra}" if extra else "")
        (sub / (Path(f).stem + ".txt")).write_text(text, encoding="utf-8")

    vp = venv_python()
    bf16 = subprocess.run([vp, "-c", "import torch;print(torch.cuda.is_bf16_supported())"],
                          capture_output=True, text=True).stdout.strip() == "True"
    precision = "bf16" if bf16 else "fp16"
    epochs = int(p.get("epochs", 10))
    cmd = [vp, "sdxl_train_network.py",
           "--pretrained_model_name_or_path", ckpt,
           "--train_data_dir", work,
           "--output_dir", lora_dirs[0], "--output_name", out_name,
           "--save_model_as", "safetensors", "--save_precision", "fp16",
           "--network_module", "networks.lora",
           "--network_dim", str(p.get("dim", 16)), "--network_alpha", str(int(p.get("dim", 16)) // 2),
           "--network_train_unet_only",
           "--resolution", "1024,1024", "--enable_bucket", "--bucket_no_upscale",
           "--min_bucket_reso", "512", "--max_bucket_reso", "1536",
           "--train_batch_size", "1", "--max_train_epochs", str(epochs),
           "--save_every_n_epochs", str(max(1, epochs // 5)),
           "--learning_rate", str(p.get("lr", "1e-4")), "--optimizer_type", "AdamW8bit",
           "--lr_scheduler", "cosine",
           "--mixed_precision", precision, "--no_half_vae",
           "--cache_latents", "--cache_text_encoder_outputs",
           "--gradient_checkpointing", "--sdpa",
           "--caption_extension", ".txt", "--max_data_loader_n_workers", "0",
           "--seed", "42"]
    JOB.start(f"LoRA学習（{out_name}）", [(cmd, TRAINER_DIR)],
              f"{out_name}.safetensors を ComfyUI の loras フォルダに保存しました。生成画面のLoRA欄で選べます（ComfyUI の再読み込みが必要な場合があります）。")
    return {"steps": len(imgs) * repeats * epochs, "repeats": repeats, "precision": precision}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def query(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        q = self.query()
        try:
            if path == "/":
                return self.send(200, (APP_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/api/status":
                return self.send(200, {"comfy": comfy_status(), "config": load_config(),
                                       "trainer_ready": trainer_ready(), "job": JOB.status()})
            if path == "/api/presets":
                return self.send(200, presets())
            if path == "/api/images":
                return self.send(200, recent_images())
            if path == "/api/view":
                u = comfy_url()
                qs = urllib.parse.urlencode({"filename": q["filename"], "subfolder": q.get("subfolder", ""),
                                             "type": "output"})
                with urllib.request.urlopen(f"{u}/view?{qs}", timeout=30) as r:
                    return self.send(200, r.read(), r.headers.get("Content-Type", "image/png"))
            if path == "/api/datasets":
                return self.send(200, ds_list())
            if path == "/api/dataset":
                return self.send(200, ds_detail(q["name"]))
            if path == "/api/dataset/image":
                f = ds_dir(q["name"]) / "images" / Path(q["file"]).name
                ctype = "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else f"image/{f.suffix[1:].lower()}"
                return self.send(200, f.read_bytes(), ctype)
            if path == "/api/job":
                return self.send(200, JOB.status())
            self.send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            self.send(400, {"error": str(e)})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        q = self.query()
        try:
            if path == "/api/dataset/upload":   # 本体は画像そのもの（ファイル名はクエリ）
                return self.send(200, {"file": ds_add_image(q["name"], q["filename"], self.body())})
            p = json.loads(self.body() or b"{}")
            if path == "/api/config":
                cfg = load_config()
                cfg.update({k: p[k].strip() for k in ("comfy_url", "comfy_dir") if k in p})
                save_config(cfg)
                return self.send(200, cfg)
            if path == "/api/generate":
                return self.send(200, {"ids": generate(p)})
            if path == "/api/dataset/create":
                if ds_dir(p["name"]).exists() and not p.get("update"):
                    raise ValueError("同じ名前のデータセットがあります")
                ds_save_meta(p["name"], p.get("trigger", "shrsluka").strip(), p.get("cls", "woman").strip())
                return self.send(200, {"ok": True})
            if path == "/api/dataset/caption":
                f = ds_dir(p["name"]) / "images" / (Path(p["file"]).stem + ".txt")
                f.write_text(p.get("caption", "").strip(), encoding="utf-8")
                return self.send(200, {"ok": True})
            if path == "/api/dataset/delete-image":
                d = ds_dir(p["name"]) / "images"
                f = Path(p["file"]).name
                (d / f).unlink(missing_ok=True)
                (d / (Path(f).stem + ".txt")).unlink(missing_ok=True)
                return self.send(200, {"ok": True})
            if path == "/api/dataset/from-output":
                return self.send(200, {"file": ds_copy_output(p["name"], p.get("subfolder", ""), p["filename"])})
            if path == "/api/setup":
                start_setup()
                return self.send(200, {"ok": True})
            if path == "/api/train":
                return self.send(200, start_training(p))
            if path == "/api/job/cancel":
                JOB.cancel()
                return self.send(200, {"ok": True})
            if path == "/api/comfy/interrupt":
                u = comfy_url()
                http_json(f"{u}/queue", {"clear": True})
                http_json(f"{u}/interrupt", {})
                return self.send(200, {"ok": True})
            self.send(404, {"error": "not found"})
        except urllib.error.HTTPError as e:
            self.send(400, {"error": f"ComfyUI がエラーを返しました: {e.read().decode(errors='replace')[:500]}"})
        except Exception as e:  # noqa: BLE001
            self.send(400, {"error": str(e)})


def main():
    DATASETS.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"ルカスタジオを起動しました: {url}\nこの黒い画面を閉じるとアプリも止まります。")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
