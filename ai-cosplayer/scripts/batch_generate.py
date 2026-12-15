#!/usr/bin/env python3
"""ComfyUI 一括生成スクリプト（標準ライブラリのみ）

prompts/*.json のジョブを ComfyUI(API) のキューに流し込み、シード等をCSVに記録する。
使い方:
  python batch_generate.py --workflow ../workflows/sdxl_txt2img_api.json \
      --prompts ../prompts/face_search.json --checkpoint model.safetensors [--dry-run]
"""
import argparse
import copy
import csv
import datetime as dt
import json
import random
import sys
import urllib.request
import uuid
from pathlib import Path


def find_node(wf, title):
    for nid, node in wf.items():
        if node.get("_meta", {}).get("title") == title:
            return nid
    sys.exit(f"workflow に title='{title}' のノードがありません")


def bypass_lora(wf, lora_id, ckpt_id):
    """LoRA未使用時：LoRAノードを外し、参照をcheckpointに付け替える"""
    del wf[lora_id]
    for node in wf.values():
        for k, v in node["inputs"].items():
            if isinstance(v, list) and len(v) == 2 and v[0] == lora_id:
                node["inputs"][k] = [ckpt_id, v[1]]


def build(template, cfg, job, checkpoint, seed, prefix):
    wf = copy.deepcopy(template)
    s = cfg.get("settings", {})
    ckpt, lora = find_node(wf, "checkpoint"), find_node(wf, "lora")
    wf[ckpt]["inputs"]["ckpt_name"] = checkpoint
    if s.get("lora"):
        wf[lora]["inputs"].update(lora_name=s["lora"]["name"],
                                  strength_model=s["lora"].get("strength", 0.8),
                                  strength_clip=s["lora"].get("strength", 0.8))
    else:
        bypass_lora(wf, lora, ckpt)
    wf[find_node(wf, "positive")]["inputs"]["text"] = job["prompt"].replace("{base}", cfg.get("base", ""))
    wf[find_node(wf, "negative")]["inputs"]["text"] = job.get("negative", cfg.get("negative", ""))
    lat = wf[find_node(wf, "latent")]["inputs"]
    lat["width"], lat["height"] = s.get("width", 832), s.get("height", 1216)
    ks = wf[find_node(wf, "sampler")]["inputs"]
    ks.update(seed=seed, steps=s.get("steps", 30), cfg=s.get("cfg", 5.0),
              sampler_name=s.get("sampler", "dpmpp_2m"), scheduler=s.get("scheduler", "karras"))
    wf[find_node(wf, "save")]["inputs"]["filename_prefix"] = prefix
    for node in wf.values():
        node.pop("_meta", None)
    return wf


def queue(server, wf, client_id):
    body = json.dumps({"prompt": wf, "client_id": client_id}).encode()
    req = urllib.request.Request(f"{server}/prompt", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("prompt_id", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--prompts", required=True)
    ap.add_argument("--checkpoint", required=True, help="models/checkpoints 内のファイル名")
    ap.add_argument("--server", default="http://127.0.0.1:8188")
    ap.add_argument("--only", help="このjob名だけ実行（カンマ区切り）")
    ap.add_argument("--count", type=int, help="各jobの枚数を上書き")
    ap.add_argument("--dry-run", action="store_true", help="送信せず内容を表示")
    a = ap.parse_args()

    template = json.loads(Path(a.workflow).read_text(encoding="utf-8"))
    cfg = json.loads(Path(a.prompts).read_text(encoding="utf-8"))
    only = set(a.only.split(",")) if a.only else None
    set_name = Path(a.prompts).stem
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = Path(__file__).resolve().parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"{set_name}_{stamp}.csv"
    client_id = str(uuid.uuid4())

    total = 0
    with open(log_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["job", "index", "seed", "prefix", "prompt_id", "checkpoint", "prompt"])
        for job in cfg["jobs"]:
            if only and job["name"] not in only:
                continue
            for i in range(a.count or job.get("count", 1)):
                seed = random.randint(0, 2**32 - 1)
                prefix = f"luka/{set_name}/{job['name']}/{job['name']}_{seed}"
                wf = build(template, cfg, job, a.checkpoint, seed, prefix)
                if a.dry_run:
                    if i == 0:
                        print(f"--- {job['name']} (seed={seed})")
                        print(json.dumps(wf, ensure_ascii=False, indent=1)[:1500])
                    pid = "dry-run"
                else:
                    try:
                        pid = queue(a.server, wf, client_id)
                    except Exception as e:  # noqa: BLE001
                        sys.exit(f"ComfyUIに接続できません（{a.server} 起動中？）: {e}")
                w.writerow([job["name"], i, seed, prefix, pid, a.checkpoint, wf_prompt(wf)])
                total += 1
    print(f"{total} 件を{'確認' if a.dry_run else 'キュー投入'}しました。ログ: {log_path}")


def wf_prompt(wf):
    for node in wf.values():
        if node["class_type"] == "CLIPTextEncode":
            return node["inputs"]["text"]
    return ""


if __name__ == "__main__":
    main()
