package io.github.haoling.guide.sense;

import com.mojang.logging.LogUtils;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.event.config.ModConfigEvent;
import net.neoforged.neoforge.common.NeoForge;
import org.slf4j.Logger;

/**
 * GUIDE の読み取りMod。クライアント専用で、サーバーには入れない。
 *
 * <p>ゲームを読むだけで、操作も送信もしない。出力は2つ。
 * <ul>
 *   <li>感覚器: 神経のハブへ game.log を送る(状態ストアに入り、頭が話すきっかけになる)</li>
 *   <li>正解の記録: 同じ出来事と詳しい状態を JSONL に残す(画面読み取りの採点と回帰テスト用)</li>
 * </ul>
 */
@Mod(value = GuideSense.MODID, dist = Dist.CLIENT)
public final class GuideSense {
    public static final String MODID = "guide_sense";
    static final Logger LOG = LogUtils.getLogger();

    private final Sensor sensor = new Sensor(LOG);

    public GuideSense(IEventBus modBus, ModContainer container) {
        container.registerConfig(ModConfig.Type.CLIENT, Config.SPEC);
        modBus.addListener(this::onConfig);
        NeoForge.EVENT_BUS.register(sensor);
    }

    private void onConfig(ModConfigEvent event) {
        if (event.getConfig().getSpec() == Config.SPEC && !(event instanceof ModConfigEvent.Unloading)) {
            sensor.configure();
        }
    }
}
