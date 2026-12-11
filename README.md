# Hawkes Bay CAN → MQTT Bridge

## Purpose

Read raw 29-bit CANbus frames from MidNite Solar devices (**Hawkes Bay**, **Rosie / Big Rosie**, and **Little Rosie**), filter by CANbus node ID, decode metrics, and publish them to MQTT.

This bridge is designed for stability, featuring a state buffer that filters out heartbeat "zero" drops and isolates each inverter by node ID so multiple Rosies on the same CANbus loop never overwrite each other in Home Assistant.

## Key Improvements

* **Multi-Inverter Node Filtering (`canid & 0x7F`):** Separates Hawkes Bay (`0x17`), Little Rosie (`0x02` → `rosie`), and Big Rosie (`0x65` → `big_rosie`) so frames like `0x040`/`0x041`/`0x0A0`/`0x261` never collide.
* **Split-Phase L1 / L2 / Total Load:** Decodes L1 (`0x040`/`0x041`), L2 (`0x043`/`0x044`), and combined L1+L2 (`0x046`/`0x047`) voltages and watts for Big Rosie, plus single-phase output for Little Rosie.
* **Inverter Status (`0x0C0`):** Reports live operating state (`Off`, `Searching`, `Inverting`, `Charging`, `AC Support`, `Fault`, `Transfer`, etc.).
* **Data Ironcladding:** Maintains a synchronized `hawkesbay/state` JSON payload and filters transient zero-watt drops during active MPPT stages.
* **Env-Var Configuration:** Reads `MQTT_BROKER`, `MQTT_PREFIX`, and `CAN_INTERFACE` from environment variables (with sensible defaults).

## Hardware Requirements

* **Raspberry Pi:** Tested on Pi 3B+ and Pi 5.
* **CAN Interface:** Innomaker USB2CAN (preferred), CANable, or Waveshare RS485 CAN HAT (`500 kbaud`).
* **Connection:** CAN-H (Pin 4), CAN-L (Pin 5), and GND (Pin 8) connected to the MidNite Solar CANbus RJ45 loop.

## Repository Structure

```text
.
├── can2mqtt_hbay.py       # Main Python Bridge
├── Dockerfile             # Container definition
├── requirements.txt       # Python dependencies
├── docker-compose.yml     # Example deployment
├── can2mqtt_hbay.service  # systemd unit file
└── examples/
    └── ha_cards/          # Lovelace YAML examples
```

## Installation

### Option 1: Docker (Recommended for Pi 5 / IOTstack)

Set `MQTT_BROKER`, `MQTT_PREFIX`, and `CAN_INTERFACE` in `docker-compose.yml` (or `.env`), then build and launch:

```bash
docker compose build
docker compose up -d
```

### Option 2: Standalone Linux Service

Install dependencies:

```bash
pip3 install paho-mqtt python-can
```

Enable the service:

```bash
sudo cp can2mqtt_hbay.service /etc/systemd/system/
sudo systemctl enable --now can2mqtt_hbay.service
```

## Home Assistant Integration

### Synchronized State Topic (`hawkesbay/state`)

Instead of tracking dozens of individual topics, it is recommended to use `hawkesbay/state` (published every 10 seconds with `retain=True`):

| Metric | JSON Path | Description |
|---|---|---|
| Battery Power | `battery.power` | Hawkes Bay battery power (W, filtered) |
| Charge Stage | `battery.charge_stage` | `Resting`, `Bulk MPPT`, `Absorb`, `Float`, `Float MPPT`, etc. |
| Little Rosie Status | `rosie.status` | Inverter operating state (`Inverting`, `Charging`, etc.) |
| Little Rosie Load | `rosie.load_watts` | AC Output Watts |
| Big Rosie Status | `big_rosie.status` | Inverter operating state |
| Big Rosie Total Load | `big_rosie.load_watts` | Combined L1+L2 AC Output Watts |
| Big Rosie L1 / L2 Load | `big_rosie.l1_watts`, `big_rosie.l2_watts` | Per-leg AC Output Watts |
| Big Rosie Voltages | `big_rosie.l1_voltage`, `l2_voltage`, `l1_l2_voltage` | L1 (120V), L2 (120V), and L1-L2 (240V) |
| Inverter Temps | `rosie.fet_temp_f`, `big_rosie.fet_temp_f` | FET & Transformer temperatures (°F) |
| PV Volts | `pv.voltage` | Hawkes Bay high-voltage DC input |
| Daily kWh | `daily.kwh_today` | Hawkes Bay solar harvest for today |

### Example Template Sensor

```yaml
- name: "Big Rosie Load Watts"
  unit_of_measurement: "W"
  device_class: power
  state_class: measurement
  state: >
    {% set r = state_attr('sensor.hawkes_bay_bridge_state', 'big_rosie') %}
    {{ r.load_watts | float(0) | round(1) if r else 0 }}
```

## License

MIT License - Created by [@larduino](https://github.com/larduino)
