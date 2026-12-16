#!/usr/bin/env python3
"""ルカスタジオ：AIコスプレイヤー「白瀬ルカ」の写真を、選ぶだけの画面から作り、LoRA 学習まで回すアプリ。

ComfyUI 付属の Python で動く（追加のインストールは不要）。作りは KIMEPO の「画像メーカー」に合わせている：
- ComfyUI が動いていなければ自分で起動し、閉じるときは自分が起動したものだけ止める（ほかのアプリが使用中なら止めない）
- Edge のアプリ画面で開き、画面を閉じて3分たつと自動で終了する
- LM Studio がモデルを読み込んでいたら知らせる（GPU の取り合いで遅くなるため）
通信はこのパソコンの中（127.0.0.1）だけ。ComfyUI まわりの共有メモは D:\\ComfyUI\\SHARED_NOTES.md
"""
import base64
import json
import logging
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

try:
    import psutil
except ImportError:  # ComfyUI 付属の Python 以外で動かしたとき
    psutil = None
try:
    from PIL import Image
except ImportError:
    Image = None

APP_DIR = Path(__file__).resolve().parent
KIT_DIR = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
DATASETS = DATA_DIR / "datasets"
TRAINER_DIR = DATA_DIR / "sd-scripts"
CONFIG_PATH = DATA_DIR / "config.json"
RECORDS = DATA_DIR / "images.json"
THUMBS = DATA_DIR / "thumbs"
WORKFLOW = KIT_DIR / "workflows" / "sdxl_txt2img_api.json"
PROMPTS_DIR = KIT_DIR / "prompts"
CHOICES = APP_DIR / "choices.json"
PORT = int(os.environ.get("LUKA_PORT", "7870"))
LM_STUDIO = "http://127.0.0.1:1234"
IDLE_EXIT_SECONDS = 180
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
COUNTS = (1, 2, 4, 8)
SIZES = {"portrait": (832, 1216), "square": (1024, 1024), "landscape": (1216, 832)}
CUSTOM = "__custom__"

DATA_DIR.mkdir(exist_ok=True)
THUMBS.mkdir(exist_ok=True)
logging.basicConfig(filename=DATA_DIR / "app.log", level=logging.INFO, encoding="utf-8",
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("luka")


# ---------------------------------------------------------------- 設定
def load_config():
    cfg = {"comfy_root": os.environ.get("COMFY_ROOT", r"D:\ComfyUI"), "comfy_url": "http://127.0.0.1:8188"}
    if CONFIG_PATH.exists():
        cfg.update({k: v for k, v in json.loads(CONFIG_PATH.read_text(encoding="utf-8")).items() if v})
    return cfg


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


def comfy_root():
    return Path(load_config()["comfy_root"])


def output_dir():
    return comfy_root() / "ComfyUI" / "output"


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None           # 作成中、または直前に終わった1回分
        self.comfy_proc = None    # このアプリが起動した ComfyUI（元から動いていたものは触らない）
        self.comfy_started = 0.0
        self.comfy_ready = False
        self.last_seen = time.time()
        self.lm = (0.0, False)
        self.client_id = uuid.uuid4().hex


S = State()


# ---------------------------------------------------------------- ComfyUI
def http_json(url, data=None, timeout=10):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        text = r.read()
        return json.loads(text) if text else {}


def comfy(path, data=None, timeout=10):
    return http_json(load_config()["comfy_url"].rstrip("/") + path, data, timeout)


def comfy_up():
    """"up"＝使える / "busy"＝動いているが返事が遅い / "down"＝動いていない"""
    try:
        comfy("/system_stats", timeout=5)
        return "up"
    except urllib.error.URLError as e:
        return "busy" if isinstance(e.reason, TimeoutError) else "down"
    except (TimeoutError, OSError):
        return "busy"


def comfy_process_exists():
    """ユーザーやほかのアプリ（画像メーカー・動画メーカー）が起動した ComfyUI が準備中かもしれないので確かめる"""
    if psutil is None:
        return False
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            line = " ".join(p.info["cmdline"] or []).replace("/", "\\").lower()
        except Exception:  # noqa: BLE001
            continue
        if "python" in (p.info["name"] or "").lower() and "comfyui\\main.py" in line:
            return True
    return False


def start_comfy():
    root = comfy_root()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(DATA_DIR / "comfyui.log", "wb") as out:
        S.comfy_proc = subprocess.Popen(
            [str(root / "python_embeded" / "python.exe"), "-s", r"ComfyUI\main.py",
             "--windows-standalone-build", "--disable-auto-launch"],
            cwd=root, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    S.comfy_started, S.comfy_ready = time.time(), False
    log.info("ComfyUI を起動 pid=%s", S.comfy_proc.pid)


def own_comfy_alive():
    return bool(S.comfy_proc and S.comfy_proc.poll() is None)


def comfy_busy():
    try:
        q = comfy("/queue", timeout=5)
        return bool(q.get("queue_running") or q.get("queue_pending"))
    except Exception:  # noqa: BLE001
        return False


def model_list(node, field):
    try:
        return comfy(f"/object_info/{node}")[node]["input"]["required"][field][0]
    except Exception:  # noqa: BLE001
        return []


def model_dirs(kind):
    """ComfyUI のモデルフォルダ（extra_model_paths.yaml の分も含む）"""
    dirs = []
    try:
        v = comfy("/internal/folder_paths").get(kind) or []
        dirs += v[0] if v and isinstance(v[0], list) else v
    except Exception:  # noqa: BLE001
        pass
    dirs += [r"C:\ComfyUI_models" + "\\" + kind, str(comfy_root() / "ComfyUI" / "models" / kind)]
    return [Path(d) for d in dirs if d and Path(d).is_dir()]


def find_model(kind, name):
    for d in model_dirs(kind):
        if (d / name).is_file():
            return d / name
    return None


def lm_studio_loaded():
    """LM Studio が文章用のモデルを読み込んでいると、画像作りや学習がとても遅くなるので知らせる"""
    checked, loaded = S.lm
    if time.time() - checked > 10:
        loaded = False
        try:
            for m in http_json(LM_STUDIO + "/api/v0/models", timeout=2).get("data", []):
                loaded = loaded or (m.get("state") == "loaded" and m.get("type") != "embeddings")
        except Exception:  # noqa: BLE001
            pass
        S.lm = (time.time(), loaded)
    return loaded


# ---------------------------------------------------------------- 生成
def load_choices():
    return json.loads(CHOICES.read_text(encoding="utf-8"))


def find_node(wf, title):
    for nid, node in wf.items():
        if node.get("_meta", {}).get("title") == title:
            return nid
    raise KeyError(title)


def build_workflow(p, seed, prefix):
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
    lat["width"], lat["height"] = p["width"], p["height"]
    wf[find_node(wf, "sampler")]["inputs"].update(seed=seed, steps=int(p.get("steps", 30)), cfg=float(p.get("cfg", 5.0)))
    wf[find_node(wf, "save")]["inputs"]["filename_prefix"] = prefix
    for node in wf.values():
        node.pop("_meta", None)
    return wf


def build_prompt(body):
    """選んだ項目を英語のプロンプトに組み立てる。戻り値は (prompt, 題名)"""
    ch = load_choices()
    parts, names = [], []
    for lst in ch["lists"]:
        c = body["choices"].get(lst["key"]) or {}
        name, own = str(c.get("name", "")), str(c.get("own", "")).strip()
        if name == CUSTOM:
            if not own:
                raise ValueError(f"「{lst['label']}」の内容を書いてください。")
            parts.append(own)
            names.append(own)
        elif name:
            items = dict(lst["items"])
            if name not in items:
                raise ValueError("選択肢が新しくなっています。画面を開き直してください。")
            parts.append(items[name])
            names.append(name)
    trigger = (body.get("trigger") or "shrsluka").strip() + ", " if body.get("lora") else ""
    base = ch["base"].replace("{trigger}", trigger)
    extra = str(body.get("extra", "")).strip()
    prompt = ", ".join([base] + parts + ([extra] if extra else []))
    return prompt, "・".join(names[:3])


def load_records():
    try:
        return json.loads(RECORDS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:
        log.exception("images.json を読めませんでした。別名で残して作り直します")
        RECORDS.replace(DATA_DIR / f"images.broken-{int(time.time())}.json")
        return []


def save_records(items):
    tmp = RECORDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(RECORDS)


def image_path(rec):
    out = output_dir().resolve()
    path = (out / rec["subfolder"] / rec["filename"]).resolve()
    return path if path.is_relative_to(out) and path.is_file() else None


def find_image(image_id):
    rec = next((r for r in load_records() if r["id"] == image_id), None)
    return image_path(rec) if rec else None


def running():
    return bool(S.job and S.job["state"] == "running")


def create(body):
    if JOB.running():
        raise RuntimeError("LoRA 学習中は画像を作れません。学習が終わってから試してください。")
    shape, count = body.get("shape"), int(body.get("count", 4))
    if shape not in SIZES or count not in COUNTS:
        raise ValueError("入力の内容を確認してください。")
    if body.get("mode") == "free":
        prompt, title = str(body.get("prompt", "")).strip(), "自由入力"
        if not prompt:
            raise ValueError("プロンプトを書いてください。")
    else:
        prompt, title = build_prompt(body)
    negative = str(body.get("negative") or load_choices()["negative"]).strip()
    if not body.get("checkpoint"):
        raise ValueError("ベースモデルがありません。C:\\ComfyUI_models\\checkpoints に Juggernaut XL を置いてください。")
    w, h = SIZES[shape]
    p = {"checkpoint": body["checkpoint"], "lora": body.get("lora") or "", "lora_strength": body.get("lora_strength", 0.8),
         "prompt": prompt, "negative": negative, "width": w, "height": h,
         "steps": body.get("steps", 30), "cfg": body.get("cfg", 5.0)}
    folder = re.sub(r"[^A-Za-z0-9_\-]", "_", body.get("folder") or "studio")
    with S.lock:
        if running():
            raise RuntimeError("いま別の画像を作っています。終わってから試してください。")
        ids = []
        for _ in range(count):
            seed = random.randrange(2**32)
            r = comfy("/prompt", {"prompt": build_workflow(p, seed, f"luka/{folder}/{seed}"), "client_id": S.client_id})
            if r.get("node_errors"):
                log.error("受付エラー: %s", json.dumps(r, ensure_ascii=False)[:3000])
                raise RuntimeError("ComfyUI が受け付けませんでした。data フォルダの app.log に記録があります。")
            ids.append((r["prompt_id"], seed))
        S.job = {"id": uuid.uuid4().hex, "ids": ids, "done": [], "state": "running", "message": "", "title": title,
                 "shape": shape, "count": count, "created": time.time(), "cancel": False,
                 "settings": {k: body.get(k) for k in ("mode", "choices", "extra", "prompt", "shape", "count",
                                                         "checkpoint", "lora", "lora_strength", "negative")},
                 "p": p}
        threading.Thread(target=watch_job, args=(S.job,), daemon=True).start()
    return S.job["id"]


def watch_job(job):
    """終わったかどうかは、画面の開閉に関係なくここで確かめる"""
    lost_since = None
    while job["state"] == "running":
        time.sleep(1.5)
        try:
            pending = [(pid, seed) for pid, seed in job["ids"] if pid not in job["done"]]
            q = comfy("/queue", timeout=5)
            active = {i[1] for i in q.get("queue_running", []) + q.get("queue_pending", [])}
            for pid, seed in pending:
                entry = comfy(f"/history/{pid}").get(pid)
                if not entry:
                    if pid not in active and job["cancel"]:
                        job["done"].append(pid)
                    continue
                job["done"].append(pid)
                files = [f for out in entry.get("outputs", {}).values() for f in out.get("images", [])
                         if f.get("type") == "output"]
                if entry.get("status", {}).get("status_str") != "success" or not files:
                    for name, info in entry.get("status", {}).get("messages", []):
                        if name == "execution_error":
                            detail = str(info.get("exception_message", "")).strip()
                            log.error("作成エラー: %s", json.dumps(info, ensure_ascii=False)[:3000])
                            job["message"] = ("GPU のメモリが足りなくなりました。LM Studio のモデルを解放し、枚数を減らして試してください。"
                                              if "memory" in detail.lower() else "作成中にエラーが起きました: " + detail[:300])
                    continue
                recs = [{"id": uuid.uuid4().hex, "batch": job["id"], "filename": f["filename"],
                         "subfolder": f.get("subfolder", ""), "title": job["title"], "seed": seed,
                         "prompt": job["p"]["prompt"], "settings": job["settings"], "shape": job["shape"],
                         "seconds": round(time.time() - job["created"]), "created": time.time()} for f in files]
                save_records(recs + load_records())
            lost_since = None
        except Exception:  # noqa: BLE001
            lost_since = lost_since or time.time()
            if time.time() - lost_since > 90:
                job.update(state="error", message="ComfyUI とつながらなくなりました。アプリを開き直してください。")
            continue
        if len(job["done"]) >= len(job["ids"]):
            made = sum(1 for r in load_records() if r["batch"] == job["id"])
            if job["cancel"]:
                job.update(state="cancelled", message="作成を中止しました。")
            elif made == 0:
                job.update(state="error", message=job["message"] or "作成に失敗しました。data フォルダの app.log に記録があります。")
            else:
                job.update(state="done", took=round(time.time() - job["created"]))
            log.info("完成 %s枚 / %s枚", made, len(job["ids"]))


def cancel_job():
    if running():
        S.job["cancel"] = True
        ids = [pid for pid, _ in S.job["ids"] if pid not in S.job["done"]]
        comfy("/queue", {"delete": ids})
        comfy("/interrupt", {})


def make_thumb(source, target):
    tmp = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    with Image.open(source) as im:
        im = im.convert("RGB")
        im.thumbnail((440, 440))
        im.save(tmp, "WEBP", quality=82)
    tmp.replace(target)


def presets():
    out = []
    for f in sorted(PROMPTS_DIR.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = d.get("settings", {})
        for j in d.get("jobs", []):
            out.append({"label": f"{f.stem} / {j['name']}", "folder": f"{f.stem}/{j['name']}",
                        "prompt": j["prompt"].replace("{base}", d.get("base", "")),
                        "negative": j.get("negative", d.get("negative", "")),
                        "lora": (s.get("lora") or {}).get("name", "")})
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


def ds_copy_output(name, image_id):
    """作った画像をデータセットに入れる"""
    path = find_image(image_id)
    if not path:
        raise ValueError("画像ファイルが見つかりません")
    return ds_add_image(name, path.name, path.read_bytes())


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
        try:
            self._run_steps(steps)
        except Exception as e:  # noqa: BLE001  コマンドを起動できなかったときも「失敗」で終わらせる
            log.exception("%s が止まりました", self.kind)
            with open(self.log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(f"\n=== 失敗しました（{e}）\n")
            self.proc.code = 1

    def _run_steps(self, steps):
        with open(self.log_path, "a", encoding="utf-8", errors="replace") as log:
            for cmd, cwd in steps:
                log.write(f"\n> {' '.join(str(c) for c in cmd)}\n")
                log.flush()
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
                p = subprocess.Popen([str(c) for c in cmd], cwd=cwd, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
        if self.running():
            self.proc.cancelled = True
            if self.proc.child:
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
                               capture_output=True, text=True, timeout=20,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        except Exception:  # noqa: BLE001
            continue
        if v in ("(3, 10)", "(3, 11)", "(3, 12)"):
            return c
    return None


def venv_python():
    # venv を作る前に呼ばれても正しい場所を返す（Windows は Scripts\\python.exe）
    if os.name == "nt":
        return TRAINER_DIR / "venv" / "Scripts" / "python.exe"
    return TRAINER_DIR / "venv" / "bin" / "python"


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
        raise RuntimeError("先に「学習の準備をする」ボタンを押してください。")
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

    if running():
        raise RuntimeError("いま画像を作っています。終わってから学習を始めてください。")
    if lm_studio_loaded():
        raise RuntimeError("LM Studio のモデルが読み込まれています。LM Studio でモデルを解放（Eject）してから学習を始めてください。")
    try:
        comfy("/free", {"unload_models": True, "free_memory": True})
    except Exception:  # noqa: BLE001
        pass
    vp = venv_python()
    bf16 = subprocess.run([vp, "-c", "import torch;print(torch.cuda.is_bf16_supported())"],
                          capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip() == "True"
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
              f"{out_name}.safetensors を ComfyUI の loras フォルダに保存しました。「写真をつくる」の「ルカの顔」で選べます。")
    return {"steps": len(imgs) * repeats * epochs, "repeats": repeats, "precision": precision}


# ---------------------------------------------------------------- 状態
def setup_problem():
    if not (comfy_root() / "python_embeded" / "python.exe").is_file():
        return f"ComfyUI が見つかりません（{comfy_root()}）。「設定」で ComfyUI のフォルダを指定してください。"
    return None


def status():
    S.last_seen = time.time()
    problem = setup_problem()
    state = comfy_up()
    starting = False
    if state == "up":
        S.comfy_ready = True
    elif state == "down" and not problem:
        if S.comfy_proc and not own_comfy_alive() and not S.comfy_ready and not comfy_process_exists():
            problem = "ComfyUI を起動できませんでした。app\\data\\comfyui.log に記録があります。アプリを開き直してください。"
        elif own_comfy_alive():
            starting = True
            if time.time() - S.comfy_started > 300:
                problem = "ComfyUI の起動に時間がかかりすぎています。app\\data\\comfyui.log を確認してください。"
        elif comfy_process_exists():
            starting = True
        else:
            start_comfy()
            starting = True
    ready = not problem and (state == "up" or (state == "busy" and S.comfy_ready))
    info = {}
    if state == "up":
        try:
            dev = (comfy("/system_stats", timeout=5).get("devices") or [{}])[0]
            info = {"gpu": re.sub(r"^cuda:\d+ ", "", dev.get("name", "")).split(" : ")[0],
                    "vram_gb": round(dev.get("vram_total", 0) / 1024**3, 1),
                    "checkpoints": model_list("CheckpointLoaderSimple", "ckpt_name"),
                    "loras": model_list("LoraLoader", "lora_name")}
        except Exception:  # noqa: BLE001
            pass
    job = None
    if S.job:
        job = {k: S.job.get(k) for k in ("id", "state", "message", "took", "title", "count", "cancel")}
        job["made"] = sum(1 for r in load_records() if r["batch"] == S.job["id"])
        job["finished"] = len(S.job["done"])
        job["elapsed"] = round(time.time() - S.job["created"])
    return {"app": "luka", "ready": ready, "starting": starting, "problem": problem, "comfy": info,
            "lm_loaded": lm_studio_loaded(), "job": job, "config": load_config(),
            "trainer_ready": trainer_ready(), "training": JOB.status()}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        ext = path.suffix.lower()
        ctype = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(ext, "application/octet-stream")
        self.send(200, path.read_bytes(), ctype, "max-age=31536000, immutable")

    def allowed(self):
        """ほかのWebサイトから、このアプリを勝手に操作されないようにする"""
        ok = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in ok or (origin and origin.split("://")[-1] not in ok):
            return False
        return self.command != "POST" or self.headers.get("X-Luka") == "1"

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def route(self):
        u = urllib.parse.urlparse(self.path)
        return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

    def do_GET(self):
        if not self.allowed():
            return self.send(403, {"error": "forbidden"})
        path, q = self.route()
        try:
            if path == "/":
                return self.send(200, (APP_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/api/status":
                return self.send(200, status())
            if path == "/api/options":
                ch = load_choices()
                return self.send(200, {"lists": [{"key": l["key"], "label": l["label"], "names": [n for n, _ in l["items"]]}
                                                 for l in ch["lists"]],
                                       "negative": ch["negative"], "presets": presets()})
            if path == "/api/images":
                return self.send(200, [r for r in load_records() if image_path(r)])
            if path.startswith("/image/"):
                p = find_image(path.split("/")[-1])
                return self.send_file(p) if p else self.send(404, {"error": "not found"})
            if path.startswith("/thumb/"):
                image_id = path.split("/")[-1]
                p = find_image(image_id)
                if not p:
                    return self.send(404, {"error": "not found"})
                if Image is None:
                    return self.send_file(p)
                t = THUMBS / f"{image_id}.webp"   # id は記録にあるものだけなので、ほかの場所は指せない
                if not t.is_file():
                    make_thumb(p, t)
                return self.send_file(t)
            if path == "/api/datasets":
                return self.send(200, ds_list())
            if path == "/api/dataset":
                return self.send(200, ds_detail(q["name"]))
            if path == "/api/dataset/image":
                return self.send_file(ds_dir(q["name"]) / "images" / Path(q["file"]).name)
            if path == "/api/job":
                return self.send(200, JOB.status())
            self.send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            log.exception("GET %s", path)
            self.send(400, {"error": str(e)})

    def do_POST(self):
        if not self.allowed():
            return self.send(403, {"error": "forbidden"})
        path, q = self.route()
        try:
            if path == "/api/dataset/upload":   # 本体は画像そのもの（ファイル名はクエリ）
                return self.send(200, {"file": ds_add_image(q["name"], q["filename"], self.body())})
            p = json.loads(self.body() or b"{}")
            if path == "/api/create":
                if setup_problem():
                    raise RuntimeError(setup_problem())
                return self.send(200, {"id": create(p)})
            if path == "/api/cancel":
                cancel_job()
                return self.send(200, {"ok": True})
            if path == "/api/open-folder":
                f = find_image(p.get("id"))
                if not f:
                    raise ValueError("画像ファイルが見つかりません")
                subprocess.Popen(f'explorer /select,"{f}"')
                return self.send(200, {"ok": True})
            if path == "/api/config":
                cfg = load_config()
                cfg.update({k: str(p[k]).strip() for k in ("comfy_root", "comfy_url") if p.get(k)})
                save_config(cfg)
                return self.send(200, cfg)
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
            if path == "/api/dataset/from-image":
                return self.send(200, {"file": ds_copy_output(p["name"], p["id"])})
            if path == "/api/setup":
                start_setup()
                return self.send(200, {"ok": True})
            if path == "/api/train":
                return self.send(200, start_training(p))
            if path == "/api/job/cancel":
                JOB.cancel()
                return self.send(200, {"ok": True})
            self.send(404, {"error": "not found"})
        except urllib.error.URLError:
            self.send(503, {"error": "ComfyUI につながりません。準備ができるまで少し待ってください。"})
        except Exception as e:  # noqa: BLE001
            log.exception("POST %s", path)
            self.send(400, {"error": str(e)})


def open_window():
    url = f"http://127.0.0.1:{PORT}/"
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        edge = Path(base or "") / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if base and edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1360,940"])
            return
    webbrowser.open(url)


def make_desktop_shortcut():
    """最初に起動したときだけ、デスクトップに「ルカスタジオ」のショートカットを作る（消したら作り直さない）"""
    mark = DATA_DIR / "shortcut_v2_done"
    if os.name != "nt" or mark.exists():
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    ps = (
        "$d=[Environment]::GetFolderPath('Desktop');$p=Join-Path $d 'ルカスタジオ.lnk';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
        f"$s.TargetPath='{pyw}';$s.Arguments='-s \"{APP_DIR / 'luka_studio.py'}\"';"
        f"$s.WorkingDirectory='{APP_DIR}';$s.IconLocation='{APP_DIR / 'icon.ico'},0';"
        "$s.Description='ルカスタジオ';$s.Save()"
    )
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                       capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode == 0:
        mark.write_text("ok")
        log.info("デスクトップにショートカットを作りました")
    else:
        log.error("ショートカットを作れませんでした: %s", r.stderr.decode("cp932", errors="replace")[:500])


def already_running():
    try:
        return http_json(f"http://127.0.0.1:{PORT}/api/status", timeout=10).get("app") == "luka"
    except Exception:  # noqa: BLE001
        return False


def _safe(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        log.exception("%s に失敗", fn.__name__)


def main():
    show = "--no-window" not in sys.argv
    if already_running():
        if show:
            open_window()
        return
    DATASETS.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("起動しました port=%s", PORT)
    if show:
        open_window()
    threading.Thread(target=lambda: _safe(make_desktop_shortcut), daemon=True).start()
    try:
        # 画面が閉じられて3分たったら終わる（作成中・学習中・自分の ComfyUI が使われている間は待つ）
        while running() or JOB.running() or time.time() - S.last_seen < IDLE_EXIT_SECONDS \
                or (own_comfy_alive() and comfy_busy()):
            time.sleep(5)
        log.info("画面が閉じられたので終了します")
    finally:
        srv.shutdown()
        if own_comfy_alive():
            S.comfy_proc.terminate()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("アプリが停止しました")
        raise
