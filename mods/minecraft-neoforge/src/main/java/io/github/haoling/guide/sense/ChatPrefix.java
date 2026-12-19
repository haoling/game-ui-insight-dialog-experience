package io.github.haoling.guide.sense;

/** チャット欄の話しかけの印。Minecraftに依存しないので、素のJUnitで試せる。 */
final class ChatPrefix {
    private ChatPrefix() {
    }

    /**
     * 話しかけの印を外した本文。印で始まっていなければ null。
     * 印が ] のときは、日本語入力のまま打った全角の ］ と、かな入力で ] のキーから出る 」 も受ける。
     */
    static String strip(String msg, String prefix) {
        if (prefix == null || prefix.isEmpty()) {
            return null;
        }
        if (msg.startsWith(prefix)) {
            return msg.substring(prefix.length());
        }
        if (prefix.equals("]") && (msg.startsWith("］") || msg.startsWith("」"))) {
            return msg.substring(1);
        }
        return null;
    }
}
