# 画像生成 環境構築ガイド（Windows / 自宅PC）

## 0. 必要なもの
| 項目 | 最低 | 推奨 |
|---|---|---|
| GPU | NVIDIA RTX（VRAM 12GB） | VRAM 16GB以上（4080 / 5070 Ti / 5080 / 4090 など） |
| メモリ | 32GB | 64GB |
| ストレージ | SSD 空き200GB | SSD 空き500GB以上（モデルや画像はすぐ増える） |
| その他 | 最新のNVIDIAドライバ、Git、7-Zip | — |

> AMD製GPUやMacでも動くが手間が増える。NVIDIA製GPUが無難。

---

## 1. ComfyUIのインストール（約30分）
1. ComfyUI公式GitHubの Releases から **Windows portable版**（NVIDIA用）をダウンロードする。
2. 7-Zipで `C:\AI\ComfyUI_windows_portable\` に展開する（パスに日本語やスペースを含めない）。
3. `run_nvidia_gpu.bat` を実行する。ブラウザで `http://127.0.0.1:8188` が開けばOK。
4. **ComfyUI-Manager**（拡張機能の管理ツール）を導入する（最近のポータブル版には同梱されていることが多い）。

### 入れておく拡張機能（ComfyUI-Managerから入れる）
| 拡張機能 | 用途 |
|---|---|
| ComfyUI-Impact-Pack（＋Impact-Subpack） | FaceDetailer：顔と手の自動修正 |
| ComfyUI_IPAdapter_plus | 顔や雰囲気を参照画像に寄せる（LoRAを作る前の顔固定に使う） |
| comfyui_controlnet_aux | ポーズ・深度の抽出（ControlNetの前処理） |
| ComfyUI-Custom-Scripts | 作業を楽にする小物ツール |

---

## 2. モデルの選定（最重要：ライセンスを確認）
`ComfyUI\models\` の下に用途ごとにフォルダがある。

| 種類 | 置き場所 | 候補 |
|---|---|---|
| ベースモデル（checkpoint） | `models/checkpoints/` | **SDXL系の実写モデル**を2〜3本ダウンロードして比較する |
| LoRA | `models/loras/` | 自作したルカのLoRA（手順は後述） |
| ControlNet | `models/controlnet/` | SDXL用のOpenPose / Depth |
| アップスケーラー | `models/upscale_models/` | 4x系の実写向けモデル |

### モデルを選ぶときのチェックリスト（Civitai / Hugging Face の配布ページで確認）
- [ ] **生成した画像の商用利用**がOKか（Civitaiではモデルページの利用許諾アイコンで確認できる）
- [ ] 成人向けコンテンツへの利用を禁止していないか
- [ ] 実在人物を学習したモデルやLoRAではないか（**実在人物系のモデルは使わない**）
- [ ] ライセンス文をスクリーンショットして `ai-cosplayer/licenses/` に保存しておく（後で揉めたときの証拠になる）

> Flux系はモデルによってライセンス条件が大きく違う（非商用限定のものもある）。採用する前に必ず原文を読むこと。

---

## 3. フォルダ構成（制作物の管理）
```
C:\AI\luka\
  00_face_search\     … 顔探し（大量生成した候補）
  01_face_final\      … 確定した顔の基準画像
  02_lora_dataset\    … LoRA学習用画像とキャプション
  03_generations\     … 作品ごとの生成画像
     vol1_bunny\
  04_selected\        … 選別した画像
  05_retouched\       … 修正済み
  06_censored\        … モザイク処理済み（販売用）
  07_sns\             … X投稿用（メタデータ削除済み）
  logs\               … 生成ログ（シード値など）
```

---

## 4. 顔づくりの手順（3〜4日）
### Step 1：顔探し（200〜400枚）
- `prompts/face_search.json` を一括生成スクリプトで回す（下記の「6. 一括生成」を参照）。
- 髪型と服装は固定し、顔立ちの要素だけを変えて生成する。
- 候補を10枚に絞り、そこから1枚を「ルカの顔」に決める。

### Step 2：実在人物チェック（必須）
- 確定候補を **Google レンズ**などの画像検索にかけ、よく似た実在人物が出てこないか確認する。
- 似ている人が見つかったら不採用にして、Step 1に戻る。
- 確認日と結果を `logs/face_check.md` に記録しておく。

### Step 3：学習用データづくり（30〜40枚）
- 確定した顔を IPAdapter（FaceID系）で参照しながら、**角度・表情・服装・背景・光を変えて**生成する。
- 顔が一致しているものだけを残す（ここで妥協するとLoRAの品質が落ちる）。
- 構成の目安：顔のアップ40%／上半身40%／全身20%。服装は私服を中心にして、衣装は少なめにする。

### Step 4：LoRA学習（PCの性能次第で1〜3時間）
- ツールは **kohya_ss**（GUI版）か **OneTrainer**。
- 初期設定の目安（SDXLのLoRAの場合）：

| 項目 | 値 |
|---|---|
| 解像度 | 1024 |
| 画像枚数 | 30〜40 |
| 繰り返し × エポック | 合計1,500〜3,000ステップになるよう調整 |
| network_dim / alpha | 16 / 8（16〜32の範囲で調整） |
| 学習率 | 1e-4（UNetのみ）から始める |
| オプティマイザ | AdamW8bit または Prodigy |
| トリガーワード | `shrsluka`（一般的な単語と重ならない造語） |

- キャプションは「トリガーワード＋変えたい要素（服、背景、表情）」だけ書く。顔の特徴は書かない（顔をトリガーワードに覚えさせるため）。
- エポックごとに保存し、**顔の再現度と、服装を自由に変えられるか**の両方で一番良いものを選ぶ。

---

## 5. 基本の生成設定（SDXL実写系）
| 項目 | 値 |
|---|---|
| 解像度 | 832×1216（縦）／1216×832（横）／1024×1024 |
| サンプラー | dpmpp_2m + karras |
| ステップ数 | 28〜35 |
| CFG | 4.5〜6（実写系は低めのほうが自然になる） |
| LoRAの強さ | 0.7〜0.9 |
| 仕上げ | FaceDetailerで顔を修正 → 1.5〜2倍にアップスケール |

---

## 6. 一括生成（夜間に回す）
1. ComfyUIを起動しておく。
2. コマンドプロンプトで以下を実行する（Python 3.10以上。ポータブル版に同梱のPythonでも可）。
```
python ai-cosplayer\scripts\batch_generate.py ^
  --workflow ai-cosplayer\workflows\sdxl_txt2img_api.json ^
  --prompts ai-cosplayer\prompts\face_search.json ^
  --checkpoint あなたのモデル名.safetensors
```
3. 画像は `ComfyUI\output\` に保存される。シード値などのログは `ai-cosplayer\logs\` に残る。

`--dry-run` を付けると送信せずに、送る内容だけ確認できる。
