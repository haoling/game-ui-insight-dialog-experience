package io.github.haoling.guide.sense;

import com.google.gson.JsonObject;
import net.minecraft.SharedConstants;
import net.minecraft.advancements.AdvancementHolder;
import net.minecraft.advancements.AdvancementProgress;
import net.minecraft.advancements.DisplayInfo;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.DeathScreen;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.multiplayer.ClientAdvancements;
import net.minecraft.client.multiplayer.ClientPacketListener;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.contents.TranslatableContents;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.ModList;
import net.neoforged.fml.loading.FMLLoader;
import net.neoforged.fml.loading.FMLPaths;
import com.mojang.brigadier.arguments.StringArgumentType;
import net.minecraft.ChatFormatting;
import net.minecraft.commands.Commands;
import net.neoforged.neoforge.client.event.ClientChatEvent;
import net.neoforged.neoforge.client.event.ClientChatReceivedEvent;
import net.neoforged.neoforge.client.event.RegisterClientCommandsEvent;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.ScreenEvent;
import net.neoforged.neoforge.client.event.ScreenshotEvent;
import org.slf4j.Logger;

import java.io.IOException;
import java.net.InetAddress;
import java.net.URI;
import java.time.Instant;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * ゲームのイベントと tick から game.log の payload(kind / text / data)を作り、出力へ渡す。
 *
 * <p>kind は神経側(src/guide/games/minecraft.py)の latest.log 読み取りと揃えてある。
 * 死亡・進捗・参加・退出・チャットはその場で、プレイヤーの状態は間隔を空けて送る。
 */
final class Sensor {
    private final Logger log;
    private HubClient hub;
    private TruthRecorder truth;
    private String source = "mod@gamepc";
    private String sessionId = "main";
    private int stateInterval = 100;
    private int truthInterval = 5;

    private long tick;
    private long lastStateTick = Long.MIN_VALUE / 2;
    private String lastBrief = "";
    private Set<String> doneAdvancements;
    private String player;
    private boolean inWorld;
    private String chatPrefix = "]";
    private Screen currentScreen;
    private long lastDeathTick = Long.MIN_VALUE / 2;

    Sensor(Logger log) {
        this.log = log;
    }

    // ---- 設定と出力 --------------------------------------------------------

    synchronized void configure() {
        close();
        sessionId = Config.SESSION_ID.get();
        stateInterval = Config.STATE_INTERVAL_TICKS.get();
        truthInterval = Config.TRUTH_INTERVAL_TICKS.get();
        String host = Config.HOST.get();
        if (host.isBlank()) {
            try {
                host = InetAddress.getLocalHost().getHostName();
            } catch (IOException e) {
                host = "gamepc";
            }
        }
        source = "mod@" + Envelope.sanitizeHost(host);
        if (Config.SEND_TO_HUB.get()) {
            try {
                String helloSource = source;
                String helloSession = sessionId;
                hub = new HubClient(URI.create(Config.HUB_URL.get()), Config.TOKEN.get(), log,
                        () -> Envelope.pluginHello(Instant.now(), helloSource, helloSession, modVersion()).toString(),
                        this::onHubEnvelope);
            } catch (IllegalArgumentException e) {
                log.error("[guide_sense] bad hub url {}", Config.HUB_URL.get(), e);
            }
        }
        if (Config.RECORD_TRUTH.get()) {
            try {
                truth = new TruthRecorder(FMLPaths.GAMEDIR.get().resolve("guide").resolve("truth"), log);
            } catch (IOException e) {
                log.error("[guide_sense] cannot open ground truth file", e);
            }
        }
        chatPrefix = Config.CHAT_PREFIX.get();
        lastBrief = "";
    }

    private static String modVersion() {
        return ModList.get().getModContainerById(GuideSense.MODID)
                .map(c -> c.getModInfo().getVersion().toString())
                .orElse("");
    }

    private void close() {
        if (hub != null) {
            hub.close();
            hub = null;
        }
        if (truth != null) {
            truth.close();
            truth = null;
        }
    }

    /**
     * 出来事を1つ出す。toHub が false なら正解の記録にだけ書く。
     */
    private void emit(String kind, String text, JsonObject data, boolean toHub) {
        emit(kind, text, data, toHub, true);
    }

    private synchronized void emit(String kind, String text, JsonObject data, boolean toHub, boolean toTruth) {
        boolean hubOn = toHub && hub != null;
        boolean truthOn = toTruth && truth != null;
        if (!hubOn && !truthOn) {
            return;
        }
        JsonObject payload = new JsonObject();
        payload.addProperty("kind", kind);
        payload.addProperty("text", text);
        payload.add("data", data);
        payload.addProperty("tick", tick);
        String json = Envelope.gameLog(Instant.now(), source, sessionId, payload).toString();
        if (truthOn) {
            truth.write(json);
        }
        if (hubOn) {
            hub.send(json);
        }
    }

    // ---- 接続 --------------------------------------------------------------

    @SubscribeEvent
    public void onLogin(ClientPlayerNetworkEvent.LoggingIn event) {
        Minecraft mc = Minecraft.getInstance();
        LocalPlayer p = event.getPlayer();
        player = p.getGameProfile().getName();
        inWorld = true;
        doneAdvancements = null;
        lastBrief = "";

        JsonObject hello = new JsonObject();
        hello.addProperty("version", SharedConstants.getCurrentVersion().getName());
        hello.addProperty("neoforge", FMLLoader.versionInfo().neoForgeVersion());
        hello.addProperty("mods", ModList.get().size());
        ModList.get().getModContainerById(GuideSense.MODID)
                .ifPresent(c -> hello.addProperty("mod_version", c.getModInfo().getVersion().toString()));
        emit("mod.hello", "GUIDE Sense が接続(Minecraft " + hello.get("version").getAsString() + ")", hello, true);

        JsonObject user = new JsonObject();
        user.addProperty("player", player);
        user.addProperty("uuid", p.getUUID().toString());
        emit("session.user", player + " でログイン", user, true);

        JsonObject where = Snapshots.server(mc);
        if (where.has("world")) {
            emit("world.load", "ワールド「" + where.get("world").getAsString() + "」を読み込み", where, true);
        } else if (where.has("host")) {
            emit("server.connect", where.get("host").getAsString() + ":" + where.get("port").getAsInt() + " に接続", where, true);
        }
        JsonObject joined = new JsonObject();
        joined.addProperty("player", player);
        emit("player.joined", player + " がワールドに入った", joined, true);
    }

    @SubscribeEvent
    public void onLogout(ClientPlayerNetworkEvent.LoggingOut event) {
        // 起動直後やタイトル画面に戻るときにも呼ばれるので、入っていたときだけ出す
        if (inWorld) {
            emit("world.stop", "ワールドを出た", new JsonObject(), true);
        }
        inWorld = false;
        doneAdvancements = null;
    }

    // ---- 画面 --------------------------------------------------------------

    @SubscribeEvent
    public void onScreenOpen(ScreenEvent.Opening event) {
        Minecraft mc = Minecraft.getInstance();
        Screen next = event.getNewScreen();
        currentScreen = next;
        if (next instanceof DeathScreen death) {
            onDeath(mc, death);
        }
        JsonObject s = Snapshots.screen(next, mc.player);
        emit("screen.open", "画面を開いた: " + s.get("class").getAsString(), s, true);
    }

    @SubscribeEvent
    public void onScreenClose(ScreenEvent.Closing event) {
        // 画面が別の画面に替わるときは、新しい画面の Opening が先に来る。そのとき閉じるのは古い画面なので
        // 出さない。開いている画面そのものが閉じたときだけ「画面なし」になったとして出す
        if (event.getScreen() != currentScreen) {
            return;
        }
        currentScreen = null;
        JsonObject s = new JsonObject();
        s.addProperty("class", event.getScreen().getClass().getName());
        emit("screen.close", "画面を閉じた: " + s.get("class").getAsString(), s, true);
    }

    private void onDeath(Minecraft mc, DeathScreen death) {
        Component cause = death.causeOfDeath;
        if (cause == null || cause.getString().isEmpty()) {
            // 死んだままログインし直したときの死亡画面。新しい死亡ではない(画面の記録には残る)
            return;
        }
        emitOwnDeath(mc, cause, "death_screen");
    }

    /**
     * 自分の死亡。死亡画面とチャットの死亡メッセージのうち先に来た方で1回だけ出す
     * (即時リスポーンのサーバーでは死亡画面が出ず、死亡メッセージを切ったサーバーではチャットが来ない)。
     */
    private void emitOwnDeath(Minecraft mc, Component cause, String via) {
        if (tick - lastDeathTick < 40) {
            return;
        }
        lastDeathTick = tick;
        JsonObject d = new JsonObject();
        d.addProperty("player", player);
        String message = cause.getString();
        d.addProperty("message", message);
        if (cause.getContents() instanceof TranslatableContents tc) {
            d.addProperty("key", tc.getKey()); // death.attack.drown など。言語設定に左右されない
        }
        d.addProperty("via", via);
        LocalPlayer p = mc.player;
        if (p != null) {
            // 体力などは死亡の瞬間にはまだ同期されていないことがあるので、場所だけ添える
            JsonObject brief = Snapshots.brief(mc, p);
            d.add("pos", brief.get("pos"));
            d.add("dimension", brief.get("dimension"));
        }
        emit("death", message, d, true);
    }

    // ---- 「見て」 -----------------------------------------------------------

    /** 「見て」と頼んだときにチャット欄に出す文。観察係にはこれを無視するよう伝えてある。 */
    static final String LOOK_MESSAGE = "[GUIDE] 観察係に見せます";

    /**
     * Shift+スクショキー(既定 Shift+F2)。スクショは撮らずに、神経へ「今の画面を見て」と頼む。
     * 神経は目にその場で1枚撮らせ、観察係が変化の有無にかかわらず見て、結果を頭に渡す。
     * キーはゲームのスクショキーの設定に従う。
     */
    @SubscribeEvent
    public void onScreenshot(ScreenshotEvent event) {
        if (!Screen.hasShiftDown() || hub == null || !inWorld) {
            return; // ふつうのスクショ。ハブに送らない設定(正解の評価中など)でもふつうに撮る
        }
        event.setCanceled(true);
        event.setResultMessage(Component.literal(LOOK_MESSAGE));
        Minecraft mc = Minecraft.getInstance();
        JsonObject d = new JsonObject();
        d.add("screen", Snapshots.screen(mc.screen, mc.player));
        emit("look.request", "プレイヤーが「今の画面を見て」と頼んだ", d, true);
    }

    // ---- ゲーム内からGUIDEと話す ---------------------------------------------

    /**
     * /guide <文>。クライアント側のコマンドなので、サーバーには届かない。
     */
    @SubscribeEvent
    public void onRegisterCommands(RegisterClientCommandsEvent event) {
        event.getDispatcher().register(Commands.literal("guide")
                .then(Commands.argument("text", StringArgumentType.greedyString())
                        .executes(ctx -> {
                            talk(StringArgumentType.getString(ctx, "text"));
                            return 1;
                        })));
    }

    /** チャット欄で chatPrefix(既定 ])から始めた文は、サーバーに送らずGUIDEに話しかける。 */
    @SubscribeEvent
    public void onChatSend(ClientChatEvent event) {
        String body = ChatPrefix.strip(event.getMessage(), chatPrefix);
        if (body == null) {
            return;
        }
        event.setCanceled(true);
        talk(body);
    }


    /**
     * 話しかける。ダッシュボードの「話しかける」欄と同じく、PTT押下 → PTT離す → 文字起こし確定 の3つで送る。
     * 自分のチャット欄にだけ控えを出す(サーバーには何も送らない)。
     */
    private synchronized void talk(String raw) {
        String text = raw.strip();
        Minecraft mc = Minecraft.getInstance();
        if (text.isEmpty()) {
            return;
        }
        if (hub == null || !hub.connected()) {
            show(mc, Component.literal("[GUIDE] 神経につながっていないので届きません").withStyle(ChatFormatting.RED));
            return;
        }
        show(mc, Component.literal("[あなた → GUIDE] " + text).withStyle(ChatFormatting.GRAY));
        String trace = Envelope.newTraceId();
        JsonObject origin = new JsonObject();
        origin.addProperty("origin", "minecraft");
        hub.send(Envelope.event("ptt.down", Instant.now(), source, sessionId, trace, origin).toString());
        hub.send(Envelope.event("ptt.up", Instant.now(), source, sessionId, trace, origin.deepCopy()).toString());
        JsonObject said = new JsonObject();
        said.addProperty("text", text);
        said.addProperty("lang", "ja");
        said.addProperty("confidence", 1.0);
        said.addProperty("origin", "minecraft");
        hub.send(Envelope.event("stt.final", Instant.now(), source, sessionId, trace, said).toString());
    }

    /** ハブから届いた封筒(別スレッド)。頭の返事(tts.play)を自分のチャット欄に出す。 */
    private void onHubEnvelope(JsonObject env) {
        if (!"tts.play".equals(env.has("type") ? env.get("type").getAsString() : "")) {
            return;
        }
        JsonObject p = env.getAsJsonObject("payload");
        if (p == null || !p.has("text")) {
            return;
        }
        String text = p.get("text").getAsString();
        Minecraft mc = Minecraft.getInstance();
        mc.execute(() -> show(mc, Component.literal("[GUIDE] ").withStyle(ChatFormatting.AQUA)
                .append(Component.literal(text).withStyle(ChatFormatting.WHITE))));
    }

    private static void show(Minecraft mc, Component c) {
        if (mc.player != null) {
            mc.gui.getChat().addMessage(c);
        }
    }

    // ---- チャット ----------------------------------------------------------

    @SubscribeEvent
    public void onChat(ClientChatReceivedEvent event) {
        Component msg = event.getMessage();
        String text = msg.getString();
        if (event instanceof ClientChatReceivedEvent.System sys) {
            if (sys.isOverlay()) {
                JsonObject d = new JsonObject();
                d.addProperty("message", text);
                emit("overlay", text, d, false); // アクションバー。頻繁なので正解の記録だけ
                return;
            }
            onSystemChat(msg, text);
            return;
        }
        JsonObject d = new JsonObject();
        String sender = event.getBoundChatType() != null ? event.getBoundChatType().name().getString() : "";
        d.addProperty("player", sender);
        d.addProperty("message", text);
        emit("chat", text, d, true);
    }

    private void onSystemChat(Component msg, String text) {
        JsonObject d = new JsonObject();
        if (msg.getContents() instanceof TranslatableContents tc) {
            String key = tc.getKey();
            Object[] args = tc.getArgs();
            String who = args.length > 0 ? argText(args[0]) : "";
            d.addProperty("key", key);
            if (key.equals("multiplayer.player.joined") || key.equals("multiplayer.player.joined.renamed")) {
                d.addProperty("player", who);
                // 自分の参加はログイン時に出しているので、ここでは他人だけ
                emit("player.joined", text, d, !who.equals(player));
                return;
            }
            if (key.equals("multiplayer.player.left")) {
                d.addProperty("player", who);
                emit("player.left", text, d, true);
                return;
            }
            if (key.startsWith("death.")) {
                d.addProperty("player", who);
                d.addProperty("message", text);
                if (who.equals(player)) {
                    emitOwnDeath(Minecraft.getInstance(), msg, "chat");
                } else {
                    emit("death", text, d, true);
                }
                return;
            }
            if (key.startsWith("chat.type.advancement.")) {
                d.addProperty("player", who);
                d.addProperty("title", args.length > 1 ? stripBrackets(argText(args[1])) : "");
                d.addProperty("category", key.substring("chat.type.advancement.".length()));
                // 自分の進捗は達成状況の見比べで出す(告知がオフのサーバーでも取れる)
                emit(who.equals(player) ? "advancement.chat" : "advancement", text, d, !who.equals(player));
                return;
            }
        }
        d.addProperty("message", text);
        emit("system", text, d, true);
    }

    private static String argText(Object arg) {
        return arg instanceof Component c ? c.getString() : String.valueOf(arg);
    }

    private static String stripBrackets(String s) {
        return s.startsWith("[") && s.endsWith("]") ? s.substring(1, s.length() - 1) : s;
    }

    // ---- tick --------------------------------------------------------------

    @SubscribeEvent
    public void onTick(ClientTickEvent.Post event) {
        tick++;
        Minecraft mc = Minecraft.getInstance();
        LocalPlayer p = mc.player;
        if (p == null || mc.level == null) {
            return;
        }
        if (tick % 10 == 0) {
            pollAdvancements(mc);
        }
        if (truth != null && tick % truthInterval == 0) {
            emit("player.state", "", Snapshots.full(mc, p), false);
        }
        if (hub != null && tick - lastStateTick >= stateInterval) {
            JsonObject brief = Snapshots.brief(mc, p);
            String key = brief.toString();
            if (!key.equals(lastBrief)) {
                lastBrief = key;
                lastStateTick = tick;
                emit("player.state", describe(brief), brief, true, false); // 記録には詳しい版を別に書く
            }
        }
    }

    private static String describe(JsonObject b) {
        JsonObject pos = b.getAsJsonObject("pos");
        return String.format(Locale.ROOT, "%s (%d, %d, %d) 体力%s 満腹度%d",
                b.get("dimension").getAsString(),
                pos.get("x").getAsInt(), pos.get("y").getAsInt(), pos.get("z").getAsInt(),
                b.get("health").getAsString(), b.get("food").getAsInt());
    }

    private void pollAdvancements(Minecraft mc) {
        ClientPacketListener conn = mc.getConnection();
        if (conn == null) {
            return;
        }
        ClientAdvancements adv = conn.getAdvancements();
        Map<AdvancementHolder, AdvancementProgress> progress = adv.progress;
        if (progress.isEmpty()) {
            return;
        }
        Set<String> now = new HashSet<>();
        for (Map.Entry<AdvancementHolder, AdvancementProgress> e : progress.entrySet()) {
            if (e.getValue().isDone() && e.getKey().value().display().isPresent()) {
                now.add(e.getKey().id().toString());
            }
        }
        if (doneAdvancements == null) {
            doneAdvancements = now; // ログイン直後にまとめて届く分は、新しい達成ではない
            return;
        }
        for (Map.Entry<AdvancementHolder, AdvancementProgress> e : progress.entrySet()) {
            String id = e.getKey().id().toString();
            if (!e.getValue().isDone() || doneAdvancements.contains(id)) {
                continue;
            }
            e.getKey().value().display().ifPresent(display -> emitAdvancement(id, display));
        }
        doneAdvancements = now;
    }

    private void emitAdvancement(String id, DisplayInfo display) {
        JsonObject d = new JsonObject();
        String title = display.getTitle().getString();
        d.addProperty("player", player);
        d.addProperty("id", id);
        d.addProperty("title", title);
        d.addProperty("category", display.getType().getSerializedName());
        emit("advancement", "進捗「" + title + "」を達成", d, true);
    }
}
