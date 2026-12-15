# ルカスタジオ（写真づくりとLoRA学習のアプリ）

白瀬ルカの写真を「選ぶだけ」で作り、顔を覚えさせる LoRA 学習まで回すアプリ。自分のPCの中だけで動く。
作りは KIMEPO の「画像メーカー」と同じ（ComfyUI 付属の Python で動く・ComfyUI を自動で起動・画面を閉じて3分で自動終了・LM Studio の使用中を知らせる）。

## 使い方
`LukaStudio.bat` をダブルクリックするだけ。ComfyUI が動いていなければ自動で起動し、Edge のアプリ画面が開く。

## 画面
- **写真をつくる**：衣装・場所・ポーズ・表情・写り方・光を選んで「写真をつくる」。写真は `ComfyUI\output\luka\` に保存される。選択肢は `app\choices.json` で増やせる
- **顔を覚えさせる**：写真をドラッグ＆ドロップ（または作った写真の「学習用に入れる」）→ 最初の1回だけ「学習の準備をする」→「学習を始める」。できた LoRA は ComfyUI の loras フォルダに入り、「ルカの顔」で選べる
- **設定**：ComfyUI の場所を変えたとき用

## 学習に必要なもの
- Python 3.10〜3.12、Git（このPCには Python 3.12 がある）
- 学習環境（kohya-ss/sd-scripts）は `app\data\sd-scripts\` に入る（約10GB）
- LM Studio のモデルは解放しておく。学習前に ComfyUI のモデルは自動でメモリから外す

ComfyUI まわりの共有メモ：`D:\ComfyUI\SHARED_NOTES.md`
