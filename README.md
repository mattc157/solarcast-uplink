# SolarCast for Home Assistant

Sends the solar, battery and grid sensors you choose from your Home Assistant to your SolarCast station, so they show in the SolarCast app.

- **You stay in control.** You choose every sensor that's sent. Nothing else leaves your Home Assistant.
- **Nothing reaches in.** It only sends out over normal HTTPS. There's no VPN, no open port, and no Home Assistant login handed over, so SolarCast can't change anything on your system.
- **Remove it and it stops.** Deleting the integration stops all sending. The person who runs SolarCast can also turn your station's key off at their end.

## Install

1. In HACS, open the menu (⋮) → **Custom repositories**, add this repository's address, and pick type **Integration**.
2. Find **SolarCast** in HACS, download it, then restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → SolarCast**.

## Set up

You'll need a **pairing code** from whoever runs your SolarCast station. It looks like `ABCD-2345` and works once.

Every sensor box is a dropdown that lists the sensors that could fit, **with what each one reads right now**, so you can spot the right one. Likely matches come first, and you can type to search. Whenever you change a sensor, the page shows what your new choices read (after any sign flip) before moving on.

1. **Connect**: leave the address as it is, and enter the pairing code.
2. **Simple or Advanced**:
   - **Simple** suits most homes: solar, house, grid and battery, the day's totals, and the size of your system.
   - **Advanced** adds each inverter (up to 3), solar array (up to 8), battery (up to 3) and device such as an EV charger or hot water (up to 8), each with its own sensors and details. Choose it if your panels face different ways, or you have more than one inverter or battery.
3. **Power right now**: solar, house, grid, battery and battery charge (%). Our best guesses are filled in for you.
   If grid or battery power comes as **two positive sensors** (grid import and export, battery charge and discharge, as on a Fronius GEN24), choose the import/charge one in the first box and the export/discharge one in the box under it: SolarCast gets in minus out. These are picked for you when that's all there is.
   A solar or battery power sensor that goes unknown (a Fronius at night) is sent as 0, so the app doesn't keep showing the last reading.
   SolarCast wants the grid **positive while buying** and the battery **positive while charging**. Tick "flip the sign" if your sensor works the other way round. (Fronius's own integration shows the battery the other way round, so its box comes ticked.)
4. **Today's totals**: daily energy counters. A meter that counts forever (such as a smart meter's import and export) works too: tick it under "Counters that count forever", and each day is worked out from it.
5. **Extra details** (optional): energy in the battery, battery reserve (from a sensor, or a fixed number such as 20%), grid voltage and frequency.
6. **Your system**:
   - *Simple*: panel size (kWp), which way they face, tilt, inverter size and battery size.
   - *Advanced*: a menu where you add and change inverters (a new inverter or battery is filled in from its Home Assistant device, such as a Fronius inverter or a BYD battery, for you to check), arrays (size, direction, tilt, number of panels, which inverter), batteries (capacity, model) and other devices, plus a Solcast forecast if you already have one. Press **Finish** when you're done.
7. **Location**: your rough location (rounded to about 1 km) for local weather and solar forecasts. You can choose not to share it.
8. **Check**: what would be sent right now, in plain words, and your system's details. It also checks that solar, grid, battery and house add up, which catches a sign the wrong way round.
9. **Past readings**: how much history to send once from Home Assistant's statistics: 5-minute detail for about the last 10 days (as long as Home Assistant keeps it), hourly before that.

Use **Configure** on the integration's page to change anything later, or to switch between Simple and Advanced. Installs from 0.1 keep their sensors; separate arrays and inverters chosen there become Advanced parts.

## Keeping an eye on it

- **Connection** sensor: Connected, Catching up after a break, Can't reach SolarCast, or Needs pairing again.
- **Last sent** sensor: when SolarCast last took a reading. Its attributes show exactly what was sent, and whether your system's details have reached SolarCast.
- **Download diagnostics** (on the integration's page): everything being sent, which sensor it comes from, and what SolarCast says it has. The key is left out.

If the internet drops, readings are held (up to about a day) and sent when the connection is back.

## How often

Every 15 seconds while something changes, and at least once a minute. A big change goes at once (within about 5 seconds):
a power moving by 200 W or more, or the grid or battery turning round (buying to selling, charging to giving).
