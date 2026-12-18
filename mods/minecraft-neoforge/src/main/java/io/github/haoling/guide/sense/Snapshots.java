package io.github.haoling.guide.sense;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.client.multiplayer.ServerData;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.EntityHitResult;
import net.minecraft.world.phys.HitResult;

/**
 * いまの状態をJSONにする。IDはレジストリID(mekanism:steel_ingot など)で、言語設定に左右されない。
 * 画面の読み取りと突き合わせられるよう、表示名(name)も添える。
 */
final class Snapshots {
    private Snapshots() {
    }

    /** ハブへ送る軽い状態。変わったときだけ送るので、細かく揺れる値は丸める。 */
    static JsonObject brief(Minecraft mc, LocalPlayer p) {
        JsonObject o = new JsonObject();
        BlockPos pos = p.blockPosition();
        JsonObject at = new JsonObject();
        at.addProperty("x", pos.getX());
        at.addProperty("y", pos.getY());
        at.addProperty("z", pos.getZ());
        o.add("pos", at);
        o.addProperty("dimension", p.level().dimension().location().toString());
        o.addProperty("biome", biome(p, pos));
        o.addProperty("health", Math.round(p.getHealth() * 2) / 2.0);
        o.addProperty("max_health", p.getMaxHealth());
        o.addProperty("food", p.getFoodData().getFoodLevel());
        o.addProperty("xp_level", p.experienceLevel);
        if (mc.gameMode != null) {
            o.addProperty("gamemode", mc.gameMode.getPlayerMode().getName());
        }
        ItemStack held = p.getMainHandItem();
        if (!held.isEmpty()) {
            o.addProperty("held", id(held));
        }
        JsonObject look = look(mc, p);
        if (look != null) {
            o.addProperty("looking_at", look.get("id").getAsString());
        }
        return o;
    }

    /** 正解の記録に書く詳しい状態。 */
    static JsonObject full(Minecraft mc, LocalPlayer p) {
        JsonObject o = new JsonObject();
        JsonObject at = new JsonObject();
        at.addProperty("x", p.getX());
        at.addProperty("y", p.getY());
        at.addProperty("z", p.getZ());
        o.add("pos", at);
        o.addProperty("yaw", p.getYRot());
        o.addProperty("pitch", p.getXRot());
        o.addProperty("dimension", p.level().dimension().location().toString());
        o.addProperty("biome", biome(p, p.blockPosition()));
        o.addProperty("health", p.getHealth());
        o.addProperty("max_health", p.getMaxHealth());
        o.addProperty("absorption", p.getAbsorptionAmount());
        o.addProperty("armor", p.getArmorValue());
        o.addProperty("food", p.getFoodData().getFoodLevel());
        o.addProperty("saturation", p.getFoodData().getSaturationLevel());
        o.addProperty("air", p.getAirSupply());
        o.addProperty("xp_level", p.experienceLevel);
        o.addProperty("xp_progress", p.experienceProgress);
        if (mc.gameMode != null) {
            o.addProperty("gamemode", mc.gameMode.getPlayerMode().getName());
        }
        o.addProperty("day_time", p.level().getDayTime());
        o.addProperty("raining", p.level().isRaining());
        o.addProperty("thundering", p.level().isThundering());
        Entity vehicle = p.getVehicle();
        if (vehicle != null) {
            o.addProperty("vehicle", BuiltInRegistries.ENTITY_TYPE.getKey(vehicle.getType()).toString());
        }

        Inventory inv = p.getInventory();
        o.addProperty("selected_slot", inv.selected);
        o.add("main_hand", item(p.getMainHandItem()));
        o.add("off_hand", item(p.getOffhandItem()));
        JsonObject armor = new JsonObject();
        for (EquipmentSlot slot : new EquipmentSlot[]{EquipmentSlot.HEAD, EquipmentSlot.CHEST, EquipmentSlot.LEGS, EquipmentSlot.FEET}) {
            ItemStack s = p.getItemBySlot(slot);
            if (!s.isEmpty()) {
                armor.add(slot.getName(), item(s));
            }
        }
        o.add("armor_items", armor);
        JsonArray items = new JsonArray();
        for (int i = 0; i < inv.items.size(); i++) {
            ItemStack s = inv.items.get(i);
            if (!s.isEmpty()) {
                JsonObject it = item(s);
                it.addProperty("slot", i);
                items.add(it);
            }
        }
        o.add("inventory", items);

        JsonArray effects = new JsonArray();
        for (MobEffectInstance e : p.getActiveEffects()) {
            JsonObject eo = new JsonObject();
            eo.addProperty("id", e.getEffect().unwrapKey().map(k -> k.location().toString()).orElse("?"));
            eo.addProperty("amplifier", e.getAmplifier());
            eo.addProperty("duration", e.getDuration());
            effects.add(eo);
        }
        o.add("effects", effects);

        JsonObject look = look(mc, p);
        if (look != null) {
            o.add("looking_at", look);
        }
        o.add("screen", screen(mc.screen, p));
        return o;
    }

    /** 開いている画面。画面分類の正解ラベルになる。 */
    static JsonObject screen(Screen screen, LocalPlayer p) {
        JsonObject o = new JsonObject();
        if (screen == null) {
            o.addProperty("class", "none");
            return o;
        }
        o.addProperty("class", screen.getClass().getName());
        o.addProperty("title", screen.getTitle().getString());
        if (screen instanceof AbstractContainerScreen<?> cs) {
            AbstractContainerMenu menu = cs.getMenu();
            try {
                o.addProperty("menu", BuiltInRegistries.MENU.getKey(menu.getType()).toString());
            } catch (UnsupportedOperationException e) {
                // プレイヤーのインベントリ画面は MenuType を持たない
                o.addProperty("menu", "minecraft:player_inventory");
            }
            if (p != null) {
                JsonArray slots = new JsonArray();
                for (Slot slot : menu.slots) {
                    if (slot.container == p.getInventory()) {
                        continue; // プレイヤーの持ち物は inventory に別で出す
                    }
                    ItemStack s = slot.getItem();
                    if (!s.isEmpty()) {
                        JsonObject it = item(s);
                        it.addProperty("slot", slot.index);
                        slots.add(it);
                    }
                }
                o.add("slots", slots);
            }
        }
        return o;
    }

    static JsonObject look(Minecraft mc, LocalPlayer p) {
        HitResult hit = mc.hitResult;
        if (hit == null || hit.getType() == HitResult.Type.MISS) {
            return null;
        }
        JsonObject o = new JsonObject();
        if (hit instanceof BlockHitResult bh) {
            BlockState state = p.level().getBlockState(bh.getBlockPos());
            o.addProperty("type", "block");
            o.addProperty("id", BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
            o.addProperty("name", state.getBlock().getName().getString());
            JsonObject at = new JsonObject();
            at.addProperty("x", bh.getBlockPos().getX());
            at.addProperty("y", bh.getBlockPos().getY());
            at.addProperty("z", bh.getBlockPos().getZ());
            o.add("pos", at);
        } else if (hit instanceof EntityHitResult eh) {
            Entity e = eh.getEntity();
            o.addProperty("type", "entity");
            o.addProperty("id", BuiltInRegistries.ENTITY_TYPE.getKey(e.getType()).toString());
            o.addProperty("name", e.getName().getString());
        } else {
            return null;
        }
        return o;
    }

    static JsonObject server(Minecraft mc) {
        JsonObject o = new JsonObject();
        if (mc.hasSingleplayerServer() && mc.getSingleplayerServer() != null) {
            o.addProperty("world", mc.getSingleplayerServer().getWorldData().getLevelName());
            return o;
        }
        ServerData sd = mc.getCurrentServer();
        if (sd != null) {
            String ip = sd.ip;
            int port = 25565;
            int colon = ip.lastIndexOf(':');
            if (colon > 0 && ip.indexOf(':') == colon) {
                try {
                    port = Integer.parseInt(ip.substring(colon + 1));
                    ip = ip.substring(0, colon);
                } catch (NumberFormatException ignored) {
                    // ポートでなければそのまま
                }
            }
            o.addProperty("host", ip);
            o.addProperty("port", port);
            o.addProperty("name", sd.name);
        }
        return o;
    }

    static JsonObject item(ItemStack s) {
        JsonObject o = new JsonObject();
        if (s.isEmpty()) {
            return o;
        }
        o.addProperty("id", id(s));
        o.addProperty("count", s.getCount());
        o.addProperty("name", s.getHoverName().getString());
        if (s.isDamageableItem()) {
            o.addProperty("damage", s.getDamageValue());
            o.addProperty("max_damage", s.getMaxDamage());
        }
        return o;
    }

    static String id(ItemStack s) {
        return BuiltInRegistries.ITEM.getKey(s.getItem()).toString();
    }

    private static String biome(LocalPlayer p, BlockPos pos) {
        return p.level().getBiome(pos).unwrapKey().map(k -> k.location().toString()).orElse("?");
    }
}
