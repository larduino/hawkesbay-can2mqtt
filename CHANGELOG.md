# Changelog

## v1.1.0 - 2026-12-10
- Added CANbus node ID filtering (`canid & 0x7F`) to prevent frame collisions when multiple devices share the bus:
  - Hawkes Bay (`0x17`) for PV, battery, Whizbang Jr, daily kWh, and charge stage
  - Little Rosie (`0x02`) under `rosie` / `hawkesbay/rosie/*`
  - Big Rosie (`0x65`) under `big_rosie` / `hawkesbay/big_rosie/*`
- Added split-phase AC output decoding for Big Rosie: L1 (`0x040`/`0x041`), L2 (`0x043`/`0x044`), and combined L1+L2 (`0x046`/`0x047`)
- Added Inverter Status decoding (`0x0C0`) for both Little Rosie and Big Rosie
- Added environment variable support for `MQTT_BROKER`, `MQTT_PREFIX`, and `CAN_INTERFACE`

## v1.0.0 - 2025-02-xx
- First official release
- Updated CAN2MQTT Python script
- Added wiring diagram
- Improved README with setup instructions
- Added license file
- Added .gitignore
