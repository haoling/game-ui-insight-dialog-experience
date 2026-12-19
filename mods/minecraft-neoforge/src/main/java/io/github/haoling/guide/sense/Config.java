package io.github.haoling.guide.sense;

import net.neoforged.neoforge.common.ModConfigSpec;

/** config/guide_sense-client.toml。 */
public final class Config {
    public static final ModConfigSpec SPEC;
    public static final ModConfigSpec.BooleanValue SEND_TO_HUB;
    public static final ModConfigSpec.ConfigValue<String> HUB_URL;
    public static final ModConfigSpec.ConfigValue<String> SESSION_ID;
    public static final ModConfigSpec.ConfigValue<String> TOKEN;
    public static final ModConfigSpec.ConfigValue<String> HOST;
    public static final ModConfigSpec.IntValue STATE_INTERVAL_TICKS;
    public static final ModConfigSpec.ConfigValue<String> CHAT_PREFIX;
    public static final ModConfigSpec.BooleanValue RECORD_TRUTH;
    public static final ModConfigSpec.IntValue TRUTH_INTERVAL_TICKS;

    static {
        ModConfigSpec.Builder b = new ModConfigSpec.Builder();
        b.comment("感覚器: 神経のハブへ game.log を送る").push("hub");
        SEND_TO_HUB = b.comment("ハブへ送る。正解の評価中は false にして、頭や状態ストアに流さない")
                .define("enabled", true);
        HUB_URL = b.comment("ハブのWebSocket。末尾はコンポーネント名(mod)")
                .define("url", "ws://127.0.0.1:8765/ws/mod");
        SESSION_ID = b.comment("送り先のセッション").define("sessionId", "main");
        TOKEN = b.comment("神経の合言葉(GUIDE_TOKEN)。神経に設定してあるときだけ同じものを書く")
                .define("token", "");
        HOST = b.comment("封筒の source(mod@ホスト)に使う名前。空ならPCのホスト名")
                .define("host", "");
        STATE_INTERVAL_TICKS = b.comment("プレイヤーの状態を送る最短間隔(tick、20tick=1秒)。変わったときだけ送る")
                .defineInRange("stateIntervalTicks", 20, 20, 20 * 60 * 10);
        CHAT_PREFIX = b.comment("チャット欄でこの文字列から始めた文は、サーバーに送らずGUIDEに話しかける(例 ]鉄どこ?)。",
                        "] のときは、日本語入力中に打った ］ や 」 でもよい。空にすると /guide <文> だけになる。",
                        "@ はメンションなどで他のプレイヤーへのチャットに使われるので避ける")
                .define("chatPrefix", "]");
        b.pop();

        b.comment("正解の記録: 画面読み取りの正解をJSONLに残す(ゲームフォルダの guide/truth/)").push("truth");
        RECORD_TRUTH = b.comment("記録する").define("enabled", false);
        TRUTH_INTERVAL_TICKS = b.comment("状態を書く間隔(tick)。出来事はその場で書く")
                .defineInRange("intervalTicks", 5, 1, 20 * 60);
        b.pop();
        SPEC = b.build();
    }

    private Config() {
    }
}
