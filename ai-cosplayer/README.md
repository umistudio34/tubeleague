# AIコスプレイヤー「白瀬ルカ」制作キット
| ファイル | 内容 |
|---|---|
| `persona.md` | ペルソナ設定・ルックシート・衣装ローテ・シリーズ・X投稿30日分 |
| `setup-guide.md` | 自宅PCへのComfyUI導入、モデル選定、顔づくり、LoRA学習、生成設定 |
| `prompts/` | 一括生成用のプロンプト定義（顔探し／Vol.1 バニー） |
| `workflows/sdxl_txt2img_api.json` | ComfyUI(API形式)のSDXL生成ワークフロー |
| `scripts/batch_generate.py` | プロンプト定義をComfyUIへ一括投入し、シード値をCSVに記録 |
| `LukaStudio.bat` / `app/` | **画面で操作するアプリ**（生成・LoRA学習）。使い方は `app/README.md` |
| `licenses/` | 使用モデルのライセンスのスクショ置き場 |

## 次にやること
1. `setup-guide.md` の 1〜2 を実施（ComfyUI導入＋実写系モデルを2〜3本）
2. `prompts/face_search.json` で顔探し（200枚）→ 1枚に決める → 実在人物チェック
3. 学習用データ（30〜40枚）を作って LoRA 学習 → `vol1_bunny.json` で本番生成
