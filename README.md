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

You'll need a **pairing code** from whoever runs your SolarCast station. It looks like `ABCD-2345`, works once, and lasts 24 hours.

1. **Connect**: leave the address as it is, and enter the pairing code.
2. **Power right now**: solar, house, grid, battery and battery charge (%). Our best guesses are filled in for you. Each chosen sensor is listed with what it reads right now, so a wrong or dead one stands out. If you change one, the page shows the new readings before moving on.
   SolarCast wants the grid **positive while buying** and the battery **positive while charging**. Tick "flip the sign" if your sensor works the other way round. (Fronius's own integration shows the battery the other way round, so its box comes ticked.)
3. **Today's totals**: daily energy counters. A meter that counts forever (such as a smart meter's import and export) works too. Tick it under "Counters that count forever", and the integration works out each day from it.
4. **Extra details** (optional): energy stored in the battery, battery reserve (from a sensor, or type a fixed number such as 20%), grid voltage and frequency, separate arrays and inverters, and status sensors.
5. **Check**: shows what would be sent right now, in plain words. It also checks that solar, grid, battery and house add up, which catches a sign the wrong way round.
6. **Past readings**: how much history to send once from Home Assistant's long-term statistics (hourly).

You can change the sensors any time with **Configure** on the integration's page.

## Keeping an eye on it

- **Connection** sensor: Connected, Catching up after a break, Can't reach SolarCast, or Needs pairing again.
- **Last sent** sensor: when SolarCast last took a reading. Its attributes show exactly what was sent.
- **Download diagnostics** (on the integration's page): everything being sent, which sensor it comes from, and what SolarCast says it has. The key is left out.

If the internet drops, readings are held (up to about a day) and sent when the connection is back.

## How often

Every 15 seconds while something changes, and at least once a minute.
