"""耳: プレイヤーの声を聞き取って文字にする(STT)。

- 耳のプラグイン(guide-ear、ブラウザの口のページ)が、押して話すキーを押しているあいだの
  マイクの音を、ハブのWSにバイナリ(PCM 16bit モノラル)で送る
- ハブは ptt.down〜ptt.up のあいだの音を1つのクリップ(guide.ear.audio.ClipStore)にためる
- セッションは ptt.up(ターン制御の FinalizeStt)でクリップを聞き取りに回し、stt.final を出す
"""
