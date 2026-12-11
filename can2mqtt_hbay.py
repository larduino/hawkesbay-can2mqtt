#!/usr/bin/env python3
import time, can, paho.mqtt.client as mqtt, json, os
from datetime import datetime, timezone

# --- CONFIGURATION ---
MQTT_HOST = os.getenv("MQTT_BROKER", "192.168.3.50")
MQTT_PREFIX = os.getenv("MQTT_PREFIX", "hawkesbay")
CAN_INTERFACE = os.getenv("CAN_INTERFACE", "can0")

# --- CANBUS NODE IDS (lower 7 bits: canid & 0x7F) ---
NODE_HAWKES_BAY = 0x17
NODE_LITTLE_ROSIE = 0x02
NODE_BIG_ROSIE = 0x65

ROSIE_NODES = {
    NODE_LITTLE_ROSIE: ("rosie", "rosie", False),       # single-phase: total load = 0x041
    NODE_BIG_ROSIE: ("big_rosie", "big_rosie", True),   # split-phase: total load = 0x047
}

# --- TRACKING & GLOBALS ---
resting_count = 0
last_sent_val = {}
last_pub_time = {}
last_sent_state = 0

# --- INSTANT UPDATE CONFIG & TRACKERS ---
last_pub_rosie = {
    "rosie": {"load_w": 0.0, "l1_w": 0.0, "l2_w": 0.0, "input_w": 0.0},
    "big_rosie": {"load_w": 0.0, "l1_w": 0.0, "l2_w": 0.0, "input_w": 0.0},
}
last_published_p = 0.0
zero_p_count = 0
POWER_CHANGE_THRESHOLD = 5.0
MAX_ZERO_DROPS = 15
FORCE_UPDATE_INTERVAL = 30
last_force_time = 0

STAGES = {0: "Resting", 1: "Bulk MPPT", 2: "Absorb", 3: "Float", 4: "Equalize", 5: "Float MPPT", 6: "EQ MPPT"}
INVERTER_STATUS = {
    0: "Reserved",
    1: "Off",
    2: "Searching",
    3: "Inverting",
    4: "Charging",
    5: "Silent",
    6: "Grid Sell",
    7: "AC Support",
    8: "Fault",
    9: "Standby",
    10: "Transfer",
    11: "Batt Start",
}

def make_rosie_state():
    return {
        "status": "Unknown",
        "voltage": 0.0,
        "l1_voltage": 0.0,
        "l2_voltage": 0.0,
        "l1_l2_voltage": 0.0,
        "load_watts": 0.0,
        "l1_watts": 0.0,
        "l2_watts": 0.0,
        "input_voltage": 0.0,
        "input_amps": 0.0,
        "input_watts": 0.0,
        "input_hz": 0.0,
        "fet_temp_f": 0.0,
        "transformer_temp_f": 0.0,
        "batt_temp_f": 0.0,
    }

state = {
    "battery": {"voltage": 0.0, "current": 0.0, "power": 0.0, "charge_stage": "Unknown"},
    "rosie": make_rosie_state(),
    "big_rosie": make_rosie_state(),
    "whizbang": {"amps": 0.0},
    "pv": {"voltage": 0.0, "current": 0.0, "watts": 0.0},
    "daily": {"kwh_today": 0.0},
}

def to_signed_16(val):
    return val - 65536 if val > 32767 else val

def to_signed_32(val):
    if val > 0x7FFFFFFF:
        return val - 0x100000000
    return val

def pub_throttled(topic, value, threshold=0.1, interval=5.0):
    now = time.time()
    last_v = last_sent_val.get(topic, None)
    last_t = last_pub_time.get(topic, 0)

    if isinstance(value, str):
        if value != last_v or (now - last_t) >= interval:
            client.publish(f"{MQTT_PREFIX}/{topic}", str(value), retain=True)
            last_sent_val[topic] = value
            last_pub_time[topic] = now
    else:
        check_val = last_v if last_v is not None else -9999.0
        if abs(value - check_val) >= threshold or (now - last_t) >= interval:
            client.publish(f"{MQTT_PREFIX}/{topic}", str(value), retain=True)
            last_sent_val[topic] = value
            last_pub_time[topic] = now

def handle_rosie_frame(state_key, topic_prefix, is_split_phase, reg, data, dlen):
    r_state = state[state_key]
    tracker = last_pub_rosie[state_key]

    # --- INVERTER STATUS (0x0C0) ---
    if reg == 0x0C0 and dlen >= 1:
        inv_status = INVERTER_STATUS.get(data[0], f"Unknown ({data[0]})")
        r_state["status"] = inv_status
        pub_throttled(f"{topic_prefix}/status", inv_status, 0)

    # --- ROSIE TEMPERATURES ---
    elif reg in [0x331, 0x261] and dlen >= 4:
        f1 = round((to_signed_16((data[0] << 8) | data[1]) / 10.0 * 1.8) + 32, 1)
        f2 = round((to_signed_16((data[2] << 8) | data[3]) / 10.0 * 1.8) + 32, 1)
        if f1 > 0:
            r_state["fet_temp_f"] = f1
            r_state["transformer_temp_f"] = f2
            pub_throttled(f"{topic_prefix}/fet_temp", f1, 1.0)
            pub_throttled(f"{topic_prefix}/transformer_temp", f2, 1.0)

    elif reg == 0x2A4 and dlen >= 4:
        bt_f = round((to_signed_16((data[2] << 8) | data[3]) / 10.0 * 1.8) + 32, 1)
        if bt_f > 0:
            r_state["batt_temp_f"] = bt_f
            pub_throttled(f"{topic_prefix}/batt_temp", bt_f, 1.0)

    # --- ROSIE AC OUTPUT L1 (0x040 / 0x041) ---
    elif reg == 0x040 and dlen >= 2:
        ac_v = to_signed_16((data[0] << 8) | data[1]) / 10.0
        r_state["voltage"] = ac_v
        r_state["l1_voltage"] = ac_v
        pub_throttled(f"{topic_prefix}/voltage", ac_v, 0.5)
        pub_throttled(f"{topic_prefix}/l1_voltage", ac_v, 0.5)

    elif reg == 0x041 and dlen >= 4:
        raw_w = (data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3]
        ac_w = to_signed_32(raw_w) / 100.0
        r_state["l1_watts"] = ac_w

        if abs(ac_w - tracker["l1_w"]) > POWER_CHANGE_THRESHOLD:
            pub_throttled(f"{topic_prefix}/l1_watts", ac_w, 0.1)
            tracker["l1_w"] = ac_w

        if not is_split_phase:
            r_state["load_watts"] = ac_w
            if abs(ac_w - tracker["load_w"]) > POWER_CHANGE_THRESHOLD:
                pub_throttled(f"{topic_prefix}/load_watts", ac_w, 0.1)
                tracker["load_w"] = ac_w

    # --- ROSIE AC OUTPUT L2 (0x043 / 0x044) ---
    elif reg == 0x043 and dlen >= 2:
        l2_v = to_signed_16((data[0] << 8) | data[1]) / 10.0
        r_state["l2_voltage"] = l2_v
        pub_throttled(f"{topic_prefix}/l2_voltage", l2_v, 0.5)

    elif reg == 0x044 and dlen >= 4:
        raw_w = (data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3]
        l2_w = to_signed_32(raw_w) / 100.0
        r_state["l2_watts"] = l2_w

        if abs(l2_w - tracker["l2_w"]) > POWER_CHANGE_THRESHOLD:
            pub_throttled(f"{topic_prefix}/l2_watts", l2_w, 0.1)
            tracker["l2_w"] = l2_w

    # --- ROSIE AC OUTPUT L1+L2 COMBINED (0x046 / 0x047) ---
    elif reg == 0x046 and dlen >= 2:
        l12_v = to_signed_16((data[0] << 8) | data[1]) / 10.0
        r_state["l1_l2_voltage"] = l12_v
        pub_throttled(f"{topic_prefix}/l1_l2_voltage", l12_v, 0.5)

    elif reg == 0x047 and dlen >= 4 and is_split_phase:
        raw_w = (data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3]
        total_w = to_signed_32(raw_w) / 100.0
        r_state["load_watts"] = total_w

        if abs(total_w - tracker["load_w"]) > POWER_CHANGE_THRESHOLD:
            pub_throttled(f"{topic_prefix}/load_watts", total_w, 0.1)
            tracker["load_w"] = total_w

    # --- ROSIE AC INPUT (0x101) ---
    elif reg == 0x101 and dlen >= 6:
        in_v = to_signed_16((data[0] << 8) | data[1]) / 10.0
        in_a = to_signed_16((data[2] << 8) | data[3]) / 10.0
        in_hz = round(to_signed_16((data[4] << 8) | data[5]) / 100.0, 2)

        r_state["input_voltage"] = in_v
        r_state["input_amps"] = in_a
        r_state["input_hz"] = in_hz

        pub_throttled(f"{topic_prefix}/input_voltage", in_v, 1.0)
        pub_throttled(f"{topic_prefix}/input_amps", in_a, 0.5)
        pub_throttled(f"{topic_prefix}/input_hz", in_hz, 0.1)

    # --- ROSIE AC INPUT WATTS (0x102) ---
    elif reg == 0x102 and dlen >= 4:
        raw_in_w = (data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3]
        in_w = round(to_signed_32(raw_in_w) / 100.0, 1)

        r_state["input_watts"] = in_w

        if abs(in_w - tracker["input_w"]) > POWER_CHANGE_THRESHOLD:
            pub_throttled(f"{topic_prefix}/input_watts", in_w, 0.1)
            tracker["input_w"] = in_w

# --- MQTT CALLBACKS ---
def on_connect(client, userdata, *args, **kwargs):
    print(f" Connected to MQTT Broker at {MQTT_HOST}:1883")

def on_disconnect(client, userdata, *args, **kwargs):
    print("⚠️ Lost connection to MQTT broker. Auto-reconnecting in background...")

# --- SETUP MQTT CLIENT ---
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.reconnect_delay_set(min_delay=1, max_delay=30)

# Connect with retry loop
connected = False
while not connected:
    try:
        client.connect(MQTT_HOST, 1883, 60)
        connected = True
    except Exception as e:
        print(f"⚠️ Waiting for MQTT broker at {MQTT_HOST}: {e}. Retrying in 5s...")
        time.sleep(5)

client.loop_start()  # Background thread handles all incoming/outgoing network & auto-reconnects

# --- SETUP CAN BUS ---
bus = can.interface.Bus(channel=CAN_INTERFACE, interface="socketcan")
print(f"📡 Hawkes Bay Bridge Started on {CAN_INTERFACE} (Little Rosie=0x{NODE_LITTLE_ROSIE:02X}, Big Rosie=0x{NODE_BIG_ROSIE:02X})...")

try:
    while True:
        msg = bus.recv(timeout=0.1)
        now = time.time()

        if msg:
            canid = msg.arbitration_id
            data = list(msg.data)
            reg = (canid >> 18) & 0x7FF
            node = canid & 0x7F
            dlen = len(data)

            # --- HAWKES BAY FRAMES ---
            if node == NODE_HAWKES_BAY:
                # --- PV INPUT (0x81) ---
                if reg == 0x81 and dlen >= 2:
                    v = ((data[0] << 8) | data[1]) / 10.0
                    if v > 20.0:
                        state["pv"]["voltage"] = round(v, 1)
                        pub_throttled("pv/voltage", round(v, 1), 1.0)

                # --- DAILY TOTALS (0x022) ---
                elif reg == 0x022 and dlen >= 4:
                    k = (data[0] << 24 | data[1] << 16 | data[2] << 8 | data[3]) / 100.0
                    state["daily"]["kwh_today"] = round(k, 2)
                    pub_throttled("daily/kwh_today", round(k, 2), 0.01)

                # --- WHIZBANG JR (0x2A3) ---
                elif reg == 0x2A3 and dlen >= 4:
                    wb_amps = to_signed_16(data[2] << 8 | data[3]) / 10.0
                    state["whizbang"]["amps"] = wb_amps
                    pub_throttled("whizbang/amps", wb_amps, 0.1)

                # --- BATTERY DATA (0xA0) ---
                elif reg == 0xA0 and dlen >= 8:
                    v_calc = ((data[0] << 8) | data[1]) / 10.0
                    a_raw = to_signed_16((data[2] << 8) | data[3]) / 10.0
                    p_raw = ((data[4] << 24) | (data[5] << 16) | (data[6] << 8) | data[7]) / 100.0

                    current_time = time.time()
                    p_to_send = p_raw

                    # Smart zero-drop filter
                    current_stage = state["battery"]["charge_stage"]
                    is_producing_stage = current_stage in ["Bulk MPPT", "Absorb", "Float", "Float MPPT"]

                    if p_raw == 0 and last_published_p > 10.0 and is_producing_stage:
                        zero_p_count += 1
                        if zero_p_count <= MAX_ZERO_DROPS:
                            p_to_send = last_published_p
                        else:
                            p_to_send = 0
                    else:
                        zero_p_count = 0
                        p_to_send = p_raw

                    delta = abs(p_to_send - last_published_p)
                    time_since_last = current_time - last_force_time

                    if delta >= POWER_CHANGE_THRESHOLD or time_since_last > FORCE_UPDATE_INTERVAL:
                        client.publish(f"{MQTT_PREFIX}/battery/power", round(p_to_send, 1))
                        last_published_p = p_to_send
                        last_force_time = current_time

                    pub_throttled("battery/voltage", v_calc, 0.5)
                    pub_throttled("battery/current", a_raw, 0.5)

                # --- CHARGE STAGE (0xA3) ---
                elif reg == 0xA3 and dlen >= 1:
                    raw_stage = data[0]
                    if raw_stage == 0:
                        resting_count += 1
                    else:
                        resting_count = 0
                        stage_name = STAGES.get(raw_stage, f"Unknown ({raw_stage})")
                        state["battery"]["charge_stage"] = stage_name
                        pub_throttled("battery/charge_stage", stage_name, 0)

                    if resting_count >= 10:
                        state["battery"]["charge_stage"] = "Resting"
                        pub_throttled("battery/charge_stage", "Resting", 0)

            # --- ROSIE INVERTER FRAMES (Little Rosie=0x02, Big Rosie=0x65) ---
            elif node in ROSIE_NODES:
                state_key, topic_prefix, is_split_phase = ROSIE_NODES[node]
                handle_rosie_frame(state_key, topic_prefix, is_split_phase, reg, data, dlen)

        # --- PERIODIC JSON STATE UPDATE ---
        if now - last_sent_state >= 10:
            state["timestamp"] = datetime.now(timezone.utc).isoformat()
            client.publish(f"{MQTT_PREFIX}/state", json.dumps(state), retain=True)
            last_sent_state = now

except KeyboardInterrupt:
    print("\nStopping...")
finally:
    client.loop_stop()
    client.disconnect()
    bus.shutdown()
